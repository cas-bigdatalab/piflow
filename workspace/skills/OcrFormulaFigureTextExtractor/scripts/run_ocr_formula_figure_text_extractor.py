#!/usr/bin/env python3
"""OCR公式图文对提取：OCR JSON + PDF → 公式图文对 JSONL。"""

import argparse
import gzip
import json
import math
import os
import re
import sys


FORMULA_TYPE = "formula_isolated"
CAPTION_TYPE = "formula_caption"
REFERENCE_TYPES = {"plain_text", "abstract", "section_title", "title"}
REFERENCE_PATTERN = re.compile(
    r"(?i)(?:\b(?:formula|equation|eq\.?|expression)\b|式|方程)"
)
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


def _normalize_caption(text):
    value = str(text or "").strip()
    value = re.sub(r"^(?:eq\.?|equation|formula|式|方程)\s*", "", value, flags=re.I)
    match = re.search(r"[\(\（\[\【]\s*([0-9]+[A-Za-z]?)\s*[\)\）\]\】]", value)
    if match:
        return match.group(1)
    return value.strip("()[]{}（）【】 ")


def _extract_numbers(segment):
    numbers = set()
    for match in RANGE_PATTERN.finditer(segment):
        start, end = int(match.group(1)), int(match.group(2))
        if start <= end and end - start <= 200:
            numbers.update(str(item) for item in range(start, end + 1))
    for match in NUMBER_PATTERN.finditer(segment):
        numbers.add(str(int(match.group(0))))
    return numbers


def _find_references(number, paragraphs):
    references = []
    for paragraph in paragraphs:
        matched = False
        for match in REFERENCE_PATTERN.finditer(paragraph):
            segment = paragraph[match.start() : match.start() + 100]
            if number in _extract_numbers(segment):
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


def _page_records(page, paper_id, subject):
    page_index = page.get("page_index")
    elements = page.get("elements") or []
    indexed = list(enumerate(elements))
    indexed.sort(key=lambda item: (item[1].get("order") is None, item[1].get("order") or 0, item[0]))

    formulas = []
    captions = []
    for index, element in indexed:
        if element.get("is_child") is True:
            continue
        semantic_type = (element.get("semantic_type") or "").strip()
        if semantic_type == FORMULA_TYPE:
            formulas.append((index, element))
        elif semantic_type == CAPTION_TYPE:
            captions.append((index, element))

    if not formulas:
        return [], None

    paragraphs = _page_paragraphs(page)
    direction_counts = {"after": 0, "before": 0}
    used_captions = set()
    records = []
    images = []

    for index, formula in formulas:
        formula_id = str(formula.get("id") or "").strip()
        if not formula_id:
            formula_id = f"p{page_index}_e{index}"
        try:
            formula_bbox = _bbox_values(formula)
        except ValueError:
            continue
        latex = _content_text(formula)
        if not latex:
            continue

        candidates = []
        for caption_index, caption in captions:
            if caption_index in used_captions:
                continue
            try:
                caption_bbox = _bbox_values(caption)
            except ValueError:
                continue
            ratio = _overlap_ratio(caption_bbox, formula_bbox)
            if ratio >= 0.9:
                candidates.append((0, abs(caption_index - index), caption_index, caption, "overlap"))
            elif abs(caption_index - index) == 1:
                direction = "after" if caption_index > index else "before"
                candidates.append((1, abs(caption_index - index), caption_index, caption, direction))

        if not candidates:
            continue

        overlap_candidates = [item for item in candidates if item[0] == 0]
        if overlap_candidates:
            chosen = sorted(overlap_candidates, key=lambda item: item[1])[0]
        else:
            before = [item for item in candidates if item[4] == "before"]
            after = [item for item in candidates if item[4] == "after"]
            if before and after:
                preferred = "after" if direction_counts["after"] >= direction_counts["before"] else "before"
                chosen = sorted(after if preferred == "after" else before, key=lambda item: item[1])[0]
            else:
                chosen = sorted(candidates, key=lambda item: item[1])[0]
            direction_counts[chosen[4]] += 1

        caption_index, caption = chosen[2], chosen[3]
        used_captions.add(caption_index)
        caption_text = _normalize_caption(_content_text(caption))
        if not caption_text:
            continue

        left = int(math.floor(formula_bbox[0]))
        top = int(math.floor(formula_bbox[1]))
        right = int(math.ceil(formula_bbox[2]))
        bottom = int(math.ceil(formula_bbox[3]))
        width = right - left
        height = bottom - top
        if width <= 0 or height <= 0:
            continue

        references = _find_references(caption_text, paragraphs)
        records.append(
            {
                "paper_id": paper_id,
                "pair_id": formula_id,
                "graphic_ref": f"{formula_id}.jpg",
                "formula_caption": "",
                "formula_paragraph": "",
                "formula_latex": latex,
                "img_width": width,
                "img_height": height,
                "paragraph_tokens": 0,
                "inline_reference_num": len(references),
                "inline_references": str(references),
                "subject": subject,
                "batch_id": "",
            }
        )
        images.append(
            {
                "graphic_ref": f"{formula_id}.jpg",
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
        "formula_count": 0,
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
    for page in pages:
        try:
            page_records, page_figure = _page_records(page, resolved_paper_id, resolved_subject)
            if page_records:
                records.extend(page_records)
                figures.append(page_figure)
        except Exception as exc:
            errors.append(f"page {page.get('page_index')}: {exc}")

    summary["formula_count"] = len(records)
    summary["record_count"] = len(records)
    summary["reference_count"] = sum(item["inline_reference_num"] for item in records)
    if not records:
        summary["errors"].extend(errors[:20])
        summary["errors"].append("No formula")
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
    parser = argparse.ArgumentParser(description="OCR公式图文对提取：OCR JSON + PDF → JSONL。")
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
