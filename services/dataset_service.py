"""数据集服务层：列表/详情查询与实体文件预览（tar / xlsx）。"""

from __future__ import annotations

import json
import hashlib
import logging
import tarfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from minio import Minio
from openpyxl import load_workbook

from infra.config_loader import get_settings
from runtime.dataset_manager import (
    DATASET_FILE_ABS_DIR,
    DATASET_FILE_REL_DIR,
    PROJECT_ROOT,
    get_dataset_by_cstr,
    list_datasets_by_condition,
)

log = logging.getLogger("flow.dataset_service")


def list_dataset_files_by_cstr(cstr: str) -> list[dict[str, Any]]:
    """List RustFS files for a dataset using only its CSTR identifier."""
    normalized_cstr = (cstr or "").strip()
    if not normalized_cstr:
        raise ValueError("cstr is required")

    dataset = get_dataset_by_cstr(normalized_cstr) or {}
    storage = _RustFsDatasetStorage()
    # RustFS object keys are case-sensitive; uploaded dataset prefixes use
    # lowercase while the public cstr may be uppercase.
    objects = storage.list_dataset_objects(normalized_cstr.lower())
    if not objects:
        raise ValueError(f"dataset file not found for cstr={normalized_cstr}")

    files = []
    for object_name, object_info in objects:
        if object_name.endswith(".sha512"):
            continue
        file_name = Path(object_name).name
        hash_key = f"{object_name}.sha512"
        hash_exists = storage.object_exists(hash_key)
        download_url = storage.object_url(object_name)
        hash_url = storage.object_url(hash_key) if hash_exists else None
        files.append({
            "algorithm": "SHA512",
            "cstr": normalized_cstr,
            "datasetId": None,
            "downloadHashUrl": None,
            "downloadUrl": None,
            "fileName": file_name,
            "from": None,
            "hash": hash_url,
            "id": dataset.get("_id"),
            "path": normalized_cstr,
            "requestTime": None,
            "s3Path": object_name,
            "size": str(getattr(object_info, "size", 0)),
            "status": str(dataset.get("status")) if dataset.get("status") is not None else None,
            "title": dataset.get("title"),
            "type": dataset.get("type"),
            "updateTime": _format_dataset_datetime(dataset.get("update_at")),
            "url": download_url,
        })
    return files


class _RustFsDatasetStorage:
    bucket = "dataset-files"

    def __init__(self):
        config = get_settings().rustfs_admin
        parsed = urlparse(str(config.base_url or "").strip())
        if not parsed.hostname:
            raise ValueError("rustfs_admin.base_url is required")
        self.endpoint = parsed.netloc
        self.scheme = parsed.scheme or "http"
        self.client = Minio(
            self.endpoint,
            access_key=config.access_key,
            secret_key=config.secret_key,
            secure=self.scheme == "https",
        )

    def list_dataset_objects(self, cstr: str):
        prefixes = [f"datasets/{cstr}/", f"{cstr}/"]
        result = []
        seen = set()
        for prefix in prefixes:
            for item in self.client.list_objects(self.bucket, prefix=prefix, recursive=True):
                name = str(getattr(item, "object_name", "") or "")
                if not name or name in seen or getattr(item, "is_dir", False):
                    continue
                seen.add(name)
                result.append((name, item))
        return sorted(result, key=lambda entry: entry[0])

    def object_exists(self, object_name: str) -> bool:
        try:
            self.client.stat_object(self.bucket, object_name)
            return True
        except Exception:
            return False

    def object_url(self, object_name: str) -> str:
        return f"{self.scheme}://{self.endpoint}/{self.bucket}/{object_name}"


def list_dataset_files(dir_path: str = "") -> dict:
    """列出 workspace/dataset 目录下的文件和子目录（顶层，不递归）。

    Args:
        dir_path: 子目录路径，如 "" 列顶层、"/outputs" 列 outputs 子目录。
                  前后斜杠会被规范化，路径穿越（..）会被拒绝。

    返回结构与 workspace_router 的列目录接口对齐：
        {"dir_path": "", "items": [{"name", "path", "type", "size", "last_modified"}, ...]}
    """
    dataset_dir = Path(PROJECT_ROOT) / DATASET_FILE_REL_DIR

    # 规范化 dir_path：去掉前后多余斜杠，禁止 .. 穿越
    normalized_dir_path = (dir_path or "").strip().replace("\\", "/").strip("/")
    # 安全检查：拼接后必须仍在 dataset_dir 之内
    target_dir = (dataset_dir / normalized_dir_path).resolve() if normalized_dir_path else dataset_dir.resolve()
    try:
        target_dir.relative_to(dataset_dir.resolve())
    except ValueError:
        raise ValueError(f"dir_path is outside dataset directory: {dir_path}")

    if not target_dir.is_dir():
        return {"dir_path": f"/{normalized_dir_path}" if normalized_dir_path else "", "items": []}

    items: list[dict] = []
    prefix = f"/{normalized_dir_path}" if normalized_dir_path else ""

    for entry in sorted(target_dir.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
        stat = entry.stat()
        last_modified = datetime.fromtimestamp(stat.st_mtime).isoformat()
        if entry.is_dir():
            items.append(
                {
                    "name": entry.name,
                    "path": f"{prefix}/{entry.name}",
                    "type": "directory",
                    "size": None,
                    "last_modified": last_modified,
                }
            )
        else:
            items.append(
                {
                    "name": entry.name,
                    "path": f"{prefix}/{entry.name}",
                    "type": "file",
                    "size": stat.st_size,
                    "last_modified": last_modified,
                }
            )

    return {"dir_path": prefix, "items": items}


def list_datasets(
    page: int = 1,
    page_size: int = 20,
    keyword: str = "",
    field: str = "",
    corpus_type: str = "",
    title: str = "",
    publisher: str = "",
    source: str = "",
    dataset_type: str = "",
) -> dict:
    """分页查询数据集列表，download_path 非空的优先排前。"""
    result = list_datasets_by_condition(
        page=page,
        page_size=page_size,
        keyword=keyword or None,
        field=field or None,
        corpus_type=corpus_type or None,
        title=title or None,
        publisher=publisher or None,
        source=source or None,
        dataset_type=dataset_type or None,
    )
    result["data"] = [serialize_dataset(row) for row in result["data"]]
    return result


def get_dataset_detail(cstr: str) -> dict:
    """按 cstr 查询数据集详情，未找到时抛 ValueError。"""
    dataset = get_dataset_by_cstr(cstr)
    if not dataset:
        raise ValueError(f"dataset not found or deleted: cstr={cstr}")
    return serialize_dataset(dataset)


def serialize_dataset(row: dict[str, Any]) -> dict[str, Any]:
    """Convert an internal dataset row to the public dataset contract.

    The database schema intentionally remains unchanged. Fields not currently
    persisted by the local dataset source are exposed as ``None`` so list and
    detail responses have the same shape as the upstream dataset object.
    ``size`` is stored and exposed in KB for this API contract.
    """
    return {
        "author": row.get("author"),
        "connectorId": row.get("connector_id"),
        "copyRight": row.get("copy_right"),
        "corpusType": row.get("corpus_type"),
        "cover": row.get("cover"),
        "cstr": row.get("cstr"),
        "dataSetId": row.get("data_set_id"),
        "description": row.get("description"),
        "descriptionEn": row.get("description_en"),
        "doi": row.get("doi"),
        "downloads": row.get("downloads"),
        "field": row.get("field"),
        "fileNumber": row.get("file_number"),
        "from": row.get("from_id"),
        "fromList": row.get("from_list"),
        "fromName": row.get("from_name"),
        "fundingProject": row.get("funding_project"),
        "geographicCoverage": row.get("geographic_coverage"),
        "id": row.get("_id"),
        "keywords": row.get("keywords"),
        "keywordsEn": row.get("keywords_en"),
        "language": row.get("language"),
        "number": row.get("number"),
        "publishAt": _format_dataset_datetime(row.get("publish_at")),
        "publisher": row.get("publisher"),
        "pushAt": _format_dataset_datetime(row.get("push_at")),
        "rawFormat": row.get("raw_format"),
        "receiveAt": _format_dataset_datetime(row.get("receive_at")),
        "sharingMethods": row.get("sharing_methods"),
        "size": _format_size_kb(row.get("size")),
        "source": row.get("source"),
        "sources": row.get("sources"),
        "status": row.get("status"),
        "subject": row.get("subject"),
        "temporal": row.get("temporal"),
        "title": row.get("title"),
        "titleEn": row.get("title_en"),
        "trendingScore": row.get("trending_score"),
        "type": row.get("type"),
        "unit": "KB",
        "updateAt": _format_dataset_datetime(row.get("update_at")),
        "usage": row.get("usage"),
        "version": row.get("version"),
    }


def _format_dataset_datetime(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _format_size_kb(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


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
    """把入库的文件名解析为真实文件路径（默认位于 workspace/dataset 目录下）。

    download_path 中的文件名大小写可能与磁盘实际不一致（CSV 中 cstr 为大写、
    磁盘文件可能为小写），先按原路径找，找不到再按主名不区分大小写兜底匹配。
    """
    dataset_dir = Path(DATASET_FILE_ABS_DIR)
    path = dataset_dir / download_path
    if path.is_file():
        return path

    stem = Path(download_path).stem.lower()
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
