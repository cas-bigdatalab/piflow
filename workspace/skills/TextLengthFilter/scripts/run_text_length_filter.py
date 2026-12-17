#!/usr/bin/env python3
"""按文本长度过滤：保留字符长度在 [min_len, max_len] 区间内的样本。"""

import argparse
import json
import os
import sys


def _load_records(path, text_key="text"):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".jsonl":
        records = []
        with open(path, "r", encoding="utf-8-sig") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    records.append(json.loads(line))
        return records
    if ext == ".json":
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return data["data"]
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and text_key in data:
            return [data]
        raise ValueError("JSON 需要是记录数组或带 data 字段的对象")
    raise ValueError(f"不支持的文件格式: {ext}，仅支持 json / jsonl")


def _write_records(records, path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".jsonl":
        with open(path, "w", encoding="utf-8") as handle:
            for item in records:
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
        return
    if ext == ".json":
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(records, handle, ensure_ascii=False, indent=2)
        return
    raise ValueError(f"不支持的文件格式: {ext}，仅支持 json / jsonl")


def run(input_path, output_path, min_len=0, max_len=2147483647, text_key="text"):
    records = _load_records(input_path, text_key)
    kept = []
    for record in records:
        value = record.get(text_key)
        if not isinstance(value, str):
            continue
        if min_len <= len(value) <= max_len:
            kept.append(record)

    _write_records(kept, output_path)
    summary = {
        "status": "success",
        "input_path": input_path,
        "output_path": output_path,
        "min_len": min_len,
        "max_len": max_len,
        "input_count": len(records),
        "output_count": len(kept),
        "removed_count": len(records) - len(kept),
    }
    return summary


def main():
    parser = argparse.ArgumentParser(description="按文本长度过滤样本")
    parser.add_argument("--input_path", required=True, help="输入 json/jsonl 路径")
    parser.add_argument("--output_path", required=True, help="输出 json/jsonl 路径")
    parser.add_argument("--min_len", type=int, default=0, help="最小字符长度（含）")
    parser.add_argument("--max_len", type=int, default=2147483647, help="最大字符长度（含）")
    parser.add_argument("--text_key", default="text", help="文本字段名")
    args = parser.parse_args()

    try:
        summary = run(
            input_path=args.input_path,
            output_path=args.output_path,
            min_len=args.min_len,
            max_len=args.max_len,
            text_key=args.text_key,
        )
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False, indent=2))
        sys.exit(1)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
