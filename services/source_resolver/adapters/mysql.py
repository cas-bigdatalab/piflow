"""MySQL 输入源适配器。

表名即“路径”；通过 MySQLProvider 获取数据源与表清单。
"""

from __future__ import annotations

from typing import Any

from services.data_connections.registry import default_registry
from services.source_resolver.adapters.base import (
    BaseSourceAdapter,
    PathMatch,
    SourceAdapterError,
    SourceEntry,
    normalize_text,
)

MAX_TABLE_CANDIDATES = 10


class MysqlSourceAdapter(BaseSourceAdapter):
    type_code = "mysql"
    skill_name = "mysql_source_stop"
    path_param = "table_name"
    source_param = "source_id"
    path_label = "表名"

    def list_sources(self) -> list[SourceEntry]:
        try:
            sources = default_registry.get(self.type_code).list_sources()
        except Exception as exc:  # noqa: BLE001 - 统一降级为适配器错误
            raise SourceAdapterError(f"读取 MySQL 数据源列表失败: {exc}") from exc

        return [
            SourceEntry(
                type_code=self.type_code,
                source_id=source.source_id,
                display_name=source.name or source.source_id,
                root=source.database_name,
            )
            for source in sources
        ]

    def _match_paths(self, message: str, entry: SourceEntry) -> PathMatch:
        tables = self._list_tables(entry)
        if not tables:
            return PathMatch()

        text = normalize_text(message)
        matched = [name for name in tables if normalize_text(name) in text]
        if len(matched) == 1:
            return PathMatch(paths=(matched[0],))
        if len(matched) > 1:
            return PathMatch(candidates=tuple(matched))
        if len(tables) == 1:
            return PathMatch(paths=(tables[0],))
        return PathMatch()

    def _candidate_paths(self, entry: SourceEntry) -> list[str]:
        return self._list_tables(entry)[:MAX_TABLE_CANDIDATES]

    def output_for_path(self, path: str) -> str:
        return f"{path}.csv"

    def _list_tables(self, entry: SourceEntry) -> list[str]:
        try:
            tables = default_registry.get(self.type_code).list_resources({}, source_id=entry.source_id)
        except Exception as exc:  # noqa: BLE001 - 统一降级为适配器错误
            raise SourceAdapterError(f"读取 MySQL 表清单失败: {exc}") from exc

        names: list[str] = []
        for table in tables.items if hasattr(tables, "items") else tables or []:
            name = table.name if hasattr(table, "name") else table.get("name") if isinstance(table, dict) else table
            normalized = str(name or "").strip()
            if normalized and normalized not in names:
                names.append(normalized)
        return names
