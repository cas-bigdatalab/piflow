#!/usr/bin/env python3
"""图文对批量存储：按 paper_id 边界切分 Parquet，并打包为输出 ZIP。"""

import argparse
import json
import os
import sys
import zipfile
from io import BytesIO

import pyarrow as pa
import pyarrow.parquet as pq

SCHEMA = pa.schema(
    [
        ("paper_id", pa.string()),
        ("pair_id", pa.string()),
        ("graphic_ref", pa.string()),
        ("fig_caption", pa.string()),
        ("img_width", pa.int32()),
        ("img_height", pa.int32()),
        ("caption_tokens", pa.int32()),
        ("inline_reference_num", pa.int32()),
        ("inline_references", pa.string()),
        ("subject", pa.string()),
        ("batch_id", pa.string()),
    ]
)

PAGE_SCHEMA = pa.schema(
    [
        ("paper_id", pa.string()),
        ("pair_id", pa.string()),
        ("graphic_ref", pa.string()),
        ("page_text", pa.string()),
        ("img_width", pa.int32()),
        ("img_height", pa.int32()),
        ("page_tokens", pa.int32()),
        ("subject", pa.string()),
        ("batch_id", pa.string()),
    ]
)

FORMULA_SCHEMA = pa.schema(
    [
        ("paper_id", pa.string()),
        ("pair_id", pa.string()),
        ("graphic_ref", pa.string()),
        ("formula_caption", pa.string()),
        ("formula_paragraph", pa.string()),
        ("formula_latex", pa.string()),
        ("img_width", pa.int32()),
        ("img_height", pa.int32()),
        ("paragraph_tokens", pa.int32()),
        ("inline_reference_num", pa.int32()),
        ("inline_references", pa.string()),
        ("subject", pa.string()),
        ("batch_id", pa.string()),
    ]
)

TABLE_SCHEMA = pa.schema(
    [
        ("paper_id", pa.string()),
        ("pair_id", pa.string()),
        ("graphic_ref", pa.string()),
        ("table_caption", pa.string()),
        ("table_footnote", pa.string()),
        ("table_html", pa.string()),
        ("img_width", pa.int32()),
        ("img_height", pa.int32()),
        ("caption_tokens", pa.int32()),
        ("inline_reference_num", pa.int32()),
        ("inline_references", pa.string()),
        ("subject", pa.string()),
        ("batch_id", pa.string()),
    ]
)


def _as_int(value, default=0):
    try:
        if value is None or str(value).strip() == "":
            return default
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _load_list(value):
    if isinstance(value, list):
        return value
    if not value:
        return []
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _normalize_record(record):
    inline_references = record.get("inline_references", "")
    if not isinstance(inline_references, str):
        inline_references = json.dumps(inline_references, ensure_ascii=False)
    return {
        "paper_id": str(record.get("paper_id", "")),
        "pair_id": str(record.get("pair_id", "")),
        "graphic_ref": str(record.get("graphic_ref", "")),
        "fig_caption": str(record.get("fig_caption", "")),
        "img_width": _as_int(record.get("img_width")),
        "img_height": _as_int(record.get("img_height")),
        "caption_tokens": _as_int(record.get("caption_tokens")),
        "inline_reference_num": _as_int(record.get("inline_reference_num")),
        "inline_references": inline_references,
        "subject": str(record.get("subject", "")),
        "batch_id": "",
    }


def _normalize_page_record(record):
    return {
        "paper_id": str(record.get("paper_id", "")),
        "pair_id": str(record.get("pair_id", "")),
        "graphic_ref": str(record.get("graphic_ref", "")),
        "page_text": str(record.get("page_text", "")),
        "img_width": _as_int(record.get("img_width")),
        "img_height": _as_int(record.get("img_height")),
        "page_tokens": _as_int(record.get("page_tokens")),
        "subject": str(record.get("subject", "")),
        "batch_id": "",
    }


def _normalize_formula_record(record):
    inline_references = record.get("inline_references", "")
    if not isinstance(inline_references, str):
        inline_references = json.dumps(inline_references, ensure_ascii=False)
    return {
        "paper_id": str(record.get("paper_id", "")),
        "pair_id": str(record.get("pair_id", "")),
        "graphic_ref": str(record.get("graphic_ref", "")),
        "formula_caption": str(record.get("formula_caption", "")),
        "formula_paragraph": str(record.get("formula_paragraph", "")),
        "formula_latex": str(record.get("formula_latex", "")),
        "img_width": _as_int(record.get("img_width")),
        "img_height": _as_int(record.get("img_height")),
        "paragraph_tokens": _as_int(record.get("paragraph_tokens")),
        "inline_reference_num": _as_int(record.get("inline_reference_num")),
        "inline_references": inline_references,
        "subject": str(record.get("subject", "")),
        "batch_id": "",
    }


def _normalize_table_record(record):
    inline_references = record.get("inline_references", "")
    if not isinstance(inline_references, str):
        inline_references = json.dumps(inline_references, ensure_ascii=False)
    return {
        "paper_id": str(record.get("paper_id", "")),
        "pair_id": str(record.get("pair_id", "")),
        "graphic_ref": str(record.get("graphic_ref", "")),
        "table_caption": str(record.get("table_caption", "")),
        "table_footnote": str(record.get("table_footnote", "")),
        "table_html": str(record.get("table_html", "")),
        "img_width": _as_int(record.get("img_width")),
        "img_height": _as_int(record.get("img_height")),
        "caption_tokens": _as_int(record.get("caption_tokens")),
        "inline_reference_num": _as_int(record.get("inline_reference_num")),
        "inline_references": inline_references,
        "subject": str(record.get("subject", "")),
        "batch_id": "",
    }


def run(input_jsonl, output_zip, min_rows_per_file=5000, file_prefix="part"):
    summary = {
        "status": "failed",
        "input_jsonl": input_jsonl,
        "output_zip": output_zip,
        "row_count": 0,
        "paper_count": 0,
        "pair_count": 0,
        "files": [],
        "skipped_failed": 0,
        "errors": [],
    }

    if not input_jsonl or not os.path.exists(input_jsonl):
        summary["errors"].append(f"输入 JSONL 不存在: {input_jsonl}")
        return summary, 1

    min_rows = max(1, _as_int(min_rows_per_file, 5000))
    prefix = str(file_prefix or "part").strip() or "part"
    output_dir = os.path.dirname(os.path.abspath(output_zip))
    os.makedirs(output_dir, exist_ok=True)

    rows = []
    with open(input_jsonl, "r", encoding="utf-8-sig") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))

    if not rows:
        summary["errors"].append("输入 JSONL 没有记录")
        return summary, 1

    page_mode = False
    formula_mode = False
    table_mode = False
    for row in rows:
        for record in _load_list(row.get("parquet_records")):
            if not isinstance(record, dict):
                continue
            if "page_text" in record:
                page_mode = True
            elif "formula_latex" in record:
                formula_mode = True
            elif "table_html" in record:
                table_mode = True
        if page_mode:
            break
    if page_mode:
        schema = PAGE_SCHEMA
        normalize = _normalize_page_record
        summary["schema"] = "page"
    elif formula_mode:
        schema = FORMULA_SCHEMA
        normalize = _normalize_formula_record
        summary["schema"] = "formula"
    elif table_mode:
        schema = TABLE_SCHEMA
        normalize = _normalize_table_record
        summary["schema"] = "table"
    else:
        schema = SCHEMA
        normalize = _normalize_record
        summary["schema"] = "image_text_pair"

    buffer = []
    file_index = 0

    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:

        def write_batch():
            nonlocal file_index
            if not buffer:
                return
            batch_id = f"{prefix}-{file_index:04d}"
            for item in buffer:
                item["batch_id"] = batch_id
            sink = BytesIO()
            pq.write_table(pa.Table.from_pylist(buffer, schema=schema), sink, compression="snappy")
            archive.writestr(f"{batch_id}.parquet", sink.getvalue())
            summary["files"].append(f"{batch_id}.parquet")
            summary["pair_count"] += len(buffer)
            file_index += 1
            buffer.clear()

        for row in rows:
            summary["row_count"] += 1
            if not row.get("processing_success", True):
                summary["skipped_failed"] += 1
                continue
            records = _load_list(row.get("parquet_records"))
            if not records:
                summary["skipped_failed"] += 1
                continue

            normalized = [normalize(record) for record in records if isinstance(record, dict)]
            if not normalized:
                summary["skipped_failed"] += 1
                continue

            if buffer and len(buffer) >= min_rows:
                write_batch()
            buffer.extend(normalized)
            summary["paper_count"] += 1

        write_batch()

    if summary["pair_count"] <= 0:
        if os.path.exists(output_zip):
            os.remove(output_zip)
        summary["status"] = "failed"
        summary["errors"].append("没有可写入的图文对记录")
        return summary, 1

    summary["status"] = "partial" if summary["skipped_failed"] else "success"
    return summary, 0


def main():
    parser = argparse.ArgumentParser(description="图文对批量存储：按论文边界切分 Parquet 并输出 ZIP。")
    parser.add_argument("--input_jsonl", required=True, help="输入 JSONL 路径")
    parser.add_argument("--output_zip", required=True, help="输出 ZIP（包含 Parquet）")
    parser.add_argument("--min_rows_per_file", default="5000", help="单个 Parquet 最少行数")
    parser.add_argument("--file_prefix", default="part", help="产物文件名前缀与 batch_id 前缀")
    args = parser.parse_args()

    summary, code = run(
        input_jsonl=args.input_jsonl,
        output_zip=args.output_zip,
        min_rows_per_file=args.min_rows_per_file,
        file_prefix=args.file_prefix,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    sys.exit(code)


if __name__ == "__main__":
    main()
