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
from runtime.piflow_run_query import get_piflow_run_progress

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
