"""数据集输入源适配器。

数据来源为工程 workspace/dataset 目录，与 dataset_stop 的加载口径一致。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from infra.config_loader import resolve_workspace_root
from services.source_resolver.adapters.base import BaseSourceAdapter, SourceEntry


class DatasetSourceAdapter(BaseSourceAdapter):
    type_code = "dataset"
    skill_name = "dataset_stop"
    path_param = "dataset_path"
    source_param = None
    max_scan_dirs = 200
    max_scan_depth = 6

    def __init__(self, dataset_root: Path | str | None = None) -> None:
        self._dataset_root = Path(dataset_root).resolve() if dataset_root else None

    @property
    def dataset_root(self) -> Path:
        if self._dataset_root is not None:
            return self._dataset_root
        return (resolve_workspace_root() / "dataset").resolve()

    def list_sources(self) -> list[SourceEntry]:
        root = self.dataset_root
        if not root.is_dir():
            return []
        return [
            SourceEntry(
                type_code=self.type_code,
                source_id="",
                display_name="数据集",
                root=str(root),
            )
        ]

    def list_children(self, entry: SourceEntry, relative_path: str = "") -> list[dict[str, Any]]:
        base = Path(entry.root).resolve()
        target = (base / relative_path).resolve() if relative_path else base
        try:
            target.relative_to(base)
        except ValueError:
            return []
        if not target.is_dir():
            return []

        items: list[dict[str, Any]] = []
        for path in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if path.name.startswith("."):
                continue
            items.append(
                {
                    "name": path.name,
                    "path": path.relative_to(base).as_posix(),
                    "type": "directory" if path.is_dir() else "file",
                }
            )
        return items

    def output_for_path(self, path: str) -> str:
        return path

    def build_params(self, entry: SourceEntry, path: str) -> dict[str, Any]:
        return {
            self.path_param: path,
            "output": self.output_for_path(path),
        }

    def _default_path(self, entry: SourceEntry) -> str | None:
        files = self._all_files(entry)
        return files[0] if len(files) == 1 else None

    def _candidate_paths(self, entry: SourceEntry) -> list[str]:
        return self._all_files(entry)

    def _all_files(self, entry: SourceEntry) -> list[str]:
        root = Path(entry.root)
        if not root.is_dir():
            return []
        return sorted(
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file() and not path.name.startswith(".")
        )
