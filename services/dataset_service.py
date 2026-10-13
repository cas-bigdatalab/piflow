"""数据集服务层：列表/详情查询与实体文件预览（tar / xlsx）。"""

from __future__ import annotations

import json
import logging
import tarfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

from openpyxl import load_workbook

from runtime.dataset_manager import (
    DATASET_FILE_REL_DIR,
    PROJECT_ROOT,
    get_dataset_by_cstr,
    list_datasets_by_condition,
)

log = logging.getLogger("flow.dataset_service")


def list_datasets(
    page: int = 1,
    page_size: int = 20,
    title: str = "",
    publisher: str = "",
    source: str = "",
    dataset_type: str = "",
) -> dict:
    """分页查询数据集列表，download_path 非空的优先排前。"""
    return list_datasets_by_condition(
        page=page,
        page_size=page_size,
        title=title or None,
        publisher=publisher or None,
        source=source or None,
        dataset_type=dataset_type or None,
    )


def get_dataset_detail(cstr: str) -> dict:
    """按 cstr 查询数据集详情，未找到时抛 ValueError。"""
    dataset = get_dataset_by_cstr(cstr)
    if not dataset:
        raise ValueError(f"dataset not found or deleted: cstr={cstr}")
    return dataset


def preview_dataset_file(cstr: str) -> dict:
    """预览数据集实体文件内容，返回 {"mode": "preview", "data": ...}。

    - tar 包：解析 tar 包，返回其中一个 json 文件的解析内容
    - xlsx：解析表格，返回结构化内容
    其余类型暂不支持。
    """
    dataset = get_dataset_by_cstr(cstr)
    if not dataset:
        raise ValueError(f"dataset not found or deleted: cstr={cstr}")

    download_path = str(dataset.get("download_path") or "").strip()
    if not download_path:
        raise ValueError(f"dataset file not found for cstr={cstr}")

    file_path = _resolve_dataset_file_path(download_path)
    if not file_path.is_file():
        raise ValueError(f"dataset file not found on disk: {download_path}")

    suffix = file_path.suffix.lower()
    if suffix == ".tar":
        data = _parse_tar_preview(file_path)
    elif suffix == ".xlsx":
        data = _parse_xlsx_preview(file_path)
    else:
        raise ValueError(f"preview only supports tar and xlsx files, got: {suffix or 'unknown'}")

    return {"mode": "preview", "data": data}


def _resolve_dataset_file_path(download_path: str) -> Path:
    """把入库的相对路径解析为真实文件路径。

    download_path 中的文件名大小写可能与磁盘实际不一致（CSV 中 cstr 为大写、
    磁盘文件可能为小写），先按原路径找，找不到再按主名不区分大小写兜底匹配。
    """
    path = Path(PROJECT_ROOT) / download_path
    if path.is_file():
        return path

    dataset_dir = Path(PROJECT_ROOT) / DATASET_FILE_REL_DIR
    stem = path.stem.lower()
    if dataset_dir.is_dir():
        for candidate in dataset_dir.iterdir():
            if candidate.is_file() and candidate.stem.lower() == stem:
                return candidate
    return path


def _parse_tar_preview(file_path: Path) -> Any:
    """解析 tar 包，返回其中一个 json 文件的解析内容（按成员名排序取第一个）。"""
    with tarfile.open(file_path, mode="r:*") as archive:
        json_members = sorted(
            (m for m in archive.getmembers() if m.isfile() and m.name.lower().endswith(".json")),
            key=lambda m: m.name,
        )
        if not json_members:
            raise ValueError(f"no json file found inside tar: {file_path.name}")

        extracted = archive.extractfile(json_members[0])
        if extracted is None:
            raise ValueError(f"failed to read json member from tar: {json_members[0].name}")
        payload = extracted.read()

    parsed = _try_parse_json_or_jsonl(payload)
    if parsed is None:
        raise ValueError(f"invalid json content in tar member: {json_members[0].name}")
    return parsed


def _try_parse_json_or_jsonl(payload: bytes) -> Any:
    """解析 json 内容；整体解析失败时退化为逐行 jsonl 解析。"""
    try:
        text = payload.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    if not text:
        return None

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        lines: list[Any] = []
        try:
            for line in text.splitlines():
                stripped = line.strip()
                if stripped:
                    lines.append(json.loads(stripped))
        except json.JSONDecodeError:
            return None
        return lines or None


def _parse_xlsx_preview(file_path: Path) -> dict:
    """解析 xlsx，返回结构化内容（每个 sheet 的表头 + 数据行）。"""
    workbook = load_workbook(file_path, read_only=True, data_only=True)
    try:
        sheets = []
        for worksheet in workbook.worksheets:
            headers: list = []
            rows: list[list] = []
            for index, row in enumerate(worksheet.iter_rows(values_only=True)):
                cells = [_normalize_cell_value(cell) for cell in row]
                if index == 0:
                    headers = cells
                else:
                    rows.append(cells)
            sheets.append(
                {
                    "sheet_name": worksheet.title,
                    "headers": headers,
                    "rows": rows,
                }
            )
    finally:
        workbook.close()

    return {
        "file_type": "xlsx",
        "file_name": file_path.name,
        "sheets": sheets,
    }


def _normalize_cell_value(value: Any) -> Any:
    """把 openpyxl 单元格值转换为 JSON 可序列化的值。"""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value
