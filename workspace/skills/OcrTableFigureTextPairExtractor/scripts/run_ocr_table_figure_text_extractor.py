#!/usr/bin/env python3
"""OCR表格图文对提取：OCR JSON + PDF → 表格图文对 JSONL。"""

import argparse
import gzip
import json
import math
import os
import re
import sys


TABLE_TYPES = {"table", "table_continue"}
CAPTION_TYPE = "table_caption"
FOOTNOTE_TYPE = "table_footnote"
REFERENCE_TYPES = {"plain_text", "abstract", "section_title", "title"}
REFERENCE_PATTERN = re.compile(r"(?i)(?:\btables?\b|\btab\.?\b|表)")
RANGE_PATTERN = re.compile(r"(\d+)\s*[-–—~]\s*(\d+)")
NUMBER_PATTERN = re.compile(r"\d+")


def _load_json(path):
    with open(path, "rb") as probe:
        magic = probe.read(2)
    if magic == b"\x1f\x8b":
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            return json.load(handle)
    with open(path, "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def _find_ocr_json(ocr_json_path):
    raw = str(ocr_json_path or "").strip()
    if not raw:
        return ""
    if os.path.isfile(raw):
        return raw
    if raw.lower().endswith(".md"):
        stem = raw[:-3]
        for suffix in (".json.gz", ".json"):
            candidate = stem + suffix
            if os.path.isfile(candidate):
                return candidate
    return ""


def _content_text(element):
    content = element.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, dict):
        value = content.get("content")
        return str(value).strip() if value is not None else ""
    return ""


def _table_html(element):
    content = element.get("content")
    if isinstance(content, dict):
        value = content.get("html") or content.get("content")
        return str(value).strip() if value is not None else ""
    if isinstance(content, str):
        return content.strip()
    return ""


def _bbox_values(element):
    bbox = element.get("bbox")
    if isinstance(bbox, dict):
        values = [bbox.get(key) for key in ("left", "top", "right", "bottom")]
    elif isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        values = list(bbox)
    else:
        raise ValueError("元素缺少 bbox")
    try:
        left, top, right, bottom = (float(value) for value in values)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"元素 bbox 非法: {bbox}") from exc
    if left >= right or top >= bottom:
        raise ValueError(f"元素 bbox 非法: {bbox}")
    return left, top, right, bottom


def _bbox_area(bbox):
    left, top, right, bottom = bbox
    return max(0.0, right - left) * max(0.0, bottom - top)


def _overlap_ratio(inner, outer):
    left = max(inner[0], outer[0])
    top = max(inner[1], outer[1])
    right = min(inner[2], outer[2])
    bottom = min(inner[3], outer[3])
    inter = max(0.0, right - left) * max(0.0, bottom - top)
    inner_area = _bbox_area(inner)
    return inter / inner_area if inner_area > 0 else 0.0


def _extract_numbers(segment):
    numbers = set()
    for match in RANGE_PATTERN.finditer(segment):
        start, end = int(match.group(1)), int(match.group(2))
        if start <= end and end - start <= 200:
            numbers.update(str(item) for item in range(start, end + 1))
    for match in NUMBER_PATTERN.finditer(segment):
        numbers.add(str(int(match.group(0))))
    return numbers


def _parse_table_numbers(text):
    value = str(text or "")
    match = REFERENCE_PATTERN.search(value)
    if not match:
        return set()
    segment = re.split(r"[.:：;；]", value[match.end() :], maxsplit=1)[0]
    return _extract_numbers(segment[:80])


def _find_references(numbers, paragraphs):
    references = []
    for paragraph in paragraphs:
        matched = False
        for match in REFERENCE_PATTERN.finditer(paragraph):
            segment = paragraph[match.end() : match.end() + 100]
            if numbers & _extract_numbers(segment):
                matched = True
                break
        if matched:
            references.append(paragraph)
    return references


def _page_paragraphs(page):
    paragraphs = []
    for element in page.get("elements") or []:
        if element.get("is_child") is True:
            continue
        if (element.get("semantic_type") or "").strip() not in REFERENCE_TYPES:
            continue
        for line in _content_text(element).split("\n"):
            value = line.strip()
            if value:
                paragraphs.append(value)
    return paragraphs


def _html_first_cell_text(html):
    match = re.search(r"<t[dh][^>]*>(.*?)</t[dh]>", html or "", flags=re.I | re.S)
    if not match:
        return ""
    text = re.sub(r"<[^>]+>", " ", match.group(1))
    return re.sub(r"\s+", " ", text).strip()


def _choose_caption(table_index, table_bbox, captions, footnotes, used_captions):
    candidates = []
    for caption_index, caption in captions:
        if caption_index in used_captions:
            continue
        try:
            caption_bbox = _bbox_values(caption)
        except ValueError:
            continue
        distance = abs(caption_index - table_index)
        overlap = _overlap_ratio(caption_bbox, table_bbox)
        if overlap >= 0.9:
            candidates.append((0, distance, caption_index, caption, "overlap"))
        elif distance == 1:
            candidates.append((1, distance, caption_index, caption, "adjacent"))
        elif (
            caption_index == table_index + 2
            and any(index == table_index + 1 for index, _ in footnotes)
        ):
            candidates.append((2, distance, caption_index, caption, "through_footnote"))

    if candidates:
        chosen = sorted(candidates, key=lambda item: (item[0], item[1], item[2]))[0]
        used_captions.add(chosen[2])
        return chosen[3]

    if len(captions) == 1 and len(used_captions) == 0:
        chosen = captions[0]
        used_captions.add(chosen[0])
        return chosen[1]
    return None


def _choose_footnote(table_index, footnotes, used_footnotes):
    candidates = []
    for footnote_index, footnote in footnotes:
        if footnote_index in used_footnotes:
            continue
        distance = abs(footnote_index - table_index)
        if distance <= 1:
            candidates.append((distance, 0 if footnote_index > table_index else 1, footnote_index, footnote))
    if not candidates:
        return None
    chosen = sorted(candidates, key=lambda item: (item[0], item[1], item[2]))[0]
    used_footnotes.add(chosen[2])
    return chosen[3]


def _page_records(page, paper_id, subject, reference_paragraphs=None):
    page_index = page.get("page_index")
    elements = page.get("elements") or []
    indexed = list(enumerate(elements))
    indexed.sort(key=lambda item: (item[1].get("order") is None, item[1].get("order") or 0, item[0]))

    tables = []
    captions = []
    footnotes = []
    for index, element in indexed:
        if element.get("is_child") is True:
            continue
        semantic_type = (element.get("semantic_type") or "").strip()
        if semantic_type in TABLE_TYPES:
            tables.append((index, element))
        elif semantic_type == CAPTION_TYPE:
            captions.append((index, element))
        elif semantic_type == FOOTNOTE_TYPE:
            footnotes.append((index, element))

    if not tables:
        return [], None

    paragraphs = reference_paragraphs if reference_paragraphs is not None else _page_paragraphs(page)
    used_captions = set()
    used_footnotes = set()
    records = []
    images = []

    for index, table in tables:
        try:
            table_bbox = _bbox_values(table)
        except ValueError:
            continue
        html = _table_html(table)
        if not html:
            continue

        caption = _choose_caption(index, table_bbox, captions, footnotes, used_captions)
        caption_text = _content_text(caption) if caption else ""
        if not caption_text:
            first_cell = _html_first_cell_text(html)
            if first_cell.lower().startswith("table"):
                caption_text = first_cell
        numbers = _parse_table_numbers(caption_text)
        if not numbers:
            continue

        table_id = str(table.get("id") or "").strip()
        if not table_id:
            table_id = f"p{page_index}_t{index}"
        table_id = table_id.replace("/", "_").replace("\\", "_")

        footnote = _choose_footnote(index, footnotes, used_footnotes)
        footnote_text = _content_text(footnote) if footnote else ""

        left = int(math.floor(table_bbox[0]))
        top = int(math.floor(table_bbox[1]))
        right = int(math.ceil(table_bbox[2]))
        bottom = int(math.ceil(table_bbox[3]))
        width = right - left
        height = bottom - top
        if width <= 0 or height <= 0:
            continue

        references = _find_references(numbers, paragraphs)
        records.append(
            {
                "paper_id": paper_id,
                "pair_id": table_id,
                "graphic_ref": f"{table_id}.jpg",
                "table_caption": caption_text,
                "table_footnote": footnote_text,
                "table_html": html,
                "img_width": width,
                "img_height": height,
                "caption_tokens": len(caption_text.split()),
                "inline_reference_num": len(references),
                "inline_references": str(references),
                "subject": subject,
                "batch_id": "",
            }
        )
        images.append(
            {
                "graphic_ref": f"{table_id}.jpg",
                "bbox": [left, top, right, bottom],
            }
        )

    if not records:
        return [], None
    figure = {
        "page_index": page_index,
        "width": page.get("width", 0),
        "height": page.get("height", 0),
        "images": images,
    }
    return records, figure


def run(ocr_json_path, pdf_path, output_jsonl, paper_id="", subject=""):
    summary = {
        "status": "failed",
        "ocr_json_path": ocr_json_path,
        "pdf_path": pdf_path,
        "output_jsonl": output_jsonl,
        "page_count": 0,
        "table_count": 0,
        "record_count": 0,
        "reference_count": 0,
        "errors": [],
    }

    resolved_json = _find_ocr_json(ocr_json_path)
    if not resolved_json:
        summary["errors"].append(f"OCR JSON 不存在: {ocr_json_path}")
        return summary, 1
    if not pdf_path or not os.path.isfile(pdf_path):
        summary["errors"].append(f"PDF 文件不存在: {pdf_path}")
        return summary, 1
    if not str(pdf_path).lower().endswith(".pdf"):
        summary["errors"].append(f"输入文件不是 PDF: {pdf_path}")
        return summary, 1

    os.makedirs(os.path.dirname(os.path.abspath(output_jsonl)), exist_ok=True)
    try:
        data = _load_json(resolved_json)
    except Exception as exc:
        summary["errors"].append(f"OCR JSON 读取失败: {exc}")
        return summary, 1

    pages = data.get("pages") or []
    summary["page_count"] = len(pages)
    if not pages:
        summary["errors"].append("OCR JSON 没有 pages")
        return summary, 1

    resolved_paper_id = str(paper_id or "").strip()
    if not resolved_paper_id:
        resolved_paper_id = os.path.splitext(os.path.basename(pdf_path))[0]
    resolved_subject = str(subject or "").strip()

    records = []
    figures = []
    errors = []
    reference_paragraphs = []
    for page in pages:
        reference_paragraphs.extend(_page_paragraphs(page))
    for page in pages:
        try:
            page_records, page_figure = _page_records(
                page, resolved_paper_id, resolved_subject, reference_paragraphs
            )
            if page_records:
                records.extend(page_records)
                figures.append(page_figure)
        except Exception as exc:
            errors.append(f"page {page.get('page_index')}: {exc}")

    summary["table_count"] = len(records)
    summary["record_count"] = len(records)
    summary["reference_count"] = sum(item["inline_reference_num"] for item in records)
    if not records:
        summary["errors"].extend(errors[:20])
        summary["errors"].append("No table")
        return summary, 1

    output_row = {
        "paper_id": resolved_paper_id,
        "paper_info": json.dumps(
            {
                "source_json": resolved_json,
                "filename": data.get("filename", ""),
                "pdf_path": pdf_path,
                "category": resolved_subject,
            },
            ensure_ascii=False,
        ),
        "parsed_path": resolved_json,
        "pdf_path": pdf_path,
        "figures": json.dumps(
            {"pdf_path": pdf_path, "pages": figures}, ensure_ascii=False
        ),
        "parquet_records": json.dumps(records, ensure_ascii=False),
        "processing_success": True,
        "processing_error": "",
    }
    with open(output_jsonl, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(output_row, ensure_ascii=False) + "\n")

    summary["errors"].extend(errors[:20])
    summary["status"] = "partial" if errors else "success"
    return summary, 0


def main():
    parser = argparse.ArgumentParser(description="OCR表格图文对提取：OCR JSON + PDF → JSONL。")
    parser.add_argument("--ocr_json_path", required=True, help="OCR JSON 或 JSON.GZ 文件路径")
    parser.add_argument("--pdf_path", required=True, help="对应 PDF 文件路径")
    parser.add_argument("--output_jsonl", required=True, help="输出 JSONL 路径")
    parser.add_argument("--paper_id", default="", help="论文 ID，默认取 PDF 文件名去后缀")
    parser.add_argument("--subject", default="", help="学科分类，默认空")
    args = parser.parse_args()

    summary, code = run(
        ocr_json_path=args.ocr_json_path,
        pdf_path=args.pdf_path,
        output_jsonl=args.output_jsonl,
        paper_id=args.paper_id,
        subject=args.subject,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    sys.exit(code)


if __name__ == "__main__":
    main()
