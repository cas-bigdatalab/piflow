from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from infra.config_loader import resolve_workspace_root
from runtime.piflow_adapter import submit_frontend_dag
from runtime.piflow_run_query import (
    get_piflow_run_detail,
    get_piflow_run_progress,
    get_piflow_run_definition_snapshot,
)

from .result_resolver import RemoteExecutionError, ResultMeta, ResultResolver


@dataclass(frozen=True)
class ServerResource:
    cpu_cores: float
    memory_gb: float
    free_disk_gb: float
    hostname: str
    cpu_usage_percent: float = 0.0
    memory_usage_percent: float = 0.0
    available_memory_gb: float = 0.0
    total_memory_gb: float = 0.0
    used_disk_gb: float = 0.0
    total_disk_gb: float = 0.0
    os_name: str = ""
    os_version: str = ""


class RemoteExecutionFacade:
    def __init__(
        self,
        *,
        workspace_root: str | None = None,
        user_id: str | None = None,
        python_home: str | None = None,
        result_resolver: ResultResolver | None = None,
    ):
        self._workspace_root = str(
            resolve_workspace_root(workspace_root)
        )
        self._user_id = user_id
        self._python_home = python_home
        self._result_resolver = result_resolver or ResultResolver()

    def submit_dag(
        self,
        dag_definition_json: str,
        *,
        snapshot_definition_json: str = "",
    ) -> tuple[str, str]:
        try:
            definition = json.loads(dag_definition_json)
        except json.JSONDecodeError as exc:
            raise RemoteExecutionError("INVALID_ARGUMENT", "dag_definition_json must be valid json") from exc

        if not isinstance(definition, dict):
            raise RemoteExecutionError("INVALID_ARGUMENT", "dag_definition_json must decode to a json object")

        snapshot_definition = None
        if snapshot_definition_json:
            try:
                snapshot_definition = json.loads(snapshot_definition_json)
            except json.JSONDecodeError as exc:
                raise RemoteExecutionError(
                    "INVALID_ARGUMENT", "snapshot_definition_json must be valid json"
                ) from exc
            if not isinstance(snapshot_definition, dict):
                raise RemoteExecutionError(
                    "INVALID_ARGUMENT", "snapshot_definition_json must decode to a json object"
                )

        try:
            process = submit_frontend_dag(
                definition_json=definition,
                snapshot_definition=snapshot_definition,
                workspace_root=self._workspace_root,
                user_id=self._user_id,
                python_home=self._python_home,
            )
        except Exception as exc:
            raise RemoteExecutionError("INTERNAL_ERROR", f"submit dag failed: {exc}") from exc

        return str(process.pid()), "SUBMITTED"

    def get_run_status(self, run_id: str) -> tuple[str, str, str]:
        if not run_id.strip():
            raise RemoteExecutionError("INVALID_ARGUMENT", "run_id is required")

        try:
            result = get_piflow_run_progress(run_id)
        except Exception as exc:
            raise RemoteExecutionError("INTERNAL_ERROR", f"query run status failed: {exc}") from exc

        if result is None:
            raise RemoteExecutionError("RUN_NOT_FOUND", f"run not found: {run_id}")

        return (
            str(result.get("process_id") or run_id),
            str(result.get("status") or ""),
            str(result.get("error_message") or ""),
        )

    def get_run_status_detail(self, run_id: str) -> dict:
        """Return logical stop statuses, aggregating registered child sub-DAGs."""
        if not run_id.strip():
            raise RemoteExecutionError("INVALID_ARGUMENT", "run_id is required")
        summary = get_piflow_run_progress(run_id)
        detail = get_piflow_run_detail(run_id)
        if summary is None or detail is None:
            raise RemoteExecutionError("RUN_NOT_FOUND", f"run not found: {run_id}")

        snapshot = get_piflow_run_definition_snapshot(run_id) or {}
        definition = snapshot.get("definition_json") or {}
        logical_nodes = {
            str(node.get("node_id")): node
            for node in definition.get("nodes", [])
            if isinstance(node, dict) and node.get("node_id")
            and not _is_internal_status_node(node)
        }
        children = _load_child_subdags(run_id)

        statuses: dict[str, dict] = {}
        for stop in detail.get("stops", []):
            stop_uuid = str(stop.get("stop_uuid") or "")
            if not stop_uuid or _is_internal_stop(stop_uuid, stop.get("bundle")):
                continue
            if logical_nodes and stop_uuid not in logical_nodes:
                continue
            node = logical_nodes.get(stop_uuid, {})
            statuses[stop_uuid] = _serialize_stop_status(
                stop, str(node.get("execution_server") or "")
            )

        for child in children:
            target = str(child["remote_grpc_target"])
            client = self._create_status_client(target)
            try:
                response = client.get_run_status_detail(str(child["child_remote_run_id"]))
            finally:
                client.close()
            allowed = set(child.get("logical_stop_uuids") or [])
            for remote_stop in response.stops:
                stop_uuid = str(remote_stop.stop_uuid)
                if allowed and stop_uuid not in allowed:
                    continue
                statuses[stop_uuid] = {
                    "stop_uuid": stop_uuid,
                    "job_id": str(remote_stop.job_id),
                    "status": str(remote_stop.status),
                    "progress": float(remote_stop.progress),
                    "error_message": str(remote_stop.error_message),
                    "execution_server": target,
                    "started_at": str(remote_stop.started_at),
                    "finished_at": str(remote_stop.finished_at),
                }

        ordered_ids = list(logical_nodes) or list(statuses)
        stops = [statuses[node_id] for node_id in ordered_ids if node_id in statuses]
        if not logical_nodes:
            stops.extend(value for key, value in statuses.items() if key not in ordered_ids)
        completed = sum(stop["status"] in {"SUCCESS", "FAILED", "SKIPPED", "CANCELLED"} for stop in stops)
        progress = completed / len(ordered_ids) if ordered_ids else float(summary.get("progress") or 0)
        return {
            "run_id": run_id,
            "status": str(summary.get("status") or ""),
            "message": str(summary.get("error_message") or ""),
            "progress": progress,
            "stops": stops,
        }

    @staticmethod
    def _create_status_client(target: str):
        from .client import RemoteExecutionClient

        return RemoteExecutionClient(target)

    def get_job_log(self, request, timeout):
        from .log_resolver import LogResolver

        return LogResolver(self._workspace_root).job_log(request, timeout)

    def get_run_log(self, request, timeout):
        from .log_resolver import LogResolver

        return LogResolver(self._workspace_root).run_log(request, timeout)

    def get_server_resource(self) -> ServerResource:
        total_memory_gb, available_memory_gb = _memory_stats()
        used_disk_gb, total_disk_gb, free_disk_gb = _disk_stats(self._workspace_root)
        used_memory_gb = max(total_memory_gb - available_memory_gb, 0.0)
        return ServerResource(
            cpu_cores=float(_cpu_cores()),
            cpu_usage_percent=float(_cpu_usage_percent()),
            memory_gb=used_memory_gb,
            free_disk_gb=free_disk_gb,
            used_disk_gb=used_disk_gb,
            total_disk_gb=total_disk_gb,
            hostname=socket.gethostname(),
            memory_usage_percent=_memory_usage_percent(
                total_memory_gb=total_memory_gb,
                available_memory_gb=available_memory_gb,
            ),
            available_memory_gb=available_memory_gb,
            total_memory_gb=total_memory_gb,
            os_name=platform.system(),
            os_version=platform.release(),
        )

    def list_directory(self, path: str) -> list[dict]:
        """Expose only the existing shared input tree, never run logs or skills."""
        if not self._workspace_root:
            raise PermissionError("workspace not configured")
        if "\\" in path or "\x00" in path or ".." in path.split("/") or path.startswith("//"):
            raise ValueError("invalid path")
        if any(part.startswith(".") for part in Path(path).parts):
            raise ValueError("hidden directory")
        root = Path(self._workspace_root).resolve()
        directory = root / "cross_domain_test" / path.lstrip("/")
        if directory.resolve() != directory:
            raise PermissionError("symbolic links are not allowed")

        items = []
        for entry in directory.iterdir():
            if entry.is_symlink() or entry.name.startswith(".") or "\\" in entry.name:
                continue
            is_dir = entry.is_dir()
            if not is_dir and not entry.is_file():
                continue
            items.append({
                "name": entry.name,
                "is_directory": is_dir,
                "size": 0 if is_dir else entry.stat().st_size,
                "file_path": "" if is_dir else f"workspace/{entry.relative_to(root).as_posix()}",
            })
        return sorted(items, key=lambda item: (not item["is_directory"], item["name"]))

    def list_run_outputs(self, run_id: str) -> list[dict]:
        return self._result_resolver.list_run_outputs(self._workspace_root, run_id)

    def open_run_output(self, run_id: str, job_id: str) -> BinaryIO:
        return self._result_resolver.open_run_output(self._workspace_root, run_id, job_id)

    def get_run_result_meta(
        self,
        *,
        run_id: str,
        result_node_id: str = "",
        result_output_name: str = "",
    ) -> ResultMeta:
        return self._result_resolver.get_result_meta(
            run_id=run_id,
            result_node_id=result_node_id,
            result_output_name=result_output_name,
        )

    def open_result_file(
        self,
        *,
        run_id: str,
        result_node_id: str = "",
        result_output_name: str = "",
    ) -> BinaryIO:
        return self._result_resolver.open_result_file(
            run_id=run_id,
            result_node_id=result_node_id,
            result_output_name=result_output_name,
        )


def _load_child_subdags(run_id: str) -> list[dict]:
    from runtime.cross_domain_run_store import list_cross_domain_subdags

    try:
        return list_cross_domain_subdags(run_id)
    except Exception as exc:
        # Older installations may not have applied the additive cross-domain
        # schema yet. A local run without child records still remains queryable.
        if "piflow_cross_domain_subdag" in str(exc):
            return []
        raise


def _is_internal_status_node(node: dict) -> bool:
    skill = node.get("skill") or {}
    return str(skill.get("skill_name") or "").lower() in {
        "remotesubdagsourcenode", "file_save_stop"
    }


def _is_internal_stop(stop_uuid: str, bundle: str | None) -> bool:
    return stop_uuid.startswith("file_save__") or "RemoteSubDagSourceStop" in str(bundle or "")


def _serialize_stop_status(stop: dict, execution_server: str) -> dict:
    status = str(stop.get("status") or "")
    progress = 1.0 if status in {"SUCCESS", "FAILED", "SKIPPED", "CANCELLED"} else 0.0
    return {
        "stop_uuid": str(stop.get("stop_uuid") or ""),
        "job_id": str(stop.get("job_id") or ""),
        "status": status,
        "progress": progress,
        "error_message": str(stop.get("error_message") or ""),
        "execution_server": execution_server,
        "started_at": _timestamp(stop.get("started_at")),
        "finished_at": _timestamp(stop.get("finished_at")),
    }


def _timestamp(value) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value or "")


def _cpu_cores() -> float:
    count = os.cpu_count() or 0
    return float(count)


def _cpu_usage_percent() -> float:
    """Return a short-interval total CPU utilization percentage."""
    try:
        first = _read_cpu_times()
        time.sleep(0.1)
        second = _read_cpu_times()
        total_delta = second[0] - first[0]
        idle_delta = second[1] - first[1]
        if total_delta > 0:
            return max(0.0, min(100.0, (total_delta - idle_delta) / total_delta * 100.0))
    except (OSError, ValueError, IndexError):
        pass

    try:
        load_1m = os.getloadavg()[0]
        cores = max(1, os.cpu_count() or 1)
        return max(0.0, min(100.0, load_1m / cores * 100.0))
    except (AttributeError, OSError):
        return 0.0


def _read_cpu_times() -> tuple[float, float]:
    line = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0]
    values = [float(value) for value in line.split()[1:]]
    if len(values) < 4:
        raise ValueError("/proc/stat cpu line is incomplete")
    return sum(values), values[3]


def _memory_stats() -> tuple[float, float]:
    """Return total and available memory in GiB."""
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        available_pages = os.sysconf("SC_AVPHYS_PAGES")
        total_pages = os.sysconf("SC_PHYS_PAGES")
        return (
            float(page_size * total_pages) / (1024.0 ** 3),
            float(page_size * available_pages) / (1024.0 ** 3),
        )
    except (AttributeError, ValueError, OSError):
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            values: dict[str, float] = {}
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0].rstrip(":") in {"MemTotal", "MemAvailable"}:
                    values[parts[0].rstrip(":")] = float(parts[1]) / (1024.0 ** 2)
            return values.get("MemTotal", 0.0), values.get("MemAvailable", 0.0)
        return 0.0, 0.0


def _memory_usage_percent(*, total_memory_gb: float, available_memory_gb: float) -> float:
    if total_memory_gb <= 0:
        return 0.0
    return max(
        0.0,
        min(100.0, (total_memory_gb - available_memory_gb) / total_memory_gb * 100.0),
    )


def _free_disk_gb(workspace_root: str | None) -> float:
    path = Path(workspace_root or ".").expanduser().resolve()
    try:
        usage = shutil.disk_usage(path)
        return float(usage.free) / (1024.0 ** 3)
    except OSError:
        return 0.0


def _disk_stats(workspace_root: str | None) -> tuple[float, float, float]:
    path = Path(workspace_root or ".").expanduser().resolve()
    try:
        usage = shutil.disk_usage(path)
        total = float(usage.total) / (1024.0 ** 3)
        free = float(usage.free) / (1024.0 ** 3)
        return max(total - free, 0.0), total, free
    except OSError:
        return 0.0, 0.0, 0.0
