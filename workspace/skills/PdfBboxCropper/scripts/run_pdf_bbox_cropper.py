#!/usr/bin/env python3
"""按截图参数列表从指定 PDF 原页裁切图像并打包为 ZIP。"""

import argparse
import json
import os
import sys
import zipfile
from io import BytesIO

try:
    import pymupdf
except ImportError:  # 兼容旧版安装
    import fitz as pymupdf

from PIL import Image


def _as_int(value, default=0):
    try:
        if value is None or str(value).strip() == "":
            return default
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _entry_name(graphic_ref, used_names):
    raw = str(graphic_ref or "").strip()
    if not raw:
        return None
    if "://" in raw:
        raw = raw.split("://", 1)[1]
    raw = raw.split("?", 1)[0].split("#", 1)[0].replace("\\", "/").rstrip("/")
    name = raw.split("/")[-1]
    if not name:
        return None
    base, ext = os.path.splitext(name)
    if not ext:
        ext = ".jpg"
    candidate = base + ext
    index = 2
    while candidate in used_names:
        candidate = f"{base}_{index}{ext}"
        index += 1
    used_names.add(candidate)
    return candidate


def _crop_and_encode(page, ocr_width, ocr_height, bbox, padding):
    page_rect = page.rect
    scale_x = float(ocr_width) / page_rect.width if ocr_width and page_rect.width else 1.0
    scale_y = float(ocr_height) / page_rect.height if ocr_height and page_rect.height else 1.0
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale_x, scale_y), alpha=False)
    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    left, top, right, bottom = (float(v) for v in bbox)
    if left >= right or top >= bottom:
        raise ValueError(f"非法 bbox: {bbox}")

    x0 = max(0, min(image.width, int(left // 1) - padding))
    y0 = max(0, min(image.height, int(top // 1) - padding))
    x1 = max(0, min(image.width, -int(-right // 1) + padding))
    y1 = max(0, min(image.height, -int(-bottom // 1) + padding))
    if x1 <= x0 or y1 <= y0:
        raise ValueError(f"bbox 裁剪后为空: {bbox}")

    cropped = image.crop((x0, y0, x1, y1))
    buffer = BytesIO()
    cropped.save(buffer, format="JPEG", quality=100)
    return buffer.getvalue(), (cropped.width, cropped.height)


def run(pdf_path, input_jsonl, output_zip, padding=0):
    summary = {
        "status": "failed",
        "pdf_path": pdf_path,
        "input_jsonl": input_jsonl,
        "output_zip": output_zip,
        "row_count": 0,
        "image_count": 0,
        "errors": [],
        "skipped": [],
    }

    if not pdf_path:
        summary["errors"].append("PDF 文件路径为空")
        return summary, 1
    if not os.path.exists(pdf_path):
        summary["errors"].append(f"PDF 文件不存在: {pdf_path}")
        return summary, 1
    if not str(pdf_path).lower().endswith(".pdf"):
        summary["errors"].append(f"输入文件不是 PDF: {pdf_path}")
        return summary, 1
    if not input_jsonl or not os.path.exists(input_jsonl):
        summary["errors"].append(f"输入 JSONL 不存在: {input_jsonl}")
        return summary, 1

    padding = max(0, _as_int(padding, 0))
    output_dir = os.path.dirname(os.path.abspath(output_zip))
    os.makedirs(output_dir, exist_ok=True)

    try:
        document = pymupdf.open(pdf_path)
    except Exception as exc:
        summary["errors"].append(f"PDF 打开失败: {exc}")
        return summary, 1

    used_names = set()
    entries = []

    try:
        with open(input_jsonl, "r", encoding="utf-8-sig") as handle:
            for line_no, line in enumerate(handle, 1):
                line = line.strip()
                if not line:
                    continue
                summary["row_count"] += 1
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    summary["errors"].append(f"第 {line_no} 行 JSON 解析失败: {exc}")
                    continue

                pages = record.get("pages") or []
                if record.get("figures"):
                    try:
                        figures = record["figures"]
                        if isinstance(figures, str):
                            figures = json.loads(figures)
                        pages = figures.get("pages") or pages
                    except Exception as exc:
                        summary["errors"].append(
                            f"第 {line_no} 行 figures 解析失败: {exc}"
                        )
                        continue
                if not pages:
                    summary["skipped"].append(f"第 {line_no} 行 pages 为空")
                    continue

                for page_item in pages:
                    page_index = _as_int(page_item.get("page_index"), -1)
                    if page_index < 0 or page_index >= document.page_count:
                        summary["errors"].append(
                            f"第 {line_no} 行 page_index 越界: {page_index}"
                        )
                        continue
                    page = document[page_index]
                    ocr_width = _as_int(page_item.get("width"), 0)
                    ocr_height = _as_int(page_item.get("height"), 0)
                    for image_item in page_item.get("images") or []:
                        graphic_ref = image_item.get("graphic_ref")
                        bbox = image_item.get("bbox")
                        name = _entry_name(graphic_ref, used_names)
                        if not name:
                            summary["skipped"].append(
                                f"第 {line_no} 行 graphic_ref 为空，跳过"
                            )
                            continue
                        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                            summary["errors"].append(
                                f"第 {line_no} 行 bbox 非法: {bbox}"
                            )
                            continue
                        try:
                            data, size = _crop_and_encode(
                                page, ocr_width, ocr_height, bbox, padding
                            )
                        except Exception as exc:
                            summary["errors"].append(
                                f"第 {line_no} 行 page {page_index} 裁剪失败: {exc}"
                            )
                            continue
                        entries.append((name, data))
                        summary["image_count"] += 1
                        summary.setdefault("images", []).append(
                            {"name": name, "page_index": page_index, "size": size}
                        )
    finally:
        document.close()

    if summary["image_count"] <= 0:
        return summary, 1

    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr(name, data)

    summary["status"] = "partial" if summary["errors"] else "success"
    return summary, 0


def main():
    parser = argparse.ArgumentParser(description="按截图参数列表从指定 PDF 原页裁切图像并打包为 ZIP。")
    parser.add_argument("--pdf_path", required=True, help="输入 PDF 文件路径")
    parser.add_argument("--input_jsonl", required=True, help="截图参数列表 JSONL 路径")
    parser.add_argument("--output_zip", required=True, help="输出 ZIP 压缩包路径")
    parser.add_argument("--padding", default="0", help="裁切框向外扩展的像素数")
    args = parser.parse_args()

    summary, code = run(
        pdf_path=args.pdf_path,
        input_jsonl=args.input_jsonl,
        output_zip=args.output_zip,
        padding=args.padding,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    sys.exit(code)


if __name__ == "__main__":
    main()
