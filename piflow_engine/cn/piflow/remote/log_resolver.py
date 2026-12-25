from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

import grpc

from runtime.cross_domain_run_store import list_cross_domain_subdags
from runtime.piflow_run_query import get_piflow_flow_log_path, get_run_job_log_paths
from ..runtime.logging.event_formatter import format_log_event_line
from .client import RemoteExecutionClient
from .result_resolver import RemoteExecutionError
from .timeouts import DEFAULT_RPC_TIMEOUT_SECONDS

_FIELDS = {"business": "log_path", "stdout": "stdout_log_path", "stderr": "stderr_log_path"}
_MAX_LINES = 2000
_MAX_BYTES = 4 * 1024 * 1024


def _limit(request):
    if not request.run_id.strip() or request.max_lines < 0:
        raise RemoteExecutionError("INVALID_ARGUMENT", "invalid run_id or max_lines")
    return min(request.max_lines or _MAX_LINES, _MAX_LINES)


def _event(line):
    try:
        value = json.loads(line)
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def _event_time(line):
    try:
        stamp = datetime.fromisoformat(str(_event(line).get("time", "")))
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def _deadline(timeout):
    budget = DEFAULT_RPC_TIMEOUT_SECONDS if timeout is None else min(timeout, DEFAULT_RPC_TIMEOUT_SECONDS)
    # Reserve a little time for the primary to send partial results.
    return monotonic() + max(0, budget - min(1, budget * 0.1))


def _client(child, deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise RemoteExecutionError("DEADLINE_EXCEEDED", "child log query timed out")
    return RemoteExecutionClient(child["remote_grpc_target"], rpc_timeout_seconds=remaining)


class LogResolver:
    def __init__(self, workspace_root):
        self.root = Path(workspace_root).resolve()

    def _tail(self, run_id, raw_path, limit, job_id=None):
        if not raw_path:
            raise RemoteExecutionError("LOG_PENDING", "log not available")
        path = Path(raw_path).resolve()
        run_dir = self.root / run_id
        if (run_dir.parent != self.root or run_dir.resolve() != run_dir
                or not path.is_relative_to(run_dir)):
            raise RemoteExecutionError("FILE_OUTSIDE_WORKSPACE", "invalid run log path")
        if not path.is_file():
            raise RemoteExecutionError("LOG_NOT_FOUND", "log file not found")
        # Bound the read even when a command prints a single very long line.
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            start = max(0, size - _MAX_BYTES)
            stream.seek(max(0, start - 1))
            partial = start > 0 and stream.read(1) != b"\n"
            data = stream.read(_MAX_BYTES)
        if partial and b"\n" in data[:-1]:
            data = data.partition(b"\n")[2]
        lines = data.decode("utf-8", errors="replace").splitlines()
        if job_id:
            # Same-name stops may share a business log.
            lines = [line for line in lines if _event(line).get("job_id") == job_id]
        return lines[-limit:]

    def job_log(self, request, timeout):
        limit = _limit(request)
        field = _FIELDS.get(request.log_type)
        if not field or not request.stop_uuid.strip() or not request.job_id.strip():
            raise RemoteExecutionError("INVALID_ARGUMENT", "invalid job log parameters")
        if not request.local_only:
            deadline = _deadline(timeout)
            matches = [child for child in list_cross_domain_subdags(request.run_id)
                       if request.stop_uuid in child["logical_stop_uuids"]]
            if len(matches) > 1:
                raise RemoteExecutionError("INTERNAL_ERROR", "ambiguous stop routing")
            if matches:
                child = matches[0]
                with closing(_client(child, deadline)) as client:
                    return client.get_job_log(
                        child["child_remote_run_id"], stop_uuid=request.stop_uuid,
                        job_id=request.job_id, log_type=request.log_type,
                        max_lines=limit, local_only=True,
                    )
        row = get_run_job_log_paths(request.run_id, request.stop_uuid, request.job_id)
        if not row:
            raise RemoteExecutionError("RUN_NOT_FOUND", "job not found in run")
        business = request.log_type == "business"
        lines = self._tail(request.run_id, row[field], limit, request.job_id if business else None)
        if business:
            lines = [format_log_event_line(line) for line in lines]
        return "\n".join(lines).encode()

    def run_log(self, request, timeout):
        limit = _limit(request)
        deadline = _deadline(timeout)
        row = get_piflow_flow_log_path(request.run_id)
        if not row:
            raise RemoteExecutionError("RUN_NOT_FOUND", "run not found")
        lines = self._tail(request.run_id, row["log_path"], limit)
        if request.local_only:
            return "\n".join(lines).encode()

        def read_child(child):
            try:
                with closing(_client(child, deadline)) as client:
                    data = client.get_run_log(child["child_remote_run_id"], max_lines=limit, local_only=True)
                return data.decode("utf-8", errors="replace").splitlines()
            except (grpc.RpcError, RemoteExecutionError):
                return None

        children = list_cross_domain_subdags(request.run_id)
        events = [(_event_time(line), "主 DAG", line) for line in lines]
        warnings = []
        if children:
            with ThreadPoolExecutor(max_workers=min(8, len(children))) as pool:
                for child, rows in zip(children, pool.map(read_child, children)):
                    source = f'{child["remote_grpc_target"]} / {child["child_remote_run_id"]}'
                    if rows is None:
                        warnings.append(f"[WARN] [{source}] 子 DAG 日志暂不可用")
                        continue
                    events.extend((_event_time(line), source, line) for line in rows)
                    events = _latest(events, limit)
        output = [f"[{source}] {format_log_event_line(line)}"
                  for _, source, line in _latest(events, limit)]
        return "\n".join(output + warnings).encode()


def _latest(events, limit):
    # Stable ordering for ties, including when two children finish concurrently.
    events.sort(key=lambda item: item[0])
    size = 0
    for index, (_, _, line) in enumerate(reversed(events), start=1):
        size += len(line.encode())
        if index > limit or (index > 1 and size > _MAX_BYTES):
            return events[-(index - 1):]
    return events
