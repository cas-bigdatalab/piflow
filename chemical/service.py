"""Chemical PostgreSQL-backed service."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import Any, Callable, Iterable

from piflow_engine.cn.piflow.remote.client import RemoteExecutionClient

from database.postgres import get_connection

from .config import ChemicalConfig, ChemicalNode, load_chemical_config
from .node_repository import (
    change_running_count,
    add_software_instance,
    delete_software_instance,
    ensure_software_instances,
    ensure_schema,
    fetch_node_record,
    fetch_node_records,
    has_available_software_bindings,
    has_software as db_has_software,
    list_running_jobs,
    list_node_filter_options,
    list_software_instances,
    recover_stale_running_jobs as recover_stale_running_jobs_rows,
    set_running_count,
    sync_config_nodes,
    update_node_description,
    update_node_resource,
    update_software_instance,
    try_reserve_software_instance,
    release_software_instance,
)


@dataclass(frozen=True)
class ChemicalSoftwareInstanceRow:
    node_name: str
    instances: dict[str, int]


@dataclass(frozen=True)
class ChemicalNodeDetail:
    name: str
    ip: str
    port: int
    software: tuple[str, ...]
    cpu_cores: float | None
    cpu_usage_percent: float | None
    memory_usage_percent: float | None
    available_memory_gb: float | None
    total_memory_gb: float | None
    memory_gb: float | None
    free_disk_gb: float | None
    used_disk_gb: float | None
    total_disk_gb: float | None
    hostname: str
    status: str
    error_message: str
    last_refreshed_at: datetime | None
    software_instances: dict[str, int]
    software_details: tuple[dict[str, Any], ...] = ()
    current_running: tuple[dict[str, Any], ...] = ()
    enabled: bool = True
    os_name: str = ""
    os_version: str = ""
    description: str = ""


class ChemicalService:
    def __init__(
        self,
        config_path: str | Path,
        *,
        client_factory: Callable[[str], RemoteExecutionClient] = RemoteExecutionClient,
        max_workers: int = 8,
    ) -> None:
        self._config_path = Path(config_path)
        self._client_factory = client_factory
        self._max_workers = max(1, max_workers)
        self._lock = RLock()
        self._config = load_chemical_config(self._config_path)

    @property
    def config(self) -> ChemicalConfig:
        return self._config

    def get_effective_config(self) -> ChemicalConfig:
        """Return runtime configuration with node software loaded from PostgreSQL."""
        self.initialize()
        with get_connection() as conn:
            records = fetch_node_records(conn)
        nodes = tuple(
            ChemicalNode(
                name=str(record["name"]),
                ip=str(record["ip"]),
                port=int(record["port"]),
                software=tuple(str(item) for item in record.get("software") or []),
            )
            for record in records
        )
        return ChemicalConfig(main_node=self._config.main_node, nodes=nodes)

    def initialize(self) -> None:
        with get_connection() as conn:
            ensure_schema(conn)
            self._sync_config(conn, self._config.nodes)

    def recover_stale_running_jobs(self) -> int:
        self.ensure_schema()
        with get_connection() as conn:
            return recover_stale_running_jobs_rows(conn)

    def update_description(self, node_name: str, description: str) -> None:
        self.ensure_schema()
        with get_connection() as conn:
            update_node_description(
                conn,
                node_name=node_name,
                description=str(description or "").strip(),
            )

    def has_software(self, node_name: str, software: str) -> bool:
        self.ensure_schema()
        with get_connection() as conn:
            return db_has_software(conn, node_name=node_name, software=software)

    def has_available_software_bindings(
        self,
        bindings: Iterable[tuple[str, str]],
    ) -> bool:
        self.ensure_schema()
        with get_connection() as conn:
            return has_available_software_bindings(conn, bindings=bindings)

    def ensure_schema(self) -> None:
        with get_connection() as conn:
            ensure_schema(conn)

    def reload_config(self) -> ChemicalConfig:
        config = load_chemical_config(self._config_path)
        with self._lock:
            self._config = config
        return config

    def refresh(self) -> list[ChemicalNodeDetail]:
        with self._lock:
            config = self._config

        self.initialize()

        nodes = self._effective_nodes()
        if not nodes:
            return []

        rows: list[ChemicalNodeDetail] = []
        worker_count = min(self._max_workers, len(nodes))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = {executor.submit(self._refresh_node, node): node for node in nodes}
            for future in as_completed(futures):
                node = futures[future]
                try:
                    detail = future.result()
                except Exception as exc:  # pragma: no cover - defensive fallback
                    detail = self._failed_detail(node, str(exc))
                rows.append(detail)

        rows.sort(key=lambda item: item.name)
        with get_connection() as conn:
            for row in rows:
                update_node_resource(
                    conn,
                    node_name=row.name,
                    cpu_cores=row.cpu_cores,
                    cpu_usage_percent=row.cpu_usage_percent,
                    memory_usage_percent=row.memory_usage_percent,
                    available_memory_gb=row.available_memory_gb,
                    total_memory_gb=row.total_memory_gb,
                    memory_gb=row.memory_gb,
                    free_disk_gb=row.free_disk_gb,
                    used_disk_gb=row.used_disk_gb,
                    total_disk_gb=row.total_disk_gb,
                    hostname=row.hostname,
                    os_name=row.os_name,
                    os_version=row.os_version,
                    status=row.status,
                    error_message=row.error_message,
                )
        return self.list_node_details()

    def list_node_details(
        self,
        *,
        keyword: str | None = None,
        statuses: list[str] | None = None,
        software_instance_name: str | None = None,
        include_running: bool = False,
    ) -> list[ChemicalNodeDetail]:
        self.ensure_schema()
        normalized_statuses = self._normalize_statuses(statuses)
        with get_connection() as conn:
            records = fetch_node_records(
                conn,
                keyword=(keyword or "").strip() or None,
                statuses=normalized_statuses or None,
                software_instance_name=(software_instance_name or "").strip() or None,
            )
        details = [self._record_to_detail(record) for record in records]
        if not include_running:
            return details
        running = self.list_running_jobs()
        by_node: dict[str, list[dict[str, Any]]] = {}
        for job in running:
            by_node.setdefault(str(job["node_name"]), []).append(dict(job))
        return [
            replace(detail, current_running=tuple(by_node.get(detail.name, [])))
            for detail in details
        ]

    def list_node_filter_options(
        self,
        *,
        include_disabled: bool = False,
    ) -> dict[str, list[dict[str, Any]]]:
        self.ensure_schema()
        with get_connection() as conn:
            return list_node_filter_options(
                conn,
                include_disabled=include_disabled,
            )

    @staticmethod
    def _normalize_statuses(statuses: list[str] | None) -> list[str]:
        allowed = {"healthy", "unreachable", "unknown"}
        normalized: list[str] = []
        for item in statuses or []:
            for value in str(item).split(","):
                value = value.strip().lower()
                if not value:
                    continue
                if value not in allowed:
                    raise ValueError(
                        f"unsupported node status: {value}; "
                        f"expected one of {', '.join(sorted(allowed))}"
                    )
                if value not in normalized:
                    normalized.append(value)
        return normalized

    def get_node_detail(
        self,
        node_name: str,
        *,
        include_running: bool = False,
    ) -> ChemicalNodeDetail:
        self.ensure_schema()
        with get_connection() as conn:
            record = fetch_node_record(conn, node_name)
        if record is None:
            raise KeyError(f"chemical node not found: {node_name}")
        detail = self._record_to_detail(record)
        if not include_running:
            return detail
        return replace(
            detail,
            current_running=tuple(self.list_running_jobs(node_name)),
        )

    def get_node(self, node_name: str) -> ChemicalNodeDetail:
        """Backward-compatible alias for database-backed node lookup."""

        return self.get_node_detail(node_name)

    def list_software_instances(
        self,
        *,
        node_name: str | None = None,
        software_key: str | None = None,
    ) -> list[dict[str, Any]]:
        self.ensure_schema()
        with get_connection() as conn:
            return list_software_instances(
                conn, node_name=node_name, software_key=software_key
            )

    def add_software_instance(
        self,
        node_name: str,
        software_key: str,
        *,
        display_name: str | None = None,
        instance_name: str,
        concurrency_limit: int,
        enabled: bool = True,
    ) -> dict[str, Any]:
        self.ensure_schema()
        with get_connection() as conn:
            return add_software_instance(
                conn,
                node_name=node_name,
                software_key=software_key,
                display_name=display_name,
                instance_name=instance_name,
                concurrency_limit=concurrency_limit,
                enabled=enabled,
            )

    def update_software_instance(
        self,
        instance_id: int,
        *,
        node_name: str | None = None,
        display_name: str | None = None,
        instance_name: str | None = None,
        concurrency_limit: int | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        self.ensure_schema()
        with get_connection() as conn:
            return update_software_instance(
                conn,
                instance_id=instance_id,
                node_name=node_name,
                display_name=display_name,
                instance_name=instance_name,
                concurrency_limit=concurrency_limit,
                enabled=enabled,
            )

    def delete_software_instance(
        self, instance_id: int, *, node_name: str | None = None
    ) -> None:
        self.ensure_schema()
        with get_connection() as conn:
            delete_software_instance(
                conn, instance_id=instance_id, node_name=node_name
            )

    def try_reserve_software_instance(
        self, node_name: str, software_key: str
    ) -> dict[str, Any] | None:
        self.ensure_schema()
        with get_connection() as conn:
            return try_reserve_software_instance(
                conn, node_name=node_name, software_key=software_key
            )

    def release_software_instance(self, instance_id: int) -> None:
        self.ensure_schema()
        with get_connection() as conn:
            release_software_instance(conn, instance_id=instance_id)

    def list_running_jobs(self, node_name: str | None = None) -> list[dict[str, Any]]:
        self.ensure_schema()
        with get_connection() as conn:
            return list_running_jobs(conn, node_name=node_name)

    def change_software_instance_count(self, node_name: str, software: str, delta: int) -> None:
        self.ensure_schema()
        with get_connection() as conn:
            change_running_count(conn, node_name=node_name, software=software, delta=delta)

    def increment_software_instance_count(self, node_name: str, software: str, delta: int = 1) -> None:
        self.change_software_instance_count(node_name, software, delta)

    def set_software_instance_count(self, node_name: str, software: str, count: int) -> None:
        self.ensure_schema()
        with get_connection() as conn:
            set_running_count(conn, node_name=node_name, software=software, count=count)

    def list_software_columns(self) -> tuple[str, ...]:
        self.initialize()
        return tuple(
            sorted(
                {
                    software
                    for node in self._effective_nodes()
                    for software in node.software
                }
            )
        )

    def list_software_instance_table(self) -> list[ChemicalSoftwareInstanceRow]:
        return [
            ChemicalSoftwareInstanceRow(
                node_name=detail.name,
                instances=dict(detail.software_instances),
            )
            for detail in self.list_node_details()
        ]

    def _sync_config(self, conn, nodes: Iterable[ChemicalNode]) -> None:
        node_rows = [
            {
                "name": node.name,
                "ip": node.ip,
                "port": node.port,
                "software": node.software,
            }
            for node in nodes
        ]
        inserted_names = sync_config_nodes(conn, node_rows)
        if inserted_names:
            ensure_software_instances(
                conn,
                [node for node in node_rows if node["name"] in inserted_names],
            )

    def _effective_nodes(self) -> tuple[ChemicalNode, ...]:
        with get_connection() as conn:
            records = fetch_node_records(conn)
        return tuple(
            ChemicalNode(
                name=str(record["name"]),
                ip=str(record["ip"]),
                port=int(record["port"]),
                software=tuple(str(item) for item in record.get("software") or []),
            )
            for record in records
        )

    def _refresh_node(self, node: ChemicalNode) -> ChemicalNodeDetail:
        target = f"{node.ip}:{node.port}"
        client = self._client_factory(target)
        try:
            resource = client.get_server_resource()
            return ChemicalNodeDetail(
                name=node.name,
                ip=node.ip,
                port=node.port,
                software=node.software,
                cpu_cores=float(resource.cpu_cores),
                cpu_usage_percent=float(getattr(resource, "cpu_usage_percent", 0.0)),
                memory_usage_percent=float(getattr(resource, "memory_usage_percent", 0.0)),
                available_memory_gb=float(getattr(resource, "available_memory_gb", resource.memory_gb)),
                total_memory_gb=float(getattr(resource, "total_memory_gb", 0.0)),
                memory_gb=float(resource.memory_gb),
                free_disk_gb=float(resource.free_disk_gb),
                used_disk_gb=float(getattr(resource, "used_disk_gb", 0.0)),
                total_disk_gb=float(getattr(resource, "total_disk_gb", 0.0)),
                hostname=str(resource.hostname or ""),
                os_name=str(getattr(resource, "os_name", "") or ""),
                os_version=str(getattr(resource, "os_version", "") or ""),
                status="healthy",
                error_message="",
                last_refreshed_at=datetime.now().astimezone(),
                software_instances={},
                software_details=_software_details(node.software, {}),
            )
        except Exception as exc:
            return self._failed_detail(node, str(exc))
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()

    @staticmethod
    def _failed_detail(node: ChemicalNode, error_message: str) -> ChemicalNodeDetail:
        return ChemicalNodeDetail(
            name=node.name,
            ip=node.ip,
            port=node.port,
            software=node.software,
            cpu_cores=None,
            cpu_usage_percent=None,
            memory_usage_percent=None,
            available_memory_gb=None,
            total_memory_gb=None,
            memory_gb=None,
            free_disk_gb=None,
            used_disk_gb=None,
            total_disk_gb=None,
            hostname="",
            os_name="",
            os_version="",
            status="unreachable",
            error_message=error_message,
            last_refreshed_at=datetime.now().astimezone(),
            software_instances={},
            software_details=_software_details(node.software, {}),
        )

    @staticmethod
    def _record_to_detail(record) -> ChemicalNodeDetail:
        software = tuple(str(item) for item in record.get("software") or [])
        software_instances = dict(record.get("software_instances") or {})
        software_details = tuple(
            dict(item)
            for item in (record.get("software_details") or [])
        )
        return ChemicalNodeDetail(
            name=str(record["name"]),
            ip=str(record["ip"]),
            port=int(record["port"]),
            software=software,
            cpu_cores=record.get("cpu_cores"),
            cpu_usage_percent=record.get("cpu_usage_percent"),
            memory_usage_percent=record.get("memory_usage_percent"),
            available_memory_gb=record.get("available_memory_gb"),
            total_memory_gb=record.get("total_memory_gb"),
            memory_gb=record.get("memory_gb"),
            free_disk_gb=record.get("free_disk_gb"),
            used_disk_gb=record.get("used_disk_gb"),
            total_disk_gb=record.get("total_disk_gb"),
            hostname=str(record.get("hostname") or ""),
            enabled=bool(record.get("enabled", True)),
            os_name=str(record.get("os_name") or ""),
            os_version=str(record.get("os_version") or ""),
            description=str(record.get("description") or ""),
            status=str(record.get("status") or "unknown"),
            error_message=str(record.get("error_message") or ""),
            last_refreshed_at=record.get("last_refreshed_at"),
            software_instances={str(k): int(v) for k, v in software_instances.items()},
            software_details=software_details,
        )


def _software_details(
    software: Iterable[str],
    running_counts: dict[str, int],
) -> tuple[dict[str, Any], ...]:
    return tuple(
        {
            "software_key": str(item),
            "display_name": str(item),
            "enabled": True,
            "running_count": int(running_counts.get(str(item), 0)),
        }
        for item in software
    )


class ChemicalNodeResourceService(ChemicalService):
    """Backward-compatible alias for the previous service name."""


ChemicalNodeResource = ChemicalNodeDetail
