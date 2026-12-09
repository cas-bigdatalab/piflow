#!/usr/bin/env python3
"""OCR页面图文对提取：读取 OCR JSON 与 PDF 路径，按页输出页面级图文对 JSONL。"""

import argparse
import gzip
import json
import math
import os
import sys


EXCLUDED_TYPES = {
    "footer",
    "footnote",
    "header",
    "icon_image",
    "page_info",
    "page_number",
    "aside_text",
}
FIGURE_TYPES = {"figure", "chart", "figure_group"}
TABLE_TYPES = {"table", "table_continue"}
FORMULA_TYPES = {"formula_isolated"}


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
    return left, top, right, bottom


def _element_text(element):
    semantic_type = (element.get("semantic_type") or "").strip()
    content = _content_text(element)
    if semantic_type in FIGURE_TYPES:
        return "<figure>"
    if semantic_type in TABLE_TYPES:
        return content
    if semantic_type in FORMULA_TYPES:
        return f"$${content}$$" if content else ""
    return content


def _page_records(page, paper_id, subject):
    page_index = page.get("page_index")
    page_id = str(page.get("id") or "").strip()
    if not page_id:
        page_id = f"p{page_index}"
    pair_id = page_id.replace("/", "_").replace("\\", "_")
    graphic_ref = f"{pair_id}.jpg"

    elements = page.get("elements") or []
    indexed = list(enumerate(elements))
    indexed.sort(key=lambda item: (item[1].get("order") is None, item[1].get("order") or 0, item[0]))

    parts = []
    left = top = math.inf
    right = bottom = -math.inf
    has_bbox = False
    for _, element in indexed:
        if element.get("is_child") is True:
            continue
        semantic_type = (element.get("semantic_type") or "").strip()
        if semantic_type in EXCLUDED_TYPES:
            continue
        text = _element_text(element)
        if not text:
            continue
        element_left, element_top, element_right, element_bottom = _bbox_values(element)
        if element_left >= element_right or element_top >= element_bottom:
            raise ValueError(f"page {page_index} bbox 非法")
        parts.append(text)
        left = min(left, element_left)
        top = min(top, element_top)
        right = max(right, element_right)
        bottom = max(bottom, element_bottom)
        has_bbox = True

    if not parts or not has_bbox:
        return None, None

    page_text = "\n".join(parts).strip()
    if not page_text:
        return None, None

    x0 = int(math.floor(left))
    y0 = int(math.floor(top))
    x1 = int(math.ceil(right))
    y1 = int(math.ceil(bottom))
    if x1 <= x0 or y1 <= y0:
        raise ValueError(f"page {page_index} bbox 裁剪后为空")

    width = x1 - x0
    height = y1 - y0
    record = {
        "paper_id": paper_id,
        "pair_id": pair_id,
        "graphic_ref": graphic_ref,
        "page_text": page_text,
        "img_width": width,
        "img_height": height,
        "page_tokens": len(page_text.split()),
        "subject": subject,
        "batch_id": "",
    }
    figure = {
        "page_index": page_index,
        "width": page.get("width", 0),
        "height": page.get("height", 0),
        "images": [{"graphic_ref": graphic_ref, "bbox": [x0, y0, x1, y1]}],
    }
    return record, figure


def run(ocr_json_path, pdf_path, output_jsonl, paper_id="", subject=""):
    summary = {
        "status": "failed",
        "ocr_json_path": ocr_json_path,
        "pdf_path": pdf_path,
        "output_jsonl": output_jsonl,
        "page_count": 0,
        "record_count": 0,
        "success_count": 0,
        "failed_count": 0,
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

    output_dir = os.path.dirname(os.path.abspath(output_jsonl))
    os.makedirs(output_dir, exist_ok=True)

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
            record, figure = _page_records(page, resolved_paper_id, resolved_subject)
            if record is None:
                continue
            records.append(record)
            figures.append(figure)
        except Exception as exc:
            page_index = page.get("page_index")
            errors.append(f"page {page_index}: {exc}")

    if not records:
        summary["errors"].extend(errors[:20])
        summary["errors"].append("No page")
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

    summary["record_count"] = len(records)
    summary["success_count"] = 1
    summary["errors"].extend(errors[:20])
    summary["status"] = "partial" if errors else "success"
    return summary, 0


def main():
    parser = argparse.ArgumentParser(description="OCR页面图文对提取：OCR JSON + PDF → JSONL。")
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
