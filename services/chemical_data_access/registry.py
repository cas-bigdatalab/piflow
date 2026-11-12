"""把 workspace 中的单个文件登记为数据集库中可浏览的数据集。

数据集库的详情与预览接口约定：
- ``/dataset.files`` 读取 RustFS ``dataset-files`` 桶中 ``datasets/{cstr}/`` 下的对象；
- ``/datasets/preview`` 支持 tar / xlsx / csv 形式的 ``download_path``。
登记时保持文件原格式（CSV 不转 xlsx），并把文件同步到 RustFS。
"""

from __future__ import annotations

import hashlib
import io
import math
import shutil
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from minio import Minio

from database.postgres import get_connection
from infra.config_loader import get_settings
from runtime.dataset_manager import DATASET_FILE_ABS_DIR

from .artifacts import build_download_url
from .paths import resolve_workspace_path

_GENERATED_CORPUS_TYPE = "知识语料"
_GENERATED_FIELD = "化学化工"
_GENERATED_SOURCE = "本地生成"
_GENERATED_TYPE = "数据集"

_RUSTFS_DATASET_BUCKET = "dataset-files"
_SUPPORTED_SUFFIXES = {".csv", ".xlsx", ".tar"}


def _single_file_insert_sql() -> str:
    return """
        INSERT INTO dataset (
            _id, corpus_type, cstr, description, field, raw_format, size,
            source, status, title, type, update_at, version, download_path
        )
        VALUES (
            %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s
        )
    """


def _sha512_hex(path: Path) -> str:
    digest = hashlib.sha512()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _rustfs_client() -> Minio:
    config = get_settings().rustfs_admin
    parsed_url = urlparse(str(config.base_url or "").strip())
    if not parsed_url.hostname:
        raise ValueError("rustfs_admin.base_url 未配置，无法同步数据集文件供数据集库浏览")
    if not config.access_key or not config.secret_key:
        raise ValueError("rustfs_admin.access_key / secret_key 未配置，无法同步数据集文件")
    return Minio(
        parsed_url.netloc,
        access_key=config.access_key,
        secret_key=config.secret_key,
        secure=parsed_url.scheme == "https",
    )


def _upload_dataset_object(client: Minio, local_path: Path, cstr: str) -> str:
    object_key = f"datasets/{cstr.lower()}/{local_path.name}"
    digest_text = _sha512_hex(local_path)
    try:
        client.fput_object(
            _RUSTFS_DATASET_BUCKET,
            object_key,
            str(local_path),
            content_type="application/octet-stream",
        )
        digest_bytes = digest_text.encode("utf-8")
        client.put_object(
            _RUSTFS_DATASET_BUCKET,
            f"{object_key}.sha512",
            io.BytesIO(digest_bytes),
            length=len(digest_bytes),
            content_type="text/plain",
        )
    except Exception as exc:  # minio 抛出的异常类型较多，统一转成业务错误
        raise ValueError(f"上传数据集文件到 RustFS 失败: {exc}") from exc
    return object_key


def _remove_objects_best_effort(client: Minio, object_keys: list[str]) -> None:
    for object_key in object_keys:
        for key in (object_key, f"{object_key}.sha512"):
            try:
                client.remove_object(_RUSTFS_DATASET_BUCKET, key)
            except Exception:  # noqa: BLE001 - 回滚阶段忽略清理异常
                continue


def register_file_as_dataset(
    file_path: str,
    title: str | None = None,
    description: str | None = None,
    *,
    public_base_url: str,
) -> dict[str, Any]:
    """把单个文件登记为数据集：保留原格式、同步 RustFS 并写入 dataset 表。"""
    source = resolve_workspace_path(file_path)
    if not source.is_file():
        raise FileNotFoundError(f"文件不存在: {file_path}")

    suffix = source.suffix.lower()
    if suffix not in _SUPPORTED_SUFFIXES:
        raise ValueError(
            f"仅支持 csv / xlsx / tar 文件登记为数据集，收到: {suffix or 'unknown'}"
        )

    dataset_dir = Path(DATASET_FILE_ABS_DIR)
    dataset_dir.mkdir(parents=True, exist_ok=True)

    cstr = f"CHEM-GEN-{uuid.uuid4().hex[:8].upper()}"
    entity_name = f"{cstr}{suffix}"
    entity_path = dataset_dir / entity_name
    if entity_path.exists():
        raise ValueError(f"目标文件已存在，请稍后重试: {entity_name}")
    shutil.copy2(source, entity_path)

    client = _rustfs_client()
    uploaded_keys: list[str] = []
    try:
        uploaded_keys.append(_upload_dataset_object(client, entity_path, cstr))

        title_value = (title or source.name).strip() or source.name
        description_value = description.strip() if description else None
        file_size = entity_path.stat().st_size

        with closing(get_connection()) as conn:
            with conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        _single_file_insert_sql(),
                        (
                            f"local_{uuid.uuid4().hex}",
                            _GENERATED_CORPUS_TYPE,
                            cstr,
                            description_value,
                            _GENERATED_FIELD,
                            entity_path.suffix.lstrip(".").upper() or None,
                            math.ceil(file_size / 1024),
                            _GENERATED_SOURCE,
                            9,
                            title_value,
                            _GENERATED_TYPE,
                            datetime.now(),
                            "1",
                            entity_name,
                        ),
                    )
    except Exception:
        _remove_objects_best_effort(client, uploaded_keys)
        entity_path.unlink(missing_ok=True)
        raise

    return {
        "cstr": cstr,
        "title": title_value,
        "downloadPath": entity_name,
        "fileSize": file_size,
        "downloadUrl": build_download_url(entity_path, public_base_url=public_base_url),
    }
