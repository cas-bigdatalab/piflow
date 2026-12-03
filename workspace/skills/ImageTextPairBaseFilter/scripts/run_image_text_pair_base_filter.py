#!/usr/bin/env python3
"""图文对基础过滤：按图片尺寸、图注词数与文内引用段落数过滤 JSONL 记录。"""

import argparse
import json
import os
import sys


def _as_int(value, default=0):
    try:
        if value is None or str(value).strip() == "":
            return default
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _as_float(value, default=0.0):
    try:
        if value is None or str(value).strip() == "":
            return default
        return float(str(value).strip())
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


def run(
    input_jsonl,
    output_jsonl,
    min_image_edge=200,
    max_aspect_ratio=3.0,
    min_caption_tokens=10,
    min_inline_references=1,
):
    summary = {
        "status": "failed",
        "input_jsonl": input_jsonl,
        "output_jsonl": output_jsonl,
        "row_count": 0,
        "records_before_filter": 0,
        "records_after_filter": 0,
        "empty_after_filter": 0,
        "errors": [],
    }

    if not input_jsonl or not os.path.exists(input_jsonl):
        summary["errors"].append(f"输入 JSONL 不存在: {input_jsonl}")
        return summary, 1

    min_edge = max(0, _as_int(min_image_edge, 200))
    max_aspect = _as_float(max_aspect_ratio, 3.0)
    min_caption = max(0, _as_int(min_caption_tokens, 10))
    min_refs = max(0, _as_int(min_inline_references, 1))

    output_dir = os.path.dirname(os.path.abspath(output_jsonl))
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

    with open(output_jsonl, "w", encoding="utf-8") as handle:
        for row in rows:
            summary["row_count"] += 1
            records = _load_list(row.get("parquet_records"))
            figures = _load_list(row.get("figures"))
            summary["records_before_filter"] += len(records)

            if not row.get("processing_success", True):
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                continue

            figure_map = {
                figure.get("pair_id"): figure
                for figure in figures
                if isinstance(figure, dict) and figure.get("pair_id")
            }
            kept_records = []
            kept_figures = []
            for index, record in enumerate(records):
                if not isinstance(record, dict):
                    continue
                width = _as_int(record.get("img_width"))
                height = _as_int(record.get("img_height"))
                caption_tokens = _as_int(record.get("caption_tokens"))
                reference_num = _as_int(record.get("inline_reference_num"))

                keep = caption_tokens >= min_caption or reference_num >= min_refs
                keep = keep and width >= min_edge and height >= min_edge
                if keep and width > 0 and height > 0:
                    keep = max(width, height) / min(width, height) <= max_aspect
                if not keep:
                    continue

                kept_records.append(record)
                figure = figure_map.get(record.get("pair_id"))
                if figure is None and index < len(figures) and isinstance(figures[index], dict):
                    figure = figures[index]
                if figure is not None:
                    kept_figures.append(figure)

            row["parquet_records"] = json.dumps(kept_records, ensure_ascii=False)
            row["figures"] = json.dumps(kept_figures, ensure_ascii=False)
            if kept_records:
                row["processing_success"] = True
                row["processing_error"] = ""
            else:
                row["processing_success"] = False
                row["processing_error"] = "Empty data after image base filter"
                summary["empty_after_filter"] += 1

            summary["records_after_filter"] += len(kept_records)
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    summary["status"] = "partial" if summary["empty_after_filter"] else "success"
    return summary, 0


def main():
    parser = argparse.ArgumentParser(description="图文对基础过滤：按图片尺寸与图注/引用规则过滤 JSONL。")
    parser.add_argument("--input_jsonl", required=True, help="输入 JSONL 路径")
    parser.add_argument("--output_jsonl", required=True, help="输出 JSONL 路径")
    parser.add_argument("--min_image_edge", default="200", help="图像最小边长")
    parser.add_argument("--max_aspect_ratio", default="3", help="图像最大纵横比")
    parser.add_argument("--min_caption_tokens", default="10", help="图注最小单词数")
    parser.add_argument("--min_inline_references", default="1", help="最少文内引用段落数")
    args = parser.parse_args()

    summary, code = run(
        input_jsonl=args.input_jsonl,
        output_jsonl=args.output_jsonl,
        min_image_edge=args.min_image_edge,
        max_aspect_ratio=args.max_aspect_ratio,
        min_caption_tokens=args.min_caption_tokens,
        min_inline_references=args.min_inline_references,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    sys.exit(code)


if __name__ == "__main__":
    main()
