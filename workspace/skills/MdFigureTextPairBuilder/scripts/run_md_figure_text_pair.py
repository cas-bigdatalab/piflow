#!/usr/bin/env python3
"""MD 论文图文对生产：解压输入 ZIP，解析 Markdown 并输出 Parquet 结果 ZIP。"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from io import BytesIO

import pyarrow as pa
import pyarrow.parquet as pq
from PIL import Image

IMAGE_RE = re.compile(r"!\[[^\]]*\]\(\s*([^)\s]+)\s*\)")
CAPTION_PATTERNS = [
    re.compile(r"^\s*(?:Figure|Fig\.?)\s*([0-9]+[A-Za-z]?)\b", re.IGNORECASE),
    re.compile(r"^\s*图\s*([0-9]+[A-Za-z]?)"),
]

MAX_ZIP_FILES = 50000
MAX_UNCOMPRESSED_BYTES = 4 * 1024 ** 3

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


def _caption_label(line):
    for pattern in CAPTION_PATTERNS:
        match = pattern.match(line)
        if match:
            number = match.group(1)
            return f"图{number}" if line.strip().startswith("图") else f"Figure {number}"
    return ""


def _ref_pattern(label):
    if label.startswith("图"):
        return re.compile(r"图\s*" + re.escape(label[1:]) + r"(?![0-9A-Za-z])")
    number = label.split()[-1]
    return re.compile(
        r"(?:Figure|Fig\.?)\s*" + re.escape(number) + r"(?![0-9A-Za-z])",
        re.IGNORECASE,
    )


def _safe_extract(input_zip, dest_dir):
    with zipfile.ZipFile(input_zip) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_FILES:
            raise ValueError(f"压缩包文件数超过限制: {len(infos)}")
        total_size = 0
        for info in infos:
            raw_name = info.filename or ""
            if not raw_name or raw_name.endswith("/"):
                continue
            if info.flag_bits & 0x1:
                raise ValueError("不支持加密压缩包")
            name = raw_name.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise ValueError(f"压缩包包含非法绝对路径: {raw_name}")
            parts = [part for part in name.split("/") if part not in ("", ".")]
            if not parts or any(part == ".." for part in parts):
                raise ValueError(f"压缩包包含非法路径: {raw_name}")
            if "__MACOSX" in parts or parts[-1] in (".DS_Store", "Thumbs.db"):
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                continue
            total_size += info.file_size
            if total_size > MAX_UNCOMPRESSED_BYTES:
                raise ValueError("压缩包解压后体积超过限制")
            target = os.path.join(dest_dir, *parts)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with archive.open(info) as source, open(target, "wb") as output:
                shutil.copyfileobj(source, output)


def _find_markdown_files(root_dir):
    markdown_files = []
    for current_root, _, files in os.walk(root_dir):
        for name in files:
            if name.lower().endswith(".md"):
                path = os.path.join(current_root, name)
                markdown_files.append((os.path.relpath(path, root_dir).replace("\\", "/"), path))
    markdown_files.sort(key=lambda item: item[0])
    return markdown_files


def _resolve_image(raw_ref, md_dir):
    raw = str(raw_ref or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        raw = raw.rstrip("/").split("/")[-1]
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    return os.path.normpath(os.path.join(md_dir, raw.lstrip("/")))


def _zip_relative(path, zip_root):
    try:
        relative = os.path.relpath(os.path.abspath(path), os.path.abspath(zip_root))
        if relative.startswith(".."):
            return path.replace("\\", "/")
        return relative.replace("\\", "/")
    except Exception:
        return path.replace("\\", "/")


def _image_size(path):
    try:
        with Image.open(path) as image:
            return int(image.width), int(image.height)
    except Exception:
        return 0, 0


def _build_paragraphs(lines, excluded_lines):
    paragraphs = []
    buffer = []
    in_table = False

    def flush():
        if buffer:
            paragraphs.append(" ".join(buffer))
            buffer.clear()

    for index, line in enumerate(lines):
        stripped = line.strip()
        if index in excluded_lines:
            flush()
            continue
        if not stripped:
            flush()
            continue
        if stripped.startswith("<table"):
            flush()
            in_table = "</table>" not in stripped
            continue
        if in_table:
            if "</table>" in stripped:
                in_table = False
            continue
        if stripped.startswith("|"):
            flush()
            continue
        if re.match(r"^#{1,6}\s", stripped):
            flush()
            continue
        if IMAGE_RE.search(stripped):
            flush()
            continue
        if re.match(r"^\s*(?:[-*+]|\d+\.)\s+", line):
            flush()
            continue
        if re.match(r"^\s*\$\$.*\$\$\s*$", stripped):
            flush()
            continue
        buffer.append(stripped)
    flush()
    return paragraphs


def _extract_paper(md_path, paper_id, subject, zip_root, min_edge, max_aspect, min_caption_tokens, min_inline_refs):
    with open(md_path, "r", encoding="utf-8", errors="replace") as handle:
        lines = handle.read().splitlines()

    md_dir = os.path.dirname(os.path.abspath(md_path))
    images = []
    for index, line in enumerate(lines):
        for match in IMAGE_RE.finditer(line):
            images.append({"line_index": index, "ref": match.group(1)})

    caption_lines = set()
    figures = []
    for order, image in enumerate(images):
        line_index = image["line_index"]
        caption = ""
        label = ""
        caption_index = -1
        for direction in (1, -1):
            probe = line_index + direction
            while 0 <= probe < len(lines) and not lines[probe].strip():
                probe += direction
            if not (0 <= probe < len(lines)):
                continue
            candidate = lines[probe].strip()
            candidate_label = _caption_label(candidate)
            if candidate_label:
                caption = candidate
                label = candidate_label
                caption_index = probe
                break

        if caption_index >= 0:
            caption_lines.add(caption_index)

        figures.append({"order": order, "ref": image["ref"], "caption": caption, "label": label})

    paragraphs = _build_paragraphs(lines, caption_lines)

    kept = []
    for figure in figures:
        resolved = _resolve_image(figure["ref"], md_dir)
        width, height = _image_size(resolved)
        caption_tokens = len(figure["caption"].split())

        inline_references = []
        if figure["label"]:
            pattern = _ref_pattern(figure["label"])
            for paragraph in paragraphs:
                if pattern.search(paragraph) and paragraph not in inline_references:
                    inline_references.append(paragraph)

        keep = caption_tokens >= min_caption_tokens or len(inline_references) >= min_inline_refs
        keep = keep and width >= min_edge and height >= min_edge
        if keep and width > 0 and height > 0:
            keep = max(width, height) / min(width, height) <= max_aspect
        if not keep:
            continue

        kept.append(
            {
                "paper_id": paper_id,
                "pair_id": f"{paper_id}_{figure['order']}",
                "graphic_ref": _zip_relative(resolved, zip_root) if resolved else "",
                "fig_caption": figure["caption"],
                "img_width": width,
                "img_height": height,
                "caption_tokens": caption_tokens,
                "inline_reference_num": len(inline_references),
                "inline_references": json.dumps(inline_references, ensure_ascii=False),
                "subject": subject,
                "batch_id": "",
            }
        )
    return kept, len(figures)


def run(
    input_zip,
    output_zip,
    min_image_edge=200,
    max_aspect_ratio=3.0,
    min_caption_tokens=10,
    min_inline_references=1,
    min_rows_per_file=5000,
    file_prefix="part",
):
    summary = {
        "status": "failed",
        "input_zip": input_zip,
        "output_zip": output_zip,
        "md_count": 0,
        "pair_count_before_filter": 0,
        "pair_count": 0,
        "files": [],
        "errors": [],
        "skipped": [],
    }

    if not input_zip or not os.path.exists(input_zip):
        summary["errors"].append(f"输入 ZIP 不存在: {input_zip}")
        return summary, 1
    if not zipfile.is_zipfile(input_zip):
        summary["errors"].append(f"输入文件不是合法 ZIP: {input_zip}")
        return summary, 1

    min_edge = max(0, _as_int(min_image_edge, 200))
    max_aspect = _as_float(max_aspect_ratio, 3.0)
    min_caption = max(0, _as_int(min_caption_tokens, 10))
    min_refs = max(0, _as_int(min_inline_references, 1))
    min_rows = max(1, _as_int(min_rows_per_file, 5000))
    prefix = str(file_prefix or "part").strip() or "part"

    output_dir = os.path.dirname(os.path.abspath(output_zip))
    os.makedirs(output_dir, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="md_figure_pair_") as work_dir:
        try:
            _safe_extract(input_zip, work_dir)
        except Exception as exc:
            summary["errors"].append(f"解压失败: {exc}")
            return summary, 1

        markdown_files = _find_markdown_files(work_dir)
        summary["md_count"] = len(markdown_files)
        if not markdown_files:
            summary["errors"].append("压缩包内未找到 Markdown 文件")
            return summary, 1

        buffer = []
        file_index = 0
        used_paper_ids = set()

        with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:

            def write_batch():
                nonlocal file_index
                if not buffer:
                    return
                batch_id = f"{prefix}-{file_index:04d}"
                for item in buffer:
                    item["batch_id"] = batch_id
                sink = BytesIO()
                pq.write_table(pa.Table.from_pylist(buffer, schema=SCHEMA), sink, compression="snappy")
                archive.writestr(f"{batch_id}.parquet", sink.getvalue())
                summary["files"].append(f"{batch_id}.parquet")
                summary["pair_count"] += len(buffer)
                file_index += 1
                buffer.clear()

            for relative_path, md_path in markdown_files:
                base_id = os.path.splitext(os.path.basename(md_path))[0]
                paper_id = base_id
                suffix = 2
                while paper_id in used_paper_ids:
                    paper_id = f"{base_id}_{suffix}"
                    suffix += 1
                used_paper_ids.add(paper_id)

                try:
                    pairs, total_figures = _extract_paper(
                        md_path,
                        paper_id,
                        "",
                        work_dir,
                        min_edge,
                        max_aspect,
                        min_caption,
                        min_refs,
                    )
                except Exception as exc:
                    summary["errors"].append(f"{relative_path} 解析失败: {exc}")
                    continue

                summary["pair_count_before_filter"] += total_figures
                if not pairs:
                    summary["skipped"].append(f"无有效图文对: {relative_path}")
                    continue

                if buffer and len(buffer) >= min_rows:
                    write_batch()
                buffer.extend(pairs)

            write_batch()

    if summary["pair_count"] <= 0:
        if os.path.exists(output_zip):
            os.remove(output_zip)
        summary["status"] = "failed"
        return summary, 1
    summary["status"] = "partial" if summary["errors"] else "success"
    return summary, 0


def main():
    parser = argparse.ArgumentParser(description="MD 论文图文对生产：解压输入 ZIP 并输出 Parquet 结果 ZIP。")
    parser.add_argument("--input_zip", required=True, help="输入 ZIP（包含 md 与图片）")
    parser.add_argument("--output_zip", required=True, help="输出 ZIP（包含 Parquet 文件）")
    parser.add_argument("--min_image_edge", default="200", help="图像最小边长")
    parser.add_argument("--max_aspect_ratio", default="3", help="图像最大纵横比")
    parser.add_argument("--min_caption_tokens", default="10", help="图注最小单词数")
    parser.add_argument("--min_inline_references", default="1", help="最少文内引用段落数")
    parser.add_argument("--min_rows_per_file", default="5000", help="单个 Parquet 最少行数")
    parser.add_argument("--file_prefix", default="part", help="产物文件名前缀与 batch_id 前缀")
    args = parser.parse_args()

    summary, code = run(
        input_zip=args.input_zip,
        output_zip=args.output_zip,
        min_image_edge=args.min_image_edge,
        max_aspect_ratio=args.max_aspect_ratio,
        min_caption_tokens=args.min_caption_tokens,
        min_inline_references=args.min_inline_references,
        min_rows_per_file=args.min_rows_per_file,
        file_prefix=args.file_prefix,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    sys.exit(code)


if __name__ == "__main__":
    main()
