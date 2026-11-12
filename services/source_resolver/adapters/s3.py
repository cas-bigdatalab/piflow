"""S3 输入源适配器。

复用 services.s3_source_service 的数据源列表与目录浏览能力，不直接接触凭据。
"""

from __future__ import annotations

from typing import Any

from services.s3_source_service import list_registered_s3_sources, list_s3_source_directory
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
            sources = list_registered_s3_sources()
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
            result = list_s3_source_directory(entry.source_id, relative_path=relative_path)
        except Exception as exc:  # noqa: BLE001 - 统一降级为适配器错误
            raise SourceAdapterError(f"浏览 S3 目录失败: {exc}") from exc
        entries = result.get("entries")
        return list(entries) if isinstance(entries, list) else []
