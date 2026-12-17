#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Document Deduplicator：基于 MD5 的文档级精确去重，支持 json / jsonl / txt。"""

import argparse
import csv
import hashlib
import json
import os
import re
import string

COMMON_ENCODINGS = ["utf-8", "utf-8-sig", "gbk", "gb18030", "big5", "iso-8859-1"]


def _detect_encoding(file_path):
    for encoding in COMMON_ENCODINGS:
        try:
            with open(file_path, "r", encoding=encoding) as handle:
                handle.read()
            return encoding
        except (UnicodeDecodeError, UnicodeError):
            continue
    return "utf-8"


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "y", "on"}


def _read_records(file_path, text_key="text"):
    ext = os.path.splitext(file_path)[1].lower()
    encoding = _detect_encoding(file_path)
    if ext == ".jsonl":
        records = []
        with open(file_path, "r", encoding=encoding) as handle:
            for line in handle:
                line = line.strip()
                if line:
                    records.append(json.loads(line))
        return records
    if ext == ".json":
        with open(file_path, "r", encoding=encoding) as handle:
            data = json.load(handle)
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return data["data"]
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and text_key in data:
            return [data]
        raise ValueError("JSON 需要是记录数组或带 data 字段的对象")
    if ext == ".txt":
        records = []
        with open(file_path, "r", encoding=encoding) as handle:
            for line in handle:
                value = line.strip()
                if value:
                    records.append({text_key: value})
        return records
    if ext == ".csv":
        with open(file_path, "r", encoding=encoding, newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle)]
    raise ValueError(f"不支持的文件格式: {ext}，支持 json / jsonl / txt / csv")


def _write_records(records, file_path, text_key="text"):
    os.makedirs(os.path.dirname(os.path.abspath(file_path)), exist_ok=True)
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".jsonl":
        with open(file_path, "w", encoding="utf-8") as handle:
            for item in records:
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")
        return
    if ext == ".json":
        with open(file_path, "w", encoding="utf-8") as handle:
            json.dump(records, handle, ensure_ascii=False, indent=2)
        return
    if ext == ".txt":
        with open(file_path, "w", encoding="utf-8") as handle:
            for item in records:
                if text_key in item:
                    handle.write(str(item[text_key]) + "\n")
        return
    if ext == ".csv":
        fieldnames = []
        for item in records:
            if isinstance(item, dict):
                for key in item:
                    if key not in fieldnames:
                        fieldnames.append(key)
        with open(file_path, "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for item in records:
                if isinstance(item, dict):
                    writer.writerow({key: item.get(key, "") for key in fieldnames})
        return
    raise ValueError(f"不支持的文件格式: {ext}，支持 json / jsonl / txt / csv")


class DocumentDeduplicator:
    """使用 MD5 精确匹配删除重复文档。"""

    def __init__(self, text_key="text", lowercase=False, ignore_non_character=False):
        self.text_key = text_key
        self.lowercase = lowercase
        self.remove_non_character_regex = (
            re.compile(r"\s+|\d+|[" + re.escape(string.punctuation) + r"]")
            if ignore_non_character
            else None
        )

    def compute_hash(self, text):
        value = str(text or "")
        if self.lowercase:
            value = value.lower()
        if self.remove_non_character_regex:
            value = self.remove_non_character_regex.sub("", value)
        return hashlib.md5(value.strip().encode("utf-8")).hexdigest()

    def process(self, records):
        seen = set()
        kept = []
        duplicates = {}
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get(self.text_key), str):
                kept.append(record)
                continue
            hash_value = self.compute_hash(record[self.text_key])
            if hash_value in seen:
                duplicates.setdefault(hash_value, []).append(record)
                continue
            seen.add(hash_value)
            kept.append(record)
        return kept, duplicates


def process1(
    input_file,
    output_file=None,
    duplicate_file="duplicate_pairs.txt",
    text_key="text",
    lowercase=False,
    ignore_non_character=False,
    show_num=10,
):
    """文档级精确去重入口。"""
    if not os.path.exists(input_file):
        raise ValueError(f"Input file not found: {input_file}")
    records = _read_records(input_file, text_key)
    deduplicator = DocumentDeduplicator(
        text_key=text_key,
        lowercase=_parse_bool(lowercase),
        ignore_non_character=_parse_bool(ignore_non_character),
    )
    kept, duplicates = deduplicator.process(records)

    if not output_file:
        base, ext = os.path.splitext(input_file)
        output_file = f"{base}_deduplicated{ext}"
    _write_records(kept, output_file, text_key)

    if duplicate_file:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(duplicate_file)), exist_ok=True)
            with open(duplicate_file, "w", encoding="utf-8") as handle:
                for hash_value, samples in list(duplicates.items())[: max(0, int(show_num))]:
                    handle.write(f"Hash: {hash_value}\n")
                    for index, sample in enumerate(samples, start=1):
                        handle.write(f"Sample {index}: {str(sample.get(text_key, ''))[:200]}\n")
                    handle.write("\n")
        except OSError:
            pass

    return {
        "input_size": len(records),
        "output_size": len(kept),
        "removed_size": len(records) - len(kept),
        "output_file": output_file,
        "duplicate_file": duplicate_file,
    }


def main():
    parser = argparse.ArgumentParser(description="Document-level deduplication tool")
    parser.add_argument("--input", dest="input_file", required=True)
    parser.add_argument("--output", dest="output_file")
    parser.add_argument("--duplicate_file", default="duplicate_pairs.txt")
    parser.add_argument("--text_key", default="text")
    parser.add_argument(
        "--lowercase", nargs="?", const=True, type=_parse_bool, default=False
    )
    parser.add_argument(
        "--ignore_non_character", nargs="?", const=True, type=_parse_bool, default=False
    )
    parser.add_argument("--show_num", type=int, default=10)
    args = parser.parse_args()

    result = process1(
        input_file=args.input_file,
        output_file=args.output_file,
        duplicate_file=args.duplicate_file,
        text_key=args.text_key,
        lowercase=args.lowercase,
        ignore_non_character=args.ignore_non_character,
        show_num=args.show_num,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
