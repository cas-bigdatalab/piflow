"""把 workspace 中的单个文件登记为可检索的数据集。"""

from __future__ import annotations

import math
import shutil
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from database.postgres import get_connection
from runtime.dataset_manager import DATASET_FILE_ABS_DIR

from .artifacts import build_download_url
from .paths import resolve_workspace_path

_GENERATED_CORPUS_TYPE = "知识语料"
_GENERATED_FIELD = "化学化工"
_GENERATED_SOURCE = "本地生成"
_GENERATED_TYPE = "数据集"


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


def register_file_as_dataset(
    file_path: str,
    title: str | None = None,
    description: str | None = None,
    *,
    public_base_url: str,
) -> dict[str, Any]:
    """复制文件到 workspace/dataset 并写入 dataset 表，返回可下载地址。"""
    source = resolve_workspace_path(file_path)
    if not source.is_file():
        raise FileNotFoundError(f"文件不存在: {file_path}")

    dataset_dir = Path(DATASET_FILE_ABS_DIR)
    dataset_dir.mkdir(parents=True, exist_ok=True)

    cstr = f"CHEM-GEN-{uuid.uuid4().hex[:8].upper()}"
    suffix = source.suffix.lower()
    target_name = f"{cstr}{suffix}"
    target = dataset_dir / target_name
    if target.exists():
        raise ValueError(f"目标文件已存在，请稍后重试: {target_name}")

    shutil.copy2(source, target)

    title_value = (title or source.name).strip() or source.name
    description_value = description.strip() if description else None
    file_size = target.stat().st_size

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
                        suffix.lstrip(".").upper() or None,
                        math.ceil(file_size / 1024),
                        _GENERATED_SOURCE,
                        9,
                        title_value,
                        _GENERATED_TYPE,
                        datetime.now(),
                        "1",
                        target_name,
                    ),
                )

    return {
        "cstr": cstr,
        "title": title_value,
        "downloadPath": target_name,
        "fileSize": file_size,
        "downloadUrl": build_download_url(target, public_base_url=public_base_url),
    }
