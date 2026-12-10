"""S3 输入源适配器。

通过 S3Provider 获取数据源列表与目录浏览能力，不直接接触凭据。
"""

from __future__ import annotations

from typing import Any

from services.data_connections.registry import default_registry
from services.source_resolver.adapters.base import (
    BaseSourceAdapter,
    SourceAdapterError,
    SourceEntry,
)


class S3SourceAdapter(BaseSourceAdapter):
    type_code = "s3"
    skill_name = "s3_file_source_stop"
    path_param = "input_file_path"
    source_param = "source_id"

    def list_sources(self) -> list[SourceEntry]:
        try:
            sources = default_registry.get(self.type_code).list_sources()
        except Exception as exc:  # noqa: BLE001 - 统一降级为适配器错误
            raise SourceAdapterError(f"读取 S3 数据源列表失败: {exc}") from exc

        return [
            SourceEntry(
                type_code=self.type_code,
                source_id=source.source_id,
                display_name=source.name or source.source_id,
                root=source.bucket,
                path=source.base_prefix,
            )
            for source in sources
        ]

    def list_children(self, entry: SourceEntry, relative_path: str = "") -> list[dict[str, Any]]:
        try:
            result = default_registry.get(self.type_code).list_resources({}, resource=relative_path, source_id=entry.source_id)
        except Exception as exc:  # noqa: BLE001 - 统一降级为适配器错误
            raise SourceAdapterError(f"浏览 S3 目录失败: {exc}") from exc

        entries = [{"name": item.name, "path": item.resource, "type": item.kind, **dict(item.metadata)} for item in result.items]

        # 服务返回的 path 相对于被列举目录，这里统一补回目录前缀，
        # 保证适配器对外始终是“相对数据源根目录”的路径。
        current_dir = str(relative_path or "").strip("/")
        if not current_dir:
            return list(entries)

        normalized: list[dict[str, Any]] = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").strip("/")
            if path and not path.startswith(f"{current_dir}/"):
                path = f"{current_dir}/{path}"
            normalized.append({**item, "path": path})
        return normalized
