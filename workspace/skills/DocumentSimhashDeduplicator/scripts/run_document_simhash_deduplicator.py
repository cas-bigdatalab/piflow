#!/usr/bin/env python3
"""文档级 SimHash 近似去重：分词、分块索引、汉明距离判定，保留首次出现的样本。"""

import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata

MASK64 = (1 << 64) - 1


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


def _strip_punctuation(text, pattern):
    if pattern in ("\\p{P}", r"\p{P}", "\\p{P}", "p{P}"):
        return "".join(ch for ch in text if not unicodedata.category(ch).startswith("P"))
    return re.sub(pattern, "", text)


def _tokenize(text, tokenization):
    if tokenization == "character":
        return list(text)
    return re.findall(r"\S+", text)


def _shingles(tokens, window_size):
    if not tokens:
        return []
    if window_size <= 1:
        return tokens
    return [" ".join(tokens[index : index + window_size]) for index in range(len(tokens) - window_size + 1)] or tokens


def _hash64(value):
    digest = hashlib.blake2b(value.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big")


def compute_simhash(text, tokenization="space", window_size=3, lowercase=True, ignore_pattern=None):
    value = str(text or "")
    if lowercase:
        value = value.lower()
    if ignore_pattern:
        value = _strip_punctuation(value, ignore_pattern)
    shingles = _shingles(_tokenize(value, tokenization), window_size)
    if not shingles:
        return 0
    weights = [0] * 64
    for shingle in shingles:
        hashed = _hash64(shingle)
        for bit in range(64):
            weights[bit] += 1 if (hashed >> bit) & 1 else -1
    result = 0
    for bit in range(64):
        if weights[bit] > 0:
            result |= 1 << bit
    return result


def _block_ranges(num_blocks):
    ranges = []
    for index in range(num_blocks):
        start = index * 64 // num_blocks
        end = (index + 1) * 64 // num_blocks
        ranges.append((start, end - start))
    return ranges


def _band_keys(value, ranges):
    keys = []
    for start, length in ranges:
        mask = (1 << length) - 1
        keys.append((start, (value >> start) & mask))
    return keys


def run(
    input_path,
    output_path,
    tokenization="space",
    window_size=3,
    lowercase=True,
    ignore_pattern="\\p{P}",
    num_blocks=6,
    hamming_distance=4,
    text_key="text",
):
    records = _load_records(input_path, text_key)
    num_blocks = max(1, min(int(num_blocks), 64))
    hamming_distance = max(0, int(hamming_distance))
    ranges = _block_ranges(num_blocks)

    buckets = {}
    kept = []
    duplicate_count = 0
    for record in records:
        value = record.get(text_key)
        if not isinstance(value, str):
            kept.append(record)
            continue
        signature = compute_simhash(
            value,
            tokenization=tokenization,
            window_size=window_size,
            lowercase=lowercase,
            ignore_pattern=ignore_pattern,
        )
        candidates = set()
        for key in _band_keys(signature, ranges):
            candidates.update(buckets.get(key, ()))
        is_duplicate = any(bin(signature ^ other).count("1") <= hamming_distance for other in candidates)
        if is_duplicate:
            duplicate_count += 1
            continue
        kept.append(record)
        for key in _band_keys(signature, ranges):
            buckets.setdefault(key, set()).add(signature)

    _write_records(kept, output_path)
    return {
        "status": "success",
        "input_path": input_path,
        "output_path": output_path,
        "tokenization": tokenization,
        "window_size": window_size,
        "num_blocks": num_blocks,
        "hamming_distance": hamming_distance,
        "input_count": len(records),
        "output_count": len(kept),
        "removed_count": duplicate_count,
    }


def main():
    parser = argparse.ArgumentParser(description="文档级 SimHash 近似去重")
    parser.add_argument("--input_path", required=True, help="输入 json/jsonl 路径")
    parser.add_argument("--output_path", required=True, help="输出 json/jsonl 路径")
    parser.add_argument("--tokenization", default="space", choices=["space", "character"], help="分词方式")
    parser.add_argument("--window_size", type=int, default=3, help="shingle 窗口大小")
    parser.add_argument("--lowercase", type=lambda value: str(value).lower() == "true", default=True, help="是否转小写")
    parser.add_argument("--ignore_pattern", default="\\p{P}", help="忽略的字符模式，默认去除标点")
    parser.add_argument("--num_blocks", type=int, default=6, help="分块数")
    parser.add_argument("--hamming_distance", type=int, default=4, help="汉明距离阈值")
    parser.add_argument("--text_key", default="text", help="文本字段名")
    args = parser.parse_args()

    try:
        summary = run(
            input_path=args.input_path,
            output_path=args.output_path,
            tokenization=args.tokenization,
            window_size=args.window_size,
            lowercase=args.lowercase,
            ignore_pattern=args.ignore_pattern,
            num_blocks=args.num_blocks,
            hamming_distance=args.hamming_distance,
            text_key=args.text_key,
        )
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False, indent=2))
        sys.exit(1)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
