from __future__ import annotations

import logging
import re
import uuid
import zipfile
from collections import deque
from pathlib import Path
from typing import Any

from piflow_engine.cn.piflow.runtime.logging.event_formatter import format_log_event_line as _format_log_event_line

from services.dag_panel_service import get_panel_dag_json
from runtime.dag_manager import get_dag_task
from chemical import submit_chemical_dag
from runtime.piflow_adapter import stop_registered_process
from runtime.piflow_run_query import (
    get_piflow_stop_log_paths_by_job_id,
    get_piflow_stop_output_path_by_job_id,
    get_piflow_run_output_files,
    get_piflow_flow_log_path,
    get_piflow_execution_type,
    get_piflow_run_detail,
    get_piflow_run_definition_snapshot,
    get_piflow_run_progress,
    get_piflow_process_status_counts,
    list_piflow_processes,
    list_piflow_runs_by_task_id,
)
from runtime.workspace_manager import WorkspaceManager


def get_dag_task_identity_by_process_id(
    *,
    process_id: str,
) -> dict[str, Any] | None:
    result = get_piflow_run_progress(process_id)
    if result is None:
        return None

    flow_uuid = result.get("flow_uuid") or result.get("dag_task_id")
    return {
        **result,
        "process_id": process_id,
        "dag_task_id": flow_uuid,
        "flow_uuid": flow_uuid,
    }


def is_dag_task_owned_by_user(
    *,
    dag_task_id: str,
    user_id: str,
) -> bool:
    if not dag_task_id or not user_id:
        return False

    dag_task = get_dag_task(dag_task_id)
    if dag_task is None:
        return False

    return dag_task.create_user_id == user_id


def get_dag_execution_type(*, process_id: str, user_id: str) -> dict[str, Any] | None:
    run = get_piflow_execution_type(process_id)
    if run is None:
        return None
    if not is_dag_task_owned_by_user(dag_task_id=run["dag_task_id"], user_id=user_id):
        raise PermissionError("no permission to access this dag run")
    return {"process_id": run["process_id"], "is_cross_domain": run["is_cross_domain"]}


def get_stop_log_paths_by_job_id(
    *,
    job_id: str,
) -> dict[str, Any] | None:
    result = get_piflow_stop_log_paths_by_job_id(job_id)
    if result is None:
        return None

    workspace = WorkspaceManager()

    def _to_workspace_relative(raw_path: str | None) -> str | None:
        if not raw_path:
            return None
        return workspace.to_workspace_relative_path(raw_path)

    return {
        "process_id": result.get("process_id"),
        "dag_task_id": result.get("dag_task_id"),
        "flow_uuid": result.get("flow_uuid"),
        "job_id": result.get("job_id"),
        "stop_name": result.get("stop_name"),
        "log_path": _to_workspace_relative(result.get("log_path")),
        "stdout_log_path": _to_workspace_relative(result.get("stdout_log_path")),
        "stderr_log_path": _to_workspace_relative(result.get("stderr_log_path")),
    }


def get_stop_output_path_by_job_id(
    *,
    job_id: str,
) -> dict[str, Any] | None:
    result = get_piflow_stop_output_path_by_job_id(job_id)
    if result is None:
        return None

    raw_path = result.get("final_output_path")
    workspace = WorkspaceManager()
    output_path = None
    exists = False
    if raw_path:
        output_path = _to_user_relative_output_path(str(raw_path))
        try:
            exists = workspace.resolve_virtual_path(str(raw_path)).is_file()
        except (OSError, ValueError):
            exists = False

    return {
        "process_id": result.get("process_id"),
        "dag_task_id": result.get("dag_task_id"),
        "flow_uuid": result.get("flow_uuid"),
        "job_id": result.get("job_id"),
        "stop_name": result.get("stop_name"),
        "final_output_path": output_path,
        "file_name": Path(str(raw_path)).name if raw_path else None,
        "exists": exists,
    }


def get_stop_log_content_by_job_id(
    *,
    job_id: str,
    log_type: str,
    max_lines: int = 2000,
) -> dict[str, Any] | None:
    result = get_piflow_stop_log_paths_by_job_id(job_id)
    if result is None:
        return None

    path_fields = {
        "business": ("log_path", "stop.log"),
        "stdout": ("stdout_log_path", "stdout.log"),
        "stderr": ("stderr_log_path", "stderr.log"),
    }
    path_field, file_name = path_fields.get(log_type, ("", ""))
    if not path_field:
        raise ValueError(f"unsupported stop log type: {log_type}")

    raw_path = result.get(path_field)
    if not raw_path:
        raise ValueError(f"{file_name} not found for job: {job_id}")

    workspace = WorkspaceManager()
    try:
        log_path = workspace.resolve_virtual_path(str(raw_path))
    except (OSError, ValueError) as exc:
        raise ValueError(f"log path escapes workspace: {raw_path}") from exc

    if not log_path.is_file():
        raise ValueError(f"{file_name} not found for job: {job_id}")

    content, line_count = _read_log_tail(
        log_path=log_path,
        file_name=file_name,
        max_lines=max_lines,
        error_context=f"job: {job_id}",
        format_events=log_type == "business",
    )

    return {
        "process_id": result.get("process_id"),
        "dag_task_id": result.get("dag_task_id"),
        "flow_uuid": result.get("flow_uuid"),
        "job_id": result.get("job_id"),
        "stop_name": result.get("stop_name"),
        "file_name": file_name,
        "content": content,
        "line_count": line_count,
    }


def get_dag_run_log_content(
    *,
    process_id: str,
    max_lines: int = 2000,
) -> dict[str, Any] | None:
    result = get_piflow_flow_log_path(process_id)
    if result is None:
        return None

    raw_path = result.get("log_path")
    if not raw_path:
        raise ValueError(f"piflow flow log not found for process: {process_id}")

    workspace = WorkspaceManager()
    try:
        log_path = workspace.resolve_virtual_path(str(raw_path))
    except (OSError, ValueError) as exc:
        raise ValueError(f"log path escapes workspace: {raw_path}") from exc

    if not log_path.is_file():
        raise ValueError(f"piflow flow log not found for process: {process_id}")

    content, line_count = _read_log_tail(
        log_path=log_path,
        file_name="flow.log",
        max_lines=max_lines,
        error_context=f"process: {process_id}",
        format_events=True,
    )
    return {
        "process_id": result.get("process_id"),
        "dag_task_id": result.get("flow_uuid"),
        "flow_uuid": result.get("flow_uuid"),
        "flow_name": result.get("flow_name"),
        "file_name": "flow.log",
        "content": content,
        "line_count": line_count,
    }


def _read_log_tail(
    *,
    log_path: Path,
    file_name: str,
    max_lines: int,
    error_context: str,
    format_events: bool = False,
) -> tuple[str, int]:
    try:
        tail_lines: deque[str] = deque(maxlen=max_lines)
        with log_path.open("r", encoding="utf-8", errors="replace") as log_file:
            for line in log_file:
                tail_lines.append(line.rstrip("\r\n"))
    except OSError as exc:
        raise ValueError(f"failed to read {file_name} for {error_context}") from exc
    lines = list(tail_lines)
    if format_events:
        lines = [_format_log_event_line(line) for line in lines]
    return "\n".join(lines), len(lines)


def _to_user_relative_output_path(raw_path: str | None) -> str | None:
    if not raw_path:
        return raw_path

    try:
        resolved = Path(str(raw_path)).expanduser().resolve()
    except OSError:
        return raw_path

    workspace = WorkspaceManager()
    users_root = (workspace.root / "users").resolve()
    try:
        relative = resolved.relative_to(users_root)
    except ValueError:
        return raw_path

    parts = relative.parts
    if len(parts) < 2:
        return raw_path
    return "/" + "/".join(parts[1:])


def run_dag_task(
    *,
    create_user_id: str,
    dag_task_id: str,
    workspace_root: str | None = None,
    python_home: str | None = None,
) -> dict[str, Any]:
    definition_json = get_panel_dag_json(
        create_user_id=create_user_id,
        dag_task_id=dag_task_id,
    )
    if definition_json is None:
        raise ValueError(f"dag definition not found: {dag_task_id}")

    from runtime.remote_dag_scheduler import _is_remote_source

    submit_options = {
        "run_type": "SINGLE",
        "workspace_root": workspace_root,
        "user_id": create_user_id,
        "python_home": python_home,
    }
    if any(_is_remote_source(node) for node in definition_json.get("nodes", [])):
        from infra.config_loader import get_local_piflow_target
        from runtime.distributed_dag_submitter import submit_cross_domain_dag

        result = submit_cross_domain_dag(
            definition_json,
            remote_grpc_target=get_local_piflow_target(),
            workspace_root=workspace_root,
            user_id=create_user_id,
            python_home=python_home,
        )
        return {
            "dag_task_id": dag_task_id,
            "process_id": result.process_id,
            "status": result.status,
        }

    # Route using the configured node list. Database-backed software inventory
    # is only consulted when chemical mode is actually selected.
    from chemical.piflow_adapter import _default_config_path
    from chemical.config import load_chemical_config
    from runtime.piflow_adapter import submit_frontend_dag

    config = load_chemical_config(_default_config_path())
    main_address = f"{config.main_node.ip}:{config.main_node.port}"
    is_single_main_node = (
        len(config.nodes) == 1
        and f"{config.nodes[0].ip}:{config.nodes[0].port}" == main_address
    )
    if is_single_main_node:
        process = submit_frontend_dag(definition_json=definition_json, **submit_options)
    else:
        process = submit_chemical_dag(definition_json=definition_json, **submit_options)

    return {
        "dag_task_id": dag_task_id,
        "process_id": process.pid(),
        "status": "SUBMITTED",
    }


def get_dag_run_detail(
    *,
    process_id: str,
) -> dict[str, Any]:
    result = get_piflow_run_detail(process_id)
    if result is None:
        raise ValueError(f"piflow run not found: {process_id}")
    return result


def get_cross_domain_definition_snapshot(*, process_id: str) -> dict[str, Any] | None:
    from runtime.cross_domain_run_store import get_cross_domain_run

    run = get_cross_domain_run(process_id)
    if not run or run.get("logical_definition_json") is None:
        return None
    return {
        "process_id": process_id,
        "dag_task_id": run["dag_task_id"],
        "flow_uuid": run["dag_task_id"],
        "is_cross_domain": True,
        "definition_json": run["logical_definition_json"],
    }


def _execution_server_names() -> dict[str, str]:
    from infra.config_loader import get_cross_domain_nodes

    try:
        return {
            node.remote_grpc_target.strip(): node.node_name.strip()
            for node in get_cross_domain_nodes()
            if node.remote_grpc_target.strip()
        }
    except Exception:
        logging.getLogger(__name__).warning("Failed to load cross-domain node names", exc_info=True)
        return {}


def get_cross_domain_run_status(*, process_id: str) -> dict[str, Any] | None:
    """Read logical stop statuses through the registered primary execution node."""
    from runtime.cross_domain_run_store import get_cross_domain_run

    run = get_cross_domain_run(process_id)
    if run is None:
        return None

    from piflow_engine.cn.piflow.remote.client import RemoteExecutionClient

    client = RemoteExecutionClient(str(run["main_execution_server"]))
    try:
        response = client.get_run_status_detail(process_id)
    finally:
        client.close()

    definition = run.get("logical_definition_json") or {}
    nodes = [node for node in definition.get("nodes", []) if isinstance(node, dict)]
    node_by_id = {
        str(node["node_id"]): node for node in nodes if node.get("node_id")
    }
    server_names = _execution_server_names()
    stop_by_id = {str(stop.stop_uuid): stop for stop in response.stops if stop.stop_uuid}
    stops = []
    for stop_uuid, node in node_by_id.items():
        stop = stop_by_id.get(stop_uuid)
        if stop is None:
            continue
        stops.append({
            "job_id": str(stop.job_id),
            "stop_name": str(node.get("node_name") or node.get("name") or stop_uuid),
            "stop_uuid": stop_uuid,
            "status": str(stop.status),
            "progress": round(float(stop.progress) * 100),
            "error_message": str(stop.error_message),
            "started_at": str(stop.started_at) or None,
            "finished_at": str(stop.finished_at) or None,
            "execution_server": str(stop.execution_server),
            "execution_server_name": server_names.get(str(stop.execution_server).strip(), ""),
        })

    task = definition.get("task") or {}
    status = str(response.status)
    return {
        "process_id": process_id,
        "dag_task_id": str(run.get("dag_task_id") or task.get("dag_task_id") or ""),
        "flow_uuid": str(run.get("dag_task_id") or task.get("dag_task_id") or "") or None,
        "flow_name": str(task.get("dag_task_name") or task.get("dag_name") or task.get("name") or "跨域流水线"),
        "status": status,
        "progress": float(response.progress),
        "total_stop_count": len(node_by_id),
        "success_stop_count": sum(s["status"] == "SUCCESS" for s in stops),
        "failed_stop_count": sum(s["status"] == "FAILED" for s in stops),
        "skipped_stop_count": sum(s["status"] == "SKIPPED" for s in stops),
        "error_message": str(response.message),
        "stops": stops,
        "final_output_paths": [],
    }


def get_dag_run_definition_snapshot(
    *,
    process_id: str,
) -> dict[str, Any]:
    result = get_piflow_run_definition_snapshot(process_id)
    if result is None:
        raise ValueError(f"definition snapshot not found for piflow run: {process_id}")
    return result


def create_dag_run_output_archive(
    *,
    process_id: str,
) -> tuple[Path, str]:
    """Package only the final_output_path of each stop in a run."""
    workspace = WorkspaceManager()
    output_rows = get_piflow_run_output_files(process_id)
    if not output_rows:
        raise ValueError(f"no final output files found for piflow run: {process_id}")

    downloads_dir = (workspace.temp / "downloads").resolve()
    downloads_dir.mkdir(parents=True, exist_ok=True)
    archive_id = uuid.uuid4().hex
    archive_path = downloads_dir / f"{archive_id}.zip"
    workspace_root = workspace.root.resolve()
    used_names: set[str] = set()
    files: list[tuple[Path, str]] = []

    for row in output_rows:
        raw_path = str(row.get("final_output_path") or "").strip()
        if not raw_path:
            continue
        try:
            source = workspace.resolve_virtual_path(raw_path)
            source.relative_to(workspace_root)
        except (OSError, ValueError) as exc:
            raise ValueError(f"output path escapes workspace: {raw_path}") from exc
        if not source.is_file():
            continue

        stop_name = _safe_archive_name(row.get("stop_name"), fallback="stop")
        job_id = _safe_archive_name(row.get("job_id"), fallback="job")
        base_name = f"{stop_name}/{source.name}"
        archive_name = base_name
        if archive_name in used_names:
            archive_name = f"{stop_name}/{job_id}_{source.name}"
        suffix = 2
        while archive_name in used_names:
            archive_name = f"{stop_name}/{job_id}_{suffix}_{source.name}"
            suffix += 1
        used_names.add(archive_name)
        files.append((source, archive_name))

    if not files:
        raise ValueError(f"no existing final output files found for piflow run: {process_id}")

    try:
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for source, archive_name in files:
                archive.write(source, arcname=archive_name)
    except Exception:
        archive_path.unlink(missing_ok=True)
        raise

    return archive_path, f"{process_id}_outputs.zip"


def _safe_archive_name(value: Any, *, fallback: str) -> str:
    name = re.sub(r"[^\w.-]+", "_", str(value or "").strip(), flags=re.UNICODE)
    return name.strip("._") or fallback


def get_dag_run_progress(
    *,
    process_id: str,
) -> dict[str, Any]:
    result = get_piflow_run_progress(process_id)
    if result is None:
        raise ValueError(f"piflow run not found: {process_id}")
    return result


def get_dag_run_executions(
    *,
    dag_task_id: str,
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
) -> dict[str, Any]:
    if page < 1:
        raise ValueError("page must be >= 1")
    if page_size < 1:
        raise ValueError("page_size must be >= 1")
    return list_piflow_runs_by_task_id(
        dag_task_id,
        page=page,
        page_size=page_size,
        status=status,
    )


def get_dag_runtime_processes(
    *,
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
    run_type: str | None = None,
    dag_task_id: str | None = None,
    running_only: bool | None = None,
    keyword: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    if page < 1:
        raise ValueError("page must be >= 1")
    if page_size < 1:
        raise ValueError("page_size must be >= 1")
    return list_piflow_processes(
        page=page,
        page_size=page_size,
        status=status,
        run_type=run_type,
        dag_task_id=dag_task_id,
        running_only=running_only,
        keyword=keyword,
        user_id=user_id,
    )


def get_dag_runtime_process_status_counts(
    *,
    dag_task_id: str | None = None,
    keyword: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    return get_piflow_process_status_counts(
        dag_task_id=dag_task_id,
        keyword=keyword,
        user_id=user_id,
    )


def stop_dag_run(
    *,
    process_id: str,
    run_progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    run = run_progress or get_piflow_run_progress(process_id)
    if run is None:
        raise ValueError(f"piflow run not found: {process_id}")

    if run.get("finished_at") is not None:
        return {
            "process_id": process_id,
            "status": run.get("status"),
            "message": "process already finished",
        }

    stopped = stop_registered_process(process_id)
    if not stopped:
        raise ValueError(f"running process not found in local registry: {process_id}")

    return {
        "process_id": process_id,
        "status": "CANCELLED",
        "message": "stop requested",
    }


def get_cross_domain_log_content(*, process_id: str, user_id: str, log_type: str,
                                 stop_uuid: str | None = None, job_id: str | None = None) -> bytes:
    from contextlib import closing
    from runtime.cross_domain_run_store import get_cross_domain_log_route
    from piflow_engine.cn.piflow.remote.client import RemoteExecutionClient

    route = get_cross_domain_log_route(process_id, stop_uuid)
    if not route:
        raise LookupError("cross-domain run or stop not found")
    if not is_dag_task_owned_by_user(dag_task_id=route["dag_task_id"], user_id=user_id):
        raise PermissionError("no permission to access this dag run log")

    with closing(RemoteExecutionClient(route["main_execution_server"])) as client:
        if log_type == "flow":
            return client.get_run_log(process_id)
        return client.get_job_log(process_id, stop_uuid=stop_uuid, job_id=job_id, log_type=log_type)


def get_cross_domain_output_client(*, process_id: str, user_id: str):
    """Authorize against the control plane before contacting the primary."""
    from runtime.cross_domain_run_store import get_cross_domain_run
    from piflow_engine.cn.piflow.remote.client import RemoteExecutionClient

    run = get_cross_domain_run(process_id)
    if not run:
        raise LookupError("cross-domain run not found")
    if not is_dag_task_owned_by_user(dag_task_id=run["dag_task_id"], user_id=user_id):
        raise PermissionError("no permission to access this dag run")
    return RemoteExecutionClient(run["main_execution_server"])
