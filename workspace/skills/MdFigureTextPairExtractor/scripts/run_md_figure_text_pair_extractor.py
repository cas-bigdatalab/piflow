#!/usr/bin/env python3
"""MD图文对提取：解压 ZIP，解析 Markdown 的图片、图注与文内引用，输出 JSONL。"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile

from PIL import Image

IMAGE_RE = re.compile(r"!\[[^\]]*\]\(\s*([^)\s]+)\s*\)")
CAPTION_PATTERNS = [
    re.compile(r"^\s*(?:Figure|Fig\.?)\s*([0-9]+[A-Za-z]?)\b", re.IGNORECASE),
    re.compile(r"^\s*图\s*([0-9]+[A-Za-z]?)"),
]

MAX_ZIP_FILES = 50000
MAX_UNCOMPRESSED_BYTES = 4 * 1024 ** 3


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


def _parse_markdown(md_path, paper_id, zip_root):
    with open(md_path, "r", encoding="utf-8", errors="replace") as handle:
        lines = handle.read().splitlines()

    md_dir = os.path.dirname(os.path.abspath(md_path))
    images = []
    for index, line in enumerate(lines):
        for match in IMAGE_RE.finditer(line):
            images.append({"line_index": index, "ref": match.group(1)})

    caption_lines = set()
    resolved_figures = []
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

        resolved_figures.append(
            {"order": order, "ref": image["ref"], "caption": caption, "label": label}
        )

    paragraphs = _build_paragraphs(lines, caption_lines)
    figures = []
    records = []
    for figure in resolved_figures:
        resolved = _resolve_image(figure["ref"], md_dir)
        graphic_ref = _zip_relative(resolved, zip_root) if resolved else ""
        width, height = _image_size(resolved)
        caption_tokens = len(figure["caption"].split())
        inline_references = []
        if figure["label"]:
            pattern = _ref_pattern(figure["label"])
            for paragraph in paragraphs:
                if pattern.search(paragraph) and paragraph not in inline_references:
                    inline_references.append(paragraph)

        pair_id = f"{paper_id}_{figure['order']}"
        figures.append(
            {
                "pair_id": pair_id,
                "graphic_ref": graphic_ref,
                "fig_label": figure["label"],
                "fig_caption": figure["caption"],
                "inline_references": [{"text": text} for text in inline_references],
                "image_width": width,
                "image_height": height,
            }
        )
        records.append(
            {
                "paper_id": paper_id,
                "pair_id": pair_id,
                "graphic_ref": graphic_ref,
                "fig_caption": figure["caption"],
                "img_width": width,
                "img_height": height,
                "caption_tokens": caption_tokens,
                "inline_reference_num": len(inline_references),
                "inline_references": json.dumps(inline_references, ensure_ascii=False),
                "subject": "",
                "batch_id": "",
            }
        )
    return figures, records


def run(input_zip, output_jsonl):
    summary = {
        "status": "failed",
        "input_zip": input_zip,
        "output_jsonl": output_jsonl,
        "md_count": 0,
        "figure_count": 0,
        "record_count": 0,
        "success_count": 0,
        "failed_count": 0,
        "errors": [],
    }

    if not input_zip or not os.path.exists(input_zip):
        summary["errors"].append(f"输入 ZIP 不存在: {input_zip}")
        return summary, 1
    if not zipfile.is_zipfile(input_zip):
        summary["errors"].append(f"输入文件不是合法 ZIP: {input_zip}")
        return summary, 1

    output_dir = os.path.dirname(os.path.abspath(output_jsonl))
    os.makedirs(output_dir, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="md_pair_extract_") as work_dir:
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

        used_paper_ids = set()
        rows = []
        for relative_path, md_path in markdown_files:
            base_id = os.path.splitext(os.path.basename(md_path))[0]
            paper_id = base_id
            suffix = 2
            while paper_id in used_paper_ids:
                paper_id = f"{base_id}_{suffix}"
                suffix += 1
            used_paper_ids.add(paper_id)

            figures = []
            records = []
            success = True
            error = ""
            try:
                figures, records = _parse_markdown(md_path, paper_id, work_dir)
                if not figures:
                    success = False
                    error = "No figure"
            except Exception as exc:
                success = False
                error = str(exc)

            summary["figure_count"] += len(figures)
            summary["record_count"] += len(records)
            if success:
                summary["success_count"] += 1
            else:
                summary["failed_count"] += 1

            rows.append(
                {
                    "paper_id": paper_id,
                    "paper_info": json.dumps({"source_md": relative_path}, ensure_ascii=False),
                    "location": relative_path,
                    "figures": json.dumps(figures, ensure_ascii=False),
                    "parquet_records": json.dumps(records, ensure_ascii=False),
                    "processing_success": success,
                    "processing_error": error,
                }
            )

        with open(output_jsonl, "w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    summary["status"] = "partial" if summary["failed_count"] else "success"
    return summary, 0


def main():
    parser = argparse.ArgumentParser(description="MD图文对提取：解压 ZIP 并输出 JSONL。")
    parser.add_argument("--input_zip", required=True, help="输入 ZIP（包含 md 与图片）")
    parser.add_argument("--output_jsonl", required=True, help="输出 JSONL 路径")
    args = parser.parse_args()

    summary, code = run(input_zip=args.input_zip, output_jsonl=args.output_jsonl)
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    sys.exit(code)


if __name__ == "__main__":
    main()
