"""Temporary startup import of bundled dataset files into S3-compatible storage."""

from __future__ import annotations

import hashlib
import io
import logging
from pathlib import Path
from urllib.parse import urlparse

from minio import Minio
from minio.error import S3Error

from infra.config_loader import get_settings
from runtime.dataset_manager import DATASET_FILE_ABS_DIR

log = logging.getLogger("flow.dataset_storage_bootstrap")

_BUCKET = "dataset-files"
_SUPPORTED_SUFFIXES = {".csv", ".tar", ".xlsx"}


def _object_exists(client: Minio, object_name: str) -> bool:
    try:
        client.stat_object(_BUCKET, object_name)
        return True
    except S3Error as exc:
        if exc.code in {"NoSuchKey", "NotFound"}:
            return False
        raise


def _sha512_local_file(path: Path) -> bytes:
    digest = hashlib.sha512()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().encode("ascii")


def _sha512_object(client: Minio, object_name: str) -> bytes:
    digest = hashlib.sha512()
    response = client.get_object(_BUCKET, object_name)
    try:
        for chunk in response.stream(1024 * 1024):
            digest.update(chunk)
    finally:
        response.close()
        response.release_conn()
    return digest.hexdigest().encode("ascii")


def initialize_dataset_object_storage() -> int:
    """Upload missing top-level dataset files and SHA512 objects; never overwrite."""
    config = get_settings().rustfs_admin
    parsed_url = urlparse(str(config.base_url or "").strip())
    if not parsed_url.hostname:
        raise ValueError("rustfs_admin.base_url 未配置，无法初始化数据集对象存储")
    if not config.access_key or not config.secret_key:
        raise ValueError("rustfs_admin.access_key / secret_key 未配置")

    client = Minio(
        parsed_url.netloc,
        access_key=config.access_key,
        secret_key=config.secret_key,
        session_token=config.session_token or None,
        secure=parsed_url.scheme == "https",
        region=config.region or None,
    )
    if not client.bucket_exists(_BUCKET):
        client.make_bucket(_BUCKET, location=config.region or None)
        log.info("created object storage bucket %s", _BUCKET)

    dataset_dir = Path(DATASET_FILE_ABS_DIR)
    if not dataset_dir.is_dir():
        log.warning("dataset bootstrap directory does not exist: %s", dataset_dir)
        return 0

    uploaded = 0
    for local_path in sorted(dataset_dir.iterdir()):
        if not local_path.is_file() or local_path.suffix.lower() not in _SUPPORTED_SUFFIXES:
            continue

        cstr = local_path.stem.lower()
        object_name = f"datasets/{cstr}/{local_path.name}"
        digest_name = f"{object_name}.sha512"

        object_exists = _object_exists(client, object_name)
        if not object_exists:
            client.fput_object(
                _BUCKET,
                object_name,
                str(local_path),
                content_type="application/octet-stream",
            )
            uploaded += 1
            log.info("uploaded dataset object %s", object_name)

        if not _object_exists(client, digest_name):
            digest_bytes = (
                _sha512_local_file(local_path)
                if not object_exists
                else _sha512_object(client, object_name)
            )
            client.put_object(
                _BUCKET,
                digest_name,
                io.BytesIO(digest_bytes),
                length=len(digest_bytes),
                content_type="text/plain",
            )
            uploaded += 1
            log.info("uploaded dataset checksum %s", digest_name)

    log.info("dataset object storage initialization complete, uploaded_objects=%d", uploaded)
    return uploaded
