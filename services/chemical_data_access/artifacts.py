"""化工工具产物的临时目录、过期清理与下载地址构造（全部为新增逻辑）。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from infra.config_loader import resolve_workspace_root
from runtime.dataset_manager import DATASET_FILE_ABS_DIR

CHEMICAL_TEMP_RETENTION_HOURS = 24
CHEMICAL_TEMP_FILE_PREFIX = "chemical-generated-"


def prepare_temp_dir(retention_hours: int = CHEMICAL_TEMP_RETENTION_HOURS) -> Path:
    """创建 workspace/dataset/temp 并清理过期的化工临时产物。"""
    if retention_hours <= 0:
        raise ValueError("chemical temp retention_hours must be positive")

    temp_dir = (Path(DATASET_FILE_ABS_DIR) / "temp").resolve()
    workspace_root = resolve_workspace_root().resolve()
    try:
        temp_dir.relative_to(workspace_root)
    except ValueError as exc:
        raise ValueError("chemical temp directory must be inside the configured workspace root") from exc

    temp_dir.mkdir(parents=True, exist_ok=True)
    _cleanup_expired(temp_dir, retention_hours)
    return temp_dir


def _cleanup_expired(temp_dir: Path, retention_hours: int) -> None:
    cutoff = datetime.now().timestamp() - retention_hours * 3600
    for artifact_path in temp_dir.glob(f"{CHEMICAL_TEMP_FILE_PREFIX}*"):
        if artifact_path.is_symlink() or not artifact_path.is_file():
            continue
        try:
            if artifact_path.stat().st_mtime < cutoff:
                artifact_path.unlink()
        except FileNotFoundError:
            continue


def build_download_url(path: Path, *, public_base_url: str) -> str:
    """把 workspace 内的文件转换为公开下载地址。"""
    base_url = str(public_base_url or "").strip().rstrip("/")
    parsed_url = urlparse(base_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ValueError("public_base_url must be an absolute HTTP(S) URL")

    workspace_root = resolve_workspace_root().resolve()
    workspace_relative_path = Path(path).resolve().relative_to(workspace_root).as_posix()
    return (
        f"{base_url}/api/piflow/v1/workspace/download/root?"
        f"{urlencode({'path': workspace_relative_path})}"
    )


def build_temp_download(
    artifact_path: Path,
    *,
    public_base_url: str,
    retention_hours: int = CHEMICAL_TEMP_RETENTION_HOURS,
) -> dict[str, Any]:
    """生成临时产物的下载信息：文件名、下载地址与过期时间。"""
    return {
        "fileName": artifact_path.name,
        "downloadUrl": build_download_url(artifact_path, public_base_url=public_base_url),
        "expiresAt": datetime.fromtimestamp(
            artifact_path.stat().st_mtime + retention_hours * 3600,
            tz=timezone.utc,
        ).isoformat(),
    }
