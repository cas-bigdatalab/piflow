#!/usr/bin/env python3
"""NXML图文对提取：解压 ZIP，解析 PMC NXML 的 fig/caption/rid 引用，读取图片尺寸，输出 JSONL。"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile

from lxml import etree
from PIL import Image

IMAGE_EXTS = ("", ".jpg", ".jpeg", ".png", ".gif", ".tif", ".tiff")
MAX_ZIP_FILES = 50000
MAX_UNCOMPRESSED_BYTES = 4 * 1024 ** 3


def _local_name(element):
    tag = element.tag
    if not isinstance(tag, str):
        return ""
    return tag.split("}")[-1]


def _render(element):
    parts = []
    if element.text:
        parts.append(element.text)
    for child in element:
        if not isinstance(child.tag, str):
            continue
        inner = _render(child)
        tag = _local_name(child)
        if tag == "sup":
            parts.append(f"$^{{{inner}}}$")
        elif tag == "sub":
            parts.append(f"$_{{{inner}}}$")
        else:
            parts.append(inner)
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


def _normalize(text):
    return " ".join((text or "").split())


def _first_text(element):
    return _normalize(_render(element)) if element is not None else ""


def _attr(element, name):
    return element.get(name) or element.get("{http://www.w3.org/1999/xlink}" + name) or ""


def _image_size(path):
    try:
        with Image.open(path) as image:
            return int(image.width), int(image.height)
    except Exception:
        return 0, 0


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


def _find_nxml_files(root_dir):
    results = []
    for current_root, _, files in os.walk(root_dir):
        for name in files:
            if name.lower().endswith(".nxml"):
                path = os.path.join(current_root, name)
                relative = os.path.relpath(path, root_dir).replace("\\", "/")
                results.append((relative, path))
    results.sort(key=lambda item: item[0])
    return results


def _resolve_image(href, paper_dir):
    href = str(href or "").strip().lstrip("/")
    if not href:
        return "", ""
    extension = os.path.splitext(href)[1].lower()
    candidates = [href] if extension else [href + ext for ext in IMAGE_EXTS]
    for candidate in candidates:
        path = os.path.normpath(os.path.join(paper_dir, candidate))
        if os.path.isfile(path):
            return path, os.path.basename(path)
    return "", os.path.basename(href)


def _graphic_ref(image_path, zip_root):
    if not image_path:
        return ""
    try:
        relative = os.path.relpath(os.path.abspath(image_path), os.path.abspath(zip_root))
        if not relative.startswith(".."):
            return relative.replace("\\", "/")
    except Exception:
        pass
    return image_path.replace("\\", "/")


def _collect_paragraphs(root):
    bodies = root.xpath("//*[local-name()='body']")
    if bodies:
        return bodies[0].xpath(".//*[local-name()='p']")
    return root.xpath("//*[local-name()='p']")


def _paragraph_rids(paragraph):
    rids = set()
    for xref in paragraph.xpath(".//*[local-name()='xref']"):
        rid = xref.get("rid") or ""
        rids.update(rid.split())
    return rids


def _parse_nxml(nxml_path, zip_root, paper_id, subject=""):
    tree = etree.parse(nxml_path, parser=etree.XMLParser(recover=True, huge_tree=True))
    root = tree.getroot()

    ids = {}
    for node in root.xpath("//*[local-name()='article-id']"):
        ids[(node.get("pub-id-type") or "").strip()] = (node.text or "").strip()

    pmid = ids.get("pmid", "")
    pmc = ids.get("pmc", "")
    if pmc and pmc.isdigit():
        pmc = f"PMC{pmc}"

    paragraphs = _collect_paragraphs(root)
    figures = []
    records = []
    for fig in root.xpath("//*[local-name()='fig']"):
        fig_id = (fig.get("id") or "").strip()
        labels = fig.xpath("./*[local-name()='label']")
        captions = fig.xpath("./*[local-name()='caption']")
        graphics = fig.xpath(".//*[local-name()='graphic']")
        label = _first_text(labels[0]) if labels else ""
        caption = _first_text(captions[0]) if captions else ""
        href = _attr(graphics[0], "href") if graphics else ""
        image_path, image_filename = _resolve_image(href, os.path.dirname(nxml_path))
        if not fig_id:
            fig_id = os.path.splitext(image_filename)[0] or f"fig{len(figures) + 1}"
        width, height = _image_size(image_path)

        reference_items = []
        seen_text = set()
        if fig_id:
            for paragraph in paragraphs:
                if fig_id not in _paragraph_rids(paragraph):
                    continue
                text = _normalize(_render(paragraph))
                if not text or text in seen_text:
                    continue
                seen_text.add(text)
                reference_items.append(
                    {"text": text, "reference_id": f"{fig_id}_{len(reference_items) + 1}"}
                )

        pair_id = f"{pmid or paper_id}_{fig_id}"
        graphic_ref = _graphic_ref(image_path, zip_root)
        figures.append(
            {
                "fig_caption": caption,
                "fig_id": fig_id,
                "fig_label": label,
                "graphic_ref": graphic_ref,
                "pair_id": pair_id,
                "inline_references": reference_items,
                "image_width": width,
                "image_height": height,
                "image_filename": image_filename,
            }
        )
        records.append(
            {
                "paper_id": paper_id,
                "pair_id": pair_id,
                "graphic_ref": graphic_ref,
                "fig_caption": caption,
                "img_width": width,
                "img_height": height,
                "caption_tokens": len(caption.split()),
                "inline_reference_num": len(reference_items),
                "inline_references": json.dumps(
                    [item["text"] for item in reference_items], ensure_ascii=False
                ),
                "subject": subject,
                "batch_id": "",
            }
        )
    return pmid, pmc, figures, records


def run(input_zip, output_jsonl):
    summary = {
        "status": "failed",
        "input_zip": input_zip,
        "output_jsonl": output_jsonl,
        "paper_count": 0,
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

    with tempfile.TemporaryDirectory(prefix="pmc_nxml_extract_") as work_dir:
        try:
            _safe_extract(input_zip, work_dir)
        except Exception as exc:
            summary["errors"].append(f"解压失败: {exc}")
            return summary, 1

        nxml_files = _find_nxml_files(work_dir)
        if not nxml_files:
            summary["errors"].append("压缩包内未找到 .nxml 文件")
            return summary, 1

        used_paper_ids = set()
        output_rows = []
        for relative_path, nxml_path in nxml_files:
            paper_dir = os.path.dirname(os.path.abspath(nxml_path))
            zip_root = os.path.abspath(work_dir)
            if os.path.abspath(paper_dir) == zip_root:
                base_id = os.path.splitext(os.path.basename(nxml_path))[0]
            else:
                base_id = os.path.basename(paper_dir)
            paper_id = base_id
            suffix = 2
            while paper_id in used_paper_ids:
                paper_id = f"{base_id}_{suffix}"
                suffix += 1
            used_paper_ids.add(paper_id)

            summary["paper_count"] += 1
            figures = []
            records = []
            success = True
            error = ""
            pmid = ""
            pmc = ""
            try:
                pmid, pmc, figures, records = _parse_nxml(
                    nxml_path, work_dir, paper_id, subject=""
                )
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
                if len(summary["errors"]) < 20:
                    summary["errors"].append(f"{paper_id}: {error}")

            output_rows.append(
                {
                    "paper_id": paper_id,
                    "paper_info": json.dumps(
                        {"source_nxml": relative_path, "pmid": pmid, "pmc": pmc},
                        ensure_ascii=False,
                    ),
                    "location": relative_path,
                    "figures": json.dumps(figures, ensure_ascii=False),
                    "parquet_records": json.dumps(records, ensure_ascii=False),
                    "processing_success": success,
                    "processing_error": error,
                }
            )

        with open(output_jsonl, "w", encoding="utf-8") as handle:
            for output_row in output_rows:
                handle.write(json.dumps(output_row, ensure_ascii=False) + "\n")

    if summary["success_count"] <= 0:
        summary["status"] = "failed"
        return summary, 1
    summary["status"] = "partial" if summary["failed_count"] else "success"
    return summary, 0


def main():
    parser = argparse.ArgumentParser(description="NXML图文对提取：解压 ZIP 并输出 JSONL。")
    parser.add_argument("--input_zip", required=True, help="输入 ZIP（包含 NXML 与图片）")
    parser.add_argument("--output_jsonl", required=True, help="输出 JSONL 路径")
    args = parser.parse_args()

    summary, code = run(input_zip=args.input_zip, output_jsonl=args.output_jsonl)
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    sys.exit(code)


if __name__ == "__main__":
    main()
