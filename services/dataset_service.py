"""数据集服务层：列表/详情查询与实体文件预览（tar / xlsx / csv）。"""

from __future__ import annotations

import codecs
import csv
import hashlib
import io
import json
import logging
import re
import tarfile
import uuid
import zipfile
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from minio import Minio

from database.postgres import get_connection
from infra.config_loader import get_settings, resolve_workspace_root
from runtime.dataset_manager import (
    DATASET_FILE_ABS_DIR,
    DATASET_FILE_REL_DIR,
    PROJECT_ROOT,
    get_dataset_by_cstr,
    list_datasets_by_condition,
)

log = logging.getLogger("flow.dataset_service")
DATASET_SAMPLE_RETENTION_HOURS = 24
DATASET_PREVIEW_DEFAULT_LIMIT = 20
DATASET_PREVIEW_MAX_LIMIT = 100
DATASET_PREVIEW_MAX_BYTES = 5 * 1024 * 1024
DATASET_PREVIEW_MAX_XLSX_BYTES = 20 * 1024 * 1024
DATASET_PREVIEW_MAX_CSV_BYTES = 20 * 1024 * 1024
DATASET_PREVIEW_MAX_XLSX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
DATASET_PREVIEW_MAX_XLSX_RATIO = 100
DATASET_PREVIEW_MAX_SHEETS = 10
DATASET_PREVIEW_MAX_COLUMNS = 20
DATASET_PREVIEW_MAX_CELL_CHARS = 1000
DATASET_PREVIEW_MAX_RECORD_CHARS = 16 * 1024
DATASET_PREVIEW_MAX_RESPONSE_BYTES = 256 * 1024


class DatasetPreviewTooLargeError(ValueError):
    """Raised when preview limits are exceeded."""


class DatasetPreviewUnsupportedError(ValueError):
    """Raised when a file format cannot be previewed."""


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


def delete_dataset(cstr: str) -> dict[str, Any]:
    """按 cstr 删除 dataset 记录、本地实体文件与 RustFS 对象（测试清理用）。

    先提交数据库删除，再清理本地文件与 RustFS 对象：后两步失败只会留下
    无主文件/对象，不会出现记录仍可见但文件已丢失的状态。
    三者都不存在时抛 ``ValueError``。
    """
    normalized = (cstr or "").strip()
    if not normalized:
        raise ValueError("cstr is required")

    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT download_path FROM dataset WHERE cstr = %s",
                    (normalized,),
                )
                download_paths = [row[0] for row in cursor.fetchall() if row and row[0]]
                cursor.execute("DELETE FROM dataset WHERE cstr = %s", (normalized,))
                deleted_rows = cursor.rowcount

    dataset_dir = Path(DATASET_FILE_ABS_DIR).resolve()
    removed_files: list[str] = []
    for download_path in download_paths:
        file_path = _resolve_dataset_file_path(str(download_path)).resolve()
        try:
            file_path.relative_to(dataset_dir)
        except ValueError:
            log.warning("skip dataset file outside dataset dir: %s", file_path)
            continue
        if file_path.is_file():
            file_path.unlink()
            removed_files.append(file_path.name)

    storage = _RustFsDatasetStorage()
    removed_objects: list[str] = []
    for object_name, _info in storage.list_dataset_objects(normalized.lower()):
        storage.client.remove_object(storage.bucket, object_name)
        removed_objects.append(object_name)

    if deleted_rows == 0 and not removed_files and not removed_objects:
        raise ValueError(f"dataset not found for cstr={normalized}")
    return {
        "cstr": normalized,
        "deletedRows": deleted_rows,
        "deletedFiles": removed_files,
        "deletedObjects": removed_objects,
    }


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
    ``size`` and ``unit`` are exposed from the persisted dataset values.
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
        "unit": row.get("unit") or "KB",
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


def preview_dataset_file(
    cstr: str,
    fileld: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    """Return a directory-style view of a local XLSX, CSV or TAR dataset file.

    ``fileld`` is deliberately kept with the public API's spelling. For an
    archive it is the virtual member path returned in a directory node.
    """
    if page < 1:
        raise ValueError("page must be positive")
    if page_size < 1:
        raise ValueError("page_size must be positive")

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
    if suffix in {".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst"}:
        nodes = _list_tar_nodes(file_path, cstr, fileld)
    elif suffix == ".xlsx":
        if fileld:
            raise ValueError("xlsx preview has no child directories")
        nodes = [_local_file_node(file_path, cstr)]
    elif suffix == ".csv":
        if fileld:
            raise ValueError("csv preview has no child directories")
        nodes = [_local_file_node(file_path, cstr)]
    else:
        raise ValueError(f"preview only supports tar, xlsx and csv files, got: {suffix or 'unknown'}")

    start = (page - 1) * page_size
    nodes = nodes[start:start + page_size]

    return {
        "mode": "directory",
        "code": 200,
        "message": "OK",
        "data": nodes,
        "timestamp": int(datetime.now().timestamp() * 1000),
    }


def preview_dataset_file_content(
    cstr: str,
    fileld: str,
    limit: int = DATASET_PREVIEW_DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Read a bounded content preview from a local XLSX, CSV or JSON/TAR member."""
    normalized_cstr = (cstr or "").strip()
    if not normalized_cstr:
        raise ValueError("cstr is required")
    if not fileld:
        raise ValueError("fileld is required")
    if limit < 1 or limit > DATASET_PREVIEW_MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {DATASET_PREVIEW_MAX_LIMIT}")

    dataset = get_dataset_by_cstr(normalized_cstr)
    if not dataset:
        raise FileNotFoundError(f"dataset not found or deleted: cstr={normalized_cstr}")
    download_path = str(dataset.get("download_path") or "").strip()
    if not download_path:
        raise FileNotFoundError(f"dataset file not found for cstr={normalized_cstr}")
    dataset_path = _resolve_dataset_file_path(download_path).resolve()
    if not dataset_path.is_file():
        raise FileNotFoundError(f"dataset file not found for cstr={normalized_cstr}")

    file_id = str(fileld).strip()
    if dataset_path.suffix.lower() in {".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst"}:
        member_name = _normalize_member_path(file_id)
        if not member_name:
            raise ValueError("fileld must identify a file inside the archive")
        with tarfile.open(dataset_path, mode="r:*") as archive:
            member = next((m for m in archive if _normalize_member_path(m.name) == member_name), None)
            if member is None or not member.isfile():
                raise FileNotFoundError("archive file not found")
            suffix = Path(member_name).suffix.lower()
            if suffix not in {".json", ".jsonl", ".ndjson"}:
                raise DatasetPreviewUnsupportedError("preview supports JSON and JSONL files only")
            if member.size > DATASET_PREVIEW_MAX_BYTES:
                raise DatasetPreviewTooLargeError("file exceeds the 5 MB preview limit")
            stream = archive.extractfile(member)
            if stream is None:
                raise FileNotFoundError("archive file could not be read")
            payload = _read_limited(stream, DATASET_PREVIEW_MAX_BYTES)
        return _json_file_preview(member_name, payload, suffix, limit)

    target_path = _resolve_standalone_preview_file(dataset_path, file_id)
    suffix = target_path.suffix.lower()
    if suffix == ".xlsx":
        return _xlsx_file_preview(target_path, limit)
    if suffix == ".csv":
        return _csv_file_preview(target_path, limit)
    if suffix in {".json", ".jsonl", ".ndjson"}:
        if target_path.stat().st_size > DATASET_PREVIEW_MAX_BYTES:
            raise DatasetPreviewTooLargeError("file exceeds the 5 MB preview limit")
        with target_path.open("rb") as stream:
            payload = _read_limited(stream, DATASET_PREVIEW_MAX_BYTES)
        return _json_file_preview(target_path.name, payload, suffix, limit)
    raise DatasetPreviewUnsupportedError("preview supports XLSX, JSON, and JSONL files only")


def preview_dataset_records(cstr: str, limit: int = DATASET_PREVIEW_DEFAULT_LIMIT) -> dict[str, Any]:
    """Select a supported dataset file and return a bounded JSON record sample."""
    normalized_cstr = (cstr or "").strip()
    if not normalized_cstr:
        raise ValueError("cstr is required")
    if limit < 1 or limit > DATASET_PREVIEW_MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {DATASET_PREVIEW_MAX_LIMIT}")

    dataset = get_dataset_by_cstr(normalized_cstr)
    if not dataset:
        raise FileNotFoundError(f"dataset not found or deleted: cstr={normalized_cstr}")
    download_path = str(dataset.get("download_path") or "").strip()
    if not download_path:
        raise FileNotFoundError(f"dataset file not found for cstr={normalized_cstr}")
    dataset_path = _resolve_dataset_file_path(download_path).resolve()
    if not dataset_path.is_file():
        raise FileNotFoundError(f"dataset file not found for cstr={normalized_cstr}")

    if dataset_path.suffix.lower() in {".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst"}:
        member_name = None
        with tarfile.open(dataset_path, mode="r:*") as archive:
            for member in archive:
                if not member.isfile():
                    continue
                suffix = Path(member.name).suffix.lower()
                if suffix in {".json", ".jsonl", ".ndjson"}:
                    member_name = _normalize_member_path(member.name)
                    break
        if not member_name:
            raise DatasetPreviewUnsupportedError("dataset archive contains no JSON or JSONL file")
        preview = preview_dataset_file_content(normalized_cstr, member_name, limit=limit)
    else:
        preview = preview_dataset_file_content(normalized_cstr, str(dataset_path), limit=limit)

    records, has_more_from_file, clipped_from_file = _preview_to_records(preview, limit)
    bounded_records, response_truncated = _bound_preview_records(records)
    record_truncated = bool(
        clipped_from_file
        or response_truncated
        or any(
            isinstance(record, dict) and "_previewError" in record
            for record in bounded_records
        )
    )
    has_more_records = bool(has_more_from_file or response_truncated)
    return {
        "cstr": normalized_cstr,
        "fileName": preview["fileName"],
        "format": preview["format"],
        "count": len(bounded_records),
        "records": bounded_records,
        # truncated 保留旧语义（任一为真），hasMoreRecords/recordTruncated 供前端区分
        "truncated": bool(has_more_records or record_truncated),
        "hasMoreRecords": has_more_records,
        "recordTruncated": record_truncated,
    }


def _preview_to_records(
    preview: dict[str, Any],
    limit: int,
) -> tuple[list[Any], bool, bool]:
    """把预览结果展开成记录列表，返回 ``(records, has_more, record_clipped)``。

    has_more 表示文件里还有未展示的记录；record_clipped 表示记录内容或列被裁剪。
    两者语义不同，前端展示时需要区分。
    """
    if preview["format"] in {"xlsx", "csv"}:
        records = []
        has_more = bool(preview.get("hasMoreRows"))
        for sheet in preview["data"].get("sheets", []):
            columns = [str(value) if value not in (None, "") else f"column_{index + 1}"
                       for index, value in enumerate(sheet.get("columns", []))]
            for row in sheet.get("rows", []):
                records.append({
                    columns[index] if index < len(columns) else f"column_{index + 1}": value
                    for index, value in enumerate(row)
                })
                if len(records) >= limit:
                    has_more = True
                    break
            if len(records) >= limit:
                break
        return records, has_more, bool(preview.get("recordClipped"))

    data = preview.get("data")
    if isinstance(data, list):
        records = data
        has_more = len(records) > limit or bool(preview.get("hasMoreRows"))
    elif isinstance(data, dict) and isinstance(data.get("record"), list):
        records = data["record"]
        has_more = len(records) > limit or bool(preview.get("hasMoreRows"))
    else:
        records = [data]
        has_more = bool(preview.get("hasMoreRows"))
    return records[:limit], has_more, bool(preview.get("recordClipped"))


def _bound_preview_records(records: list[Any]) -> tuple[list[Any], bool]:
    bounded = []
    used_bytes = 2
    truncated = False
    for record in records:
        serialized = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        record_bytes = len(serialized.encode("utf-8"))
        if record_bytes > DATASET_PREVIEW_MAX_RECORD_CHARS:
            record = {"_previewError": "record exceeds the 16 KB preview limit"}
            serialized = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            record_bytes = len(serialized.encode("utf-8"))
        separator_bytes = 1 if bounded else 0
        if used_bytes + separator_bytes + record_bytes > DATASET_PREVIEW_MAX_RESPONSE_BYTES:
            truncated = True
            break
        bounded.append(record)
        used_bytes += separator_bytes + record_bytes
    if len(bounded) < len(records):
        truncated = True
    return bounded, truncated


def _resolve_standalone_preview_file(dataset_path: Path, file_id: str) -> Path:
    supplied = Path(file_id)
    candidate = supplied.resolve() if supplied.is_absolute() else (dataset_path.parent / supplied).resolve()
    if candidate != dataset_path:
        raise ValueError("fileld does not belong to this dataset")
    return dataset_path


def _read_limited(stream, limit: int) -> bytes:
    payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise DatasetPreviewTooLargeError(f"file exceeds the {limit // (1024 * 1024)} MB preview limit")
    return payload


def _json_file_preview(file_name: str, payload: bytes, suffix: str, limit: int) -> dict[str, Any]:
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("JSON preview requires UTF-8 content") from exc

    if suffix in {".jsonl", ".ndjson"}:
        records = []
        has_more = False
        record_clipped = False
        for line_number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            if len(records) >= limit:
                has_more = True
                break
            if len(line) > DATASET_PREVIEW_MAX_RECORD_CHARS:
                records.append({"_previewError": f"line {line_number} exceeds the record size limit"})
                record_clipped = True
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSONL at line {line_number}") from exc
        return {
            "mode": "file", "format": "jsonl", "fileName": file_name,
            "truncated": has_more or record_clipped,
            "hasMoreRows": has_more, "recordClipped": record_clipped,
            "data": records,
        }

    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON content at line {exc.lineno}, column {exc.colno}") from exc
    truncated = False
    if isinstance(document, list):
        truncated = len(document) > limit
        document = document[:limit]
    elif isinstance(document, dict) and isinstance(document.get("record"), list):
        records = document["record"]
        truncated = len(records) > limit
        document = dict(document)
        document["record"] = records[:limit]
    if len(json.dumps(document, ensure_ascii=False)) > DATASET_PREVIEW_MAX_RECORD_CHARS * limit:
        raise DatasetPreviewTooLargeError("JSON preview result exceeds the response size limit")
    return {
        "mode": "file", "format": "json", "fileName": file_name,
        "truncated": truncated,
        "hasMoreRows": truncated, "recordClipped": False,
        "data": document,
    }


def _xlsx_file_preview(file_path: Path, limit: int) -> dict[str, Any]:
    if file_path.stat().st_size > DATASET_PREVIEW_MAX_XLSX_BYTES:
        raise DatasetPreviewTooLargeError("XLSX exceeds the 20 MB preview limit")
    try:
        with zipfile.ZipFile(file_path) as zipped:
            infos = zipped.infolist()
            total_size = sum(info.file_size for info in infos)
            compressed_size = max(sum(info.compress_size for info in infos), 1)
            if total_size > DATASET_PREVIEW_MAX_XLSX_UNCOMPRESSED_BYTES:
                raise DatasetPreviewTooLargeError("XLSX expands beyond the 100 MB preview limit")
            if total_size / compressed_size > DATASET_PREVIEW_MAX_XLSX_RATIO:
                raise DatasetPreviewTooLargeError("XLSX compression ratio exceeds the preview limit")
    except zipfile.BadZipFile as exc:
        raise ValueError("invalid XLSX file") from exc

    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise DatasetPreviewUnsupportedError("XLSX preview requires openpyxl") from exc
    workbook = load_workbook(file_path, read_only=True, data_only=True)
    sheets = []
    has_more_rows = False
    record_clipped = False
    try:
        if len(workbook.worksheets) > DATASET_PREVIEW_MAX_SHEETS:
            raise DatasetPreviewTooLargeError("XLSX contains more than 10 worksheets")
        for sheet in workbook.worksheets:
            iterator = sheet.iter_rows(values_only=True)
            first_row = next(iterator, ())
            header_cells = list(first_row)[:DATASET_PREVIEW_MAX_COLUMNS]
            columns = []
            for value in header_cells:
                cell, clipped = _preview_cell(value)
                columns.append(cell)
                record_clipped = record_clipped or clipped
            if len(first_row) > DATASET_PREVIEW_MAX_COLUMNS:
                record_clipped = True
            rows = []
            for row in iterator:
                if len(rows) >= limit:
                    has_more_rows = True
                    break
                cells = []
                for value in list(row)[:DATASET_PREVIEW_MAX_COLUMNS]:
                    cell, clipped = _preview_cell(value)
                    cells.append(cell)
                    record_clipped = record_clipped or clipped
                if len(row) > DATASET_PREVIEW_MAX_COLUMNS:
                    record_clipped = True
                rows.append(cells)
            sheets.append({"name": sheet.title, "columns": columns, "rows": rows})
    finally:
        workbook.close()
    return {
        "mode": "file", "format": "xlsx", "fileName": file_path.name,
        "truncated": has_more_rows or record_clipped,
        "hasMoreRows": has_more_rows, "recordClipped": record_clipped,
        "data": {"sheets": sheets},
    }


def _detect_csv_preview_encoding(file_path: Path) -> str:
    with file_path.open("rb") as stream:
        sample = stream.read(64 * 1024)
    for encoding in ("utf-8-sig", "gb18030"):
        decoder = codecs.getincrementaldecoder(encoding)()
        try:
            decoder.decode(sample, final=False)
        except UnicodeDecodeError:
            continue
        return encoding
    raise DatasetPreviewUnsupportedError("CSV preview requires UTF-8 or GB18030 content")


def _preview_row(row: list[str]) -> tuple[list[Any], bool]:
    cells = []
    clipped = False
    for value in row[:DATASET_PREVIEW_MAX_COLUMNS]:
        cell, cell_clipped = _preview_cell(value)
        cells.append(cell)
        clipped = clipped or cell_clipped
    if len(row) > DATASET_PREVIEW_MAX_COLUMNS:
        clipped = True
    return cells, clipped


def _csv_file_preview(file_path: Path, limit: int) -> dict[str, Any]:
    if file_path.stat().st_size > DATASET_PREVIEW_MAX_CSV_BYTES:
        raise DatasetPreviewTooLargeError("CSV exceeds the 20 MB preview limit")

    encoding = _detect_csv_preview_encoding(file_path)
    columns: list[Any] = []
    rows: list[list[Any]] = []
    has_more_rows = False
    record_clipped = False
    with file_path.open("r", encoding=encoding, newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header is None:
            raise ValueError("CSV file is empty")
        columns, clipped = _preview_row(header)
        record_clipped = clipped
        for row in reader:
            if not any(value.strip() for value in row):
                continue
            if len(rows) >= limit:
                has_more_rows = True
                break
            cells, clipped = _preview_row(row)
            rows.append(cells)
            record_clipped = record_clipped or clipped
    return {
        "mode": "file", "format": "csv", "fileName": file_path.name,
        "truncated": has_more_rows or record_clipped,
        "hasMoreRows": has_more_rows, "recordClipped": record_clipped,
        "data": {"sheets": [{"name": "data", "columns": columns, "rows": rows}]},
    }


def _preview_cell(value: Any) -> tuple[Any, bool]:
    if isinstance(value, str) and len(value) > DATASET_PREVIEW_MAX_CELL_CHARS:
        return value[:DATASET_PREVIEW_MAX_CELL_CHARS] + "...", True
    return value, False


def sample_dataset(cstr: str, count: int = 20) -> tuple[str, bytes]:
    """Sample a local dataset and return ``(tar_filename, tar_bytes)``.

    XLSX sheets retain their headers and first ``count`` data rows. TAR inputs
    are sampled by format: JSONL records are lines, while JSON archives use
    individual JSON members (or array entries when there is one JSON member).
    """
    normalized_cstr = (cstr or "").strip()
    if not normalized_cstr:
        raise ValueError("cstr is required")
    if count < 1:
        raise ValueError("count must be positive")

    dataset = get_dataset_by_cstr(normalized_cstr)
    if not dataset:
        raise ValueError(f"dataset not found or deleted: cstr={normalized_cstr}")
    download_path = str(dataset.get("download_path") or "").strip()
    if not download_path:
        raise ValueError(f"dataset file not found for cstr={normalized_cstr}")
    file_path = _resolve_dataset_file_path(download_path)
    if not file_path.is_file():
        raise ValueError(f"dataset file not found on disk: {download_path}")

    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as result_tar:
        suffix = file_path.suffix.lower()
        if suffix == ".xlsx":
            sampled = _sample_xlsx(file_path, count)
            _add_bytes_to_tar(result_tar, file_path.name, sampled)
        elif suffix == ".csv":
            _add_bytes_to_tar(result_tar, file_path.name, _sample_csv(file_path, count))
        elif suffix in {".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst"}:
            _sample_tar_members(file_path, result_tar, count)
        else:
            raise ValueError(f"sampling only supports tar, xlsx and csv files, got: {suffix or 'unknown'}")

    output.seek(0)
    return f"{file_path.stem}-sample-{count}.tar", output.getvalue()


def create_dataset_sample_download(
    cstr: str,
    count: int = 20,
    *,
    public_base_url: str,
) -> dict[str, Any]:
    """Create a temporary TAR artifact and return its public download URL."""
    public_base_url = str(public_base_url or "").strip().rstrip("/")
    parsed_url = urlparse(public_base_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ValueError("dataset_sample_download.public_base_url must be an absolute HTTP(S) URL")

    retention_hours = DATASET_SAMPLE_RETENTION_HOURS
    if retention_hours <= 0:
        raise ValueError("dataset_sample_download.retention_hours must be positive")

    _, payload = sample_dataset(cstr, count=count)
    sample_dir = Path(DATASET_FILE_ABS_DIR) / "temp"
    workspace_root = resolve_workspace_root().resolve()
    sample_dir_resolved = sample_dir.resolve()
    try:
        sample_dir_resolved.relative_to(workspace_root)
    except ValueError as exc:
        raise ValueError("dataset sample directory must be inside the configured workspace root") from exc

    sample_dir_resolved.mkdir(parents=True, exist_ok=True)
    _cleanup_expired_dataset_samples(sample_dir_resolved, retention_hours)

    cstr_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(cstr).strip()).strip(".-") or "dataset"
    artifact_name = f"dataset-sample-{cstr_slug}-{count}-{uuid.uuid4().hex}.tar"
    artifact_path = sample_dir_resolved / artifact_name
    artifact_path.write_bytes(payload)

    workspace_relative_path = artifact_path.relative_to(workspace_root).as_posix()
    download_path = f"{public_base_url}/api/piflow/v1/workspace/download/root?{urlencode({'path': workspace_relative_path})}"
    expires_at = datetime.fromtimestamp(
        artifact_path.stat().st_mtime + retention_hours * 3600,
        tz=timezone.utc,
    ).isoformat()
    return {
        "cstr": cstr,
        "fileName": artifact_name,
        "downloadUrl": download_path,
        "expiresAt": expires_at,
    }


def _cleanup_expired_dataset_samples(sample_dir: Path, retention_hours: int) -> None:
    cutoff = datetime.now().timestamp() - retention_hours * 3600
    for artifact_path in sample_dir.glob("dataset-sample-*.tar"):
        if artifact_path.is_symlink() or not artifact_path.is_file():
            continue
        try:
            if artifact_path.stat().st_mtime < cutoff:
                artifact_path.unlink()
        except FileNotFoundError:
            continue


def is_expired_dataset_sample(path: Path) -> bool:
    """Check the configured retention window for files in the sample directory."""
    expected_dir = (Path(DATASET_FILE_ABS_DIR) / "temp").resolve()
    try:
        resolved = path.resolve(strict=True)
        if resolved.parent != expected_dir or not resolved.name.startswith("dataset-sample-") or resolved.suffix != ".tar":
            return False
        return (
            datetime.now().timestamp() - resolved.stat().st_mtime
            > DATASET_SAMPLE_RETENTION_HOURS * 3600
        )
    except FileNotFoundError:
        return False


def _sample_csv(file_path: Path, count: int) -> bytes:
    encoding = _detect_csv_preview_encoding(file_path)
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    with file_path.open("r", encoding=encoding, newline="") as handle:
        for index, row in enumerate(csv.reader(handle)):
            if index > count:
                break
            writer.writerow(row)
    return output.getvalue().encode("utf-8")


def _sample_xlsx(file_path: Path, count: int) -> bytes:
    try:
        from openpyxl import load_workbook
        from openpyxl.workbook import Workbook
    except ImportError as exc:
        raise ValueError("XLSX sampling requires openpyxl") from exc

    workbook = load_workbook(file_path, read_only=True, data_only=False)
    sampled_workbook = Workbook()
    sampled_workbook.remove(sampled_workbook.active)
    try:
        for source_sheet in workbook.worksheets:
            target_sheet = sampled_workbook.create_sheet(source_sheet.title)
            for row_index, row in enumerate(source_sheet.iter_rows(values_only=True)):
                if row_index > count:
                    break
                target_sheet.append(list(row))
    finally:
        workbook.close()

    payload = io.BytesIO()
    sampled_workbook.save(payload)
    return payload.getvalue()


def _sample_tar_members(file_path: Path, result_tar: tarfile.TarFile, count: int) -> None:
    with tarfile.open(file_path, mode="r:*") as source_tar:
        members = [
            member for member in source_tar.getmembers()
            if member.isfile() and Path(member.name).suffix.lower() in {".json", ".jsonl", ".ndjson"}
        ]
        if not members:
            raise ValueError(f"no JSON or JSONL files found inside tar: {file_path.name}")

        jsonl_members = [m for m in members if Path(m.name).suffix.lower() in {".jsonl", ".ndjson"}]
        json_members = [m for m in members if Path(m.name).suffix.lower() == ".json"]

        if jsonl_members:
            remaining = count
            for member in jsonl_members:
                if remaining <= 0:
                    break
                stream = source_tar.extractfile(member)
                if stream is None:
                    continue
                lines = stream.read().splitlines(keepends=True)
                sampled_lines = []
                for line in lines:
                    if line.strip():
                        if remaining == 0:
                            break
                        remaining -= 1
                    sampled_lines.append(line)
                _add_bytes_to_tar(result_tar, member.name, b"".join(sampled_lines))
            if remaining == count:
                raise ValueError(f"no records found in JSONL files inside tar: {file_path.name}")
            return

        selected = json_members[:count]
        if len(json_members) == 1:
            member = json_members[0]
            stream = source_tar.extractfile(member)
            if stream is None:
                raise ValueError(f"failed to read JSON member: {member.name}")
            payload = stream.read()
            sampled_payload = _sample_json_payload(payload, count)
            _add_bytes_to_tar(result_tar, member.name, sampled_payload)
            return

        for member in selected:
            stream = source_tar.extractfile(member)
            if stream is None:
                continue
            _add_bytes_to_tar(result_tar, member.name, stream.read())
        if not selected:
            raise ValueError(f"no JSON files found inside tar: {file_path.name}")


def _sample_json_payload(payload: bytes, count: int) -> bytes:
    try:
        document = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid JSON content in dataset archive") from exc

    if isinstance(document, list):
        document = document[:count]
    elif isinstance(document, dict) and isinstance(document.get("record"), list):
        document["record"] = document["record"][:count]
    return json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8")


def _add_bytes_to_tar(archive: tarfile.TarFile, name: str, payload: bytes) -> None:
    safe_name = _normalize_member_path(name)
    if not safe_name:
        raise ValueError("archive member name is invalid")
    info = tarfile.TarInfo(name=safe_name)
    info.size = len(payload)
    info.mtime = int(datetime.now().timestamp())
    archive.addfile(info, io.BytesIO(payload))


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


def resolve_dataset_file(cstr: str) -> dict[str, Any]:
    """解析 CSTR 对应实体文件在 workspace/dataset 下的真实相对路径。

    下游算子（如 dataset_stop）需要真实存在的相对路径，而 CSTR 与磁盘文件名
    的大小写可能不一致（CSV 中 CSTR 为大写、磁盘文件为小写），因此统一在这里解析。
    """
    normalized = (cstr or "").strip()
    if not normalized:
        raise ValueError("cstr is required")

    dataset = get_dataset_by_cstr(normalized)
    if not dataset:
        raise ValueError(f"dataset not found or deleted: cstr={normalized}")

    download_path = str(dataset.get("download_path") or "").strip()
    file_path = _resolve_dataset_file_path(download_path) if download_path else None
    exists = bool(file_path and file_path.is_file())

    dataset_path = Path(download_path).as_posix() if download_path else None
    if file_path is not None and exists:
        try:
            dataset_path = file_path.resolve().relative_to(
                Path(DATASET_FILE_ABS_DIR).resolve()
            ).as_posix()
        except ValueError:
            dataset_path = file_path.name

    return {
        "cstr": normalized,
        "title": dataset.get("title"),
        "dataset_path": dataset_path,
        "format": file_path.suffix.lower().lstrip(".") if file_path else None,
        "size": file_path.stat().st_size if exists else None,
        "exists": exists,
        "hint": None if exists else (
            "该数据集当前没有就绪的本地实体文件，不要为它生成 dataset_stop 节点；"
            "可提示用户先准备/上传数据，或改用其他输入节点。"
        ),
    }


def _node_base(cstr: str, *, file_id: str, name: str, parent_id: str | None,
               path: str, is_file: bool, size: int | None) -> dict[str, Any]:
    suffix = Path(name).suffix.lower().lstrip(".") if is_file else None
    return {
        "datasetId": cstr,
        "downloadUrl": None,
        "fileId": file_id,
        "id": None,
        "isFile": is_file,
        "name": name,
        "parentId": parent_id,
        "path": path,
        "size": size,
        "suffix": suffix,
        "syncTime": None,
        "time": None,
        "type": None,
    }


def _local_file_node(file_path: Path, cstr: str) -> dict[str, Any]:
    resolved = str(file_path.resolve())
    return _node_base(
        cstr,
        file_id=resolved,
        name=file_path.name,
        parent_id=str(file_path.parent.resolve()),
        path=resolved,
        is_file=True,
        size=file_path.stat().st_size,
    )


def _list_tar_nodes(file_path: Path, cstr: str, fileld: str | None) -> list[dict[str, Any]]:
    """List immediate children of a virtual TAR directory without extracting it."""
    requested = _normalize_member_path(fileld or "")
    with tarfile.open(file_path, mode="r:*") as archive:
        members = [m for m in archive.getmembers() if _normalize_member_path(m.name)]
        member_paths = {_normalize_member_path(m.name): m for m in members}
        directories = {path.rstrip("/") for path, member in member_paths.items() if member.isdir()}
        for path in list(member_paths):
            parts = path.split("/")
            directories.update("/".join(parts[:index]) for index in range(1, len(parts)) if "/".join(parts[:index]))

        if requested and requested not in directories:
            if requested in member_paths and member_paths[requested].isfile():
                raise ValueError("fileld points to a file and cannot be expanded")
            raise ValueError(f"archive directory not found: {fileld}")

        children: dict[str, tuple[bool, Any]] = {}
        prefix = f"{requested}/" if requested else ""
        for path, member in member_paths.items():
            if not path.startswith(prefix):
                continue
            remainder = path[len(prefix):]
            if not remainder:
                continue
            name = remainder.split("/", 1)[0]
            child_path = f"{prefix}{name}".rstrip("/")
            is_file = "/" not in remainder and member.isfile()
            if child_path in children:
                continue
            children[child_path] = (is_file, member if is_file else None)

        for directory in directories:
            if not directory.startswith(prefix):
                continue
            remainder = directory[len(prefix):]
            if not remainder:
                continue
            name = remainder.split("/", 1)[0]
            child_path = f"{prefix}{name}".rstrip("/")
            children.setdefault(child_path, (False, None))

        archive_root = str(file_path.resolve())
        result = []
        for child_path in sorted(children, key=lambda value: ("/" in value[len(prefix):], value.lower())):
            is_file, member = children[child_path]
            result.append(_node_base(
                cstr,
                file_id=child_path,
                name=Path(child_path).name,
                parent_id=requested or archive_root,
                path=child_path,
                is_file=is_file,
                size=int(member.size) if is_file and member is not None else None,
            ))
        return result


def _normalize_member_path(value: str) -> str:
    normalized = str(value or "").replace("\\", "/").strip("/")
    if not normalized or normalized == ".":
        return ""
    parts = [part for part in normalized.split("/") if part not in {"", "."}]
    if any(part == ".." for part in parts):
        raise ValueError("fileld contains an invalid archive path")
    return "/".join(parts)
