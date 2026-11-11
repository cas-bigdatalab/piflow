"""workspace 相对路径解析与安全校验。"""

from __future__ import annotations

from pathlib import Path

from infra.config_loader import resolve_workspace_root


def resolve_workspace_path(raw_path: str) -> Path:
    """把 workspace 相对路径解析为绝对路径，拒绝绝对路径与目录穿越。"""
    text = str(raw_path or "").strip().replace("\\", "/")
    if not text:
        raise ValueError("路径不能为空，请传入 workspace 相对路径")

    candidate_path = Path(text)
    if text.startswith("/") or candidate_path.is_absolute() or candidate_path.drive:
        raise ValueError(f"只接受 workspace 相对路径，例如 dataset/compounds.csv，收到: {raw_path}")

    parts = candidate_path.parts
    if any(part in ("..", "") for part in parts):
        raise ValueError(f"路径不合法，不能包含 '..': {raw_path}")

    workspace_root = resolve_workspace_root().resolve()
    resolved = (workspace_root / text).resolve()
    try:
        resolved.relative_to(workspace_root)
    except ValueError as exc:
        raise ValueError(f"路径越出 workspace 根目录: {raw_path}") from exc
    return resolved


def to_workspace_relative_path(path: Path) -> str:
    """把绝对路径转换为 workspace 相对路径（POSIX 分隔符）。"""
    workspace_root = resolve_workspace_root().resolve()
    return Path(path).resolve().relative_to(workspace_root).as_posix()
