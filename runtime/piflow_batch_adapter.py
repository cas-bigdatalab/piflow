from __future__ import annotations

import copy
import json
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable

from repositories.piflow_batch_store import (
    create_batch,
    get_definition_for_batch,
    update_batch,
    update_batch_item,
)
from runtime.piflow_adapter import submit_frontend_dag
from runtime.workspace_manager import WorkspaceManager


DEFAULT_MAX_PARALLEL = 5
DEFAULT_RETRY_COUNT = 1
DEFAULT_OUTPUT_DIR = "batch_outputs"


def _get_node_skill_name(node: dict[str, Any]) -> str:
    nested_skill = node.get("skill")
    if isinstance(nested_skill, dict):
        return str(nested_skill.get("skill_name") or "").strip()
    return str(node.get("skill_name") or "").strip()


def _find_single_stop(definition_json: dict[str, Any], skill_name: str) -> dict[str, Any]:
    nodes = [
        node
        for node in definition_json.get("nodes", [])
        if isinstance(node, dict) and _get_node_skill_name(node) == skill_name
    ]
    if len(nodes) != 1:
        raise ValueError(
            f"batch pipeline must contain exactly one {skill_name}, found {len(nodes)}"
        )
    return nodes[0]


def _find_stops(definition_json: dict[str, Any], skill_name: str) -> list[dict[str, Any]]:
    return [
        node
        for node in definition_json.get("nodes", [])
        if isinstance(node, dict) and _get_node_skill_name(node) == skill_name
    ]


def _set_node_input_param(node: dict[str, Any], param_name: str, value: Any) -> None:
    params = node.get("params")
    if isinstance(params, dict):
        params[param_name] = value
        return

    input_params = node.get("input_params")
    if isinstance(input_params, list):
        for param in input_params:
            if isinstance(param, dict) and param.get("param_name") == param_name:
                param["param_value"] = value
                param["value_mode"] = "manual"
                return

    node.setdefault("params", {})[param_name] = value


def _get_node_input_param(node: dict[str, Any], param_name: str) -> Any:
    params = node.get("params")
    if isinstance(params, dict) and param_name in params:
        return params[param_name]

    input_params = node.get("input_params")
    if isinstance(input_params, list):
        for param in input_params:
            if isinstance(param, dict) and param.get("param_name") == param_name:
                return param.get("param_value")
    return None


def _sink_output_names(sink_stops: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    used: set[str] = set()
    for index, sink_stop in enumerate(sink_stops, start=1):
        raw_path = str(_get_node_input_param(sink_stop, "path") or "").strip()
        name = Path(raw_path).name if raw_path else f"sink_{index}.output"
        if not name or name in {".", ".."}:
            name = f"sink_{index}.output"
        candidate = name
        suffix = 2
        while candidate in used:
            path = Path(name)
            candidate = f"{path.stem}_{suffix}{path.suffix}"
            suffix += 1
        used.add(candidate)
        names.append(candidate)
    return names


def _build_item_definition(
    definition_json: dict[str, Any],
    *,
    source_path: str,
    output_paths: list[str],
) -> dict[str, Any]:
    item_definition = copy.deepcopy(definition_json)
    source_stop = _find_single_stop(item_definition, "source_stop")
    sink_stops = _find_stops(item_definition, "sink_stop")
    if not sink_stops:
        raise ValueError("batch pipeline must contain at least one sink_stop, found 0")
    if len(sink_stops) != len(output_paths):
        raise ValueError(
            "batch output path count does not match sink_stop count: "
            f"{len(output_paths)} != {len(sink_stops)}"
        )

    _set_node_input_param(source_stop, "file_path", source_path)
    for sink_stop, output_path in zip(sink_stops, output_paths):
        _set_node_input_param(sink_stop, "path", output_path)
        _set_node_input_param(sink_stop, "overwrite", True)
    return item_definition


def _run_one_item(
    definition_json: dict[str, Any],
    *,
    batch_id: str,
    item_index: int,
    input_virtual_path: str,
    output_paths: list[Path],
    output_virtual_paths: list[str],
    user_id: str,
    workspace_root: Path,
    python_home: str | None,
    retry_count: int,
    dag_submitter: Callable[..., Any],
) -> None:
    for attempt in range(retry_count + 1):
        attempts = attempt + 1
        update_batch_item(
            batch_id,
            item_index,
            status="RUNNING",
            attempts=attempts,
            error_message=None,
        )
        try:
            for output_path in output_paths:
                output_path.parent.mkdir(parents=True, exist_ok=True)
            process = dag_submitter(
                _build_item_definition(
                    definition_json,
                    source_path=input_virtual_path,
                    output_paths=output_virtual_paths,
                ),
                run_type="BATCH",
                workspace_root=workspace_root,
                user_id=user_id,
                python_home=python_home,
            )
            process_id = str(process.pid())
            update_batch_item(batch_id, item_index, process_id=process_id)
            process.await_termination()
            update_batch_item(batch_id, item_index, status="COMPLETED")
            return
        except Exception as exc:
            if attempt == retry_count:
                update_batch_item(
                    batch_id,
                    item_index,
                    status="FAILED",
                    attempts=attempts,
                    error_message=str(exc),
                )
                return


def submit_batch_frontend_dag(
    definition_id: str,
    *,
    input_dir: list[str] | tuple[str, ...],
    user_id: str,
    max_parallel: int = DEFAULT_MAX_PARALLEL,
    retry_count: int = DEFAULT_RETRY_COUNT,
    stop_on_failure: bool = False,
    output_dir: str | Path | None = None,
    workspace_root: str | Path | None = None,
    python_home: str | None = None,
    dag_submitter: Callable[..., Any] = submit_frontend_dag,
) -> dict[str, Any]:
    """Create a persisted batch and return before background execution starts."""
    if max_parallel < 1:
        raise ValueError("max_parallel must be at least 1")
    if retry_count < 0:
        raise ValueError("retry_count must be non-negative")

    workspace = WorkspaceManager()
    if workspace_root is not None:
        # Keep the same workspace-root behavior as the single-run adapter.
        workspace = WorkspaceManager()
        resolved_workspace_root = Path(workspace_root).expanduser().resolve()
    else:
        resolved_workspace_root = Path(workspace.root).resolve()

    workspace.ensure_user_workspace(user_id)
    definition = get_definition_for_batch(
        definition_id=definition_id,
        user_id=user_id,
    )
    if definition is None:
        raise ValueError("definition not found or does not belong to user")
    definition_json = definition["definition_json"]
    _find_single_stop(definition_json, "source_stop")
    sink_stops = _find_stops(definition_json, "sink_stop")
    if not sink_stops:
        raise ValueError("batch pipeline must contain at least one sink_stop, found 0")
    sink_output_names = _sink_output_names(sink_stops)

    if not isinstance(input_dir, (list, tuple)) or not input_dir:
        raise ValueError("input_dir must contain at least one user-workspace file path")

    input_files: list[tuple[str, Path]] = []
    for raw_input_path in input_dir:
        if not isinstance(raw_input_path, str) or not raw_input_path.strip():
            raise ValueError("each input_dir item must be a non-empty user-workspace path")
        input_virtual_path = workspace.to_user_virtual_path(user_id, raw_input_path)
        input_path = workspace.resolve_user_virtual_path(user_id, input_virtual_path)
        if not input_path.is_file():
            raise ValueError(f"input file not found or is not a file: {input_virtual_path}")
        input_files.append((input_virtual_path, input_path))

    batch_id = f"batch_{uuid.uuid4().hex}"
    output_relative_dir = (
        str(output_dir).strip() if output_dir is not None else DEFAULT_OUTPUT_DIR
    )
    if not output_relative_dir:
        raise ValueError("output_dir must be a non-empty user-workspace directory")
    output_virtual_dir = workspace.to_user_virtual_path(user_id, output_relative_dir)
    output_root = workspace.resolve_user_virtual_path(user_id, output_virtual_dir)
    if output_root.exists() and not output_root.is_dir():
        raise ValueError(f"output_dir is not a directory: {output_virtual_dir}")
    output_base = workspace.resolve_user_virtual_path(
        user_id,
        f"{output_virtual_dir.rstrip('/')}/{batch_id}",
    )
    output_base.mkdir(parents=True, exist_ok=True)

    item_specs = []
    for index, (input_virtual_path, file_path) in enumerate(input_files, start=1):
        if len(sink_stops) == 1:
            filesystem_output_paths = [output_base / f"{index:04d}_{file_path.name}"]
        else:
            item_output_dir = output_base / f"{index:04d}_{file_path.name}"
            filesystem_output_paths = [
                item_output_dir / sink_name for sink_name in sink_output_names
            ]
        output_virtual_paths = [
            workspace.to_user_virtual_path(
                user_id,
                str(output_path.relative_to(workspace.get_user_root(user_id))),
            )
            for output_path in filesystem_output_paths
        ]
        item_specs.append({
            "item_index": index,
            "input_name": file_path.name,
            "input_path": input_virtual_path,
            "output_path": output_virtual_paths[0],
            "output_paths": json.dumps(output_virtual_paths, ensure_ascii=False),
            "_filesystem_input": file_path,
            "_filesystem_outputs": filesystem_output_paths,
        })

    create_batch(
        batch_id=batch_id,
        user_id=user_id,
        dag_task_id=definition["dag_task_id"],
        definition_id=definition_id,
        # The existing column is TEXT. Store the selected virtual paths as
        # JSON so the persisted batch reflects the new list contract.
        input_dir=json.dumps(
            [input_virtual_path for input_virtual_path, _ in input_files],
            ensure_ascii=False,
        ),
        output_dir=output_virtual_dir,
        max_parallel=max_parallel,
        retry_count=retry_count,
        stop_on_failure=stop_on_failure,
        items=item_specs,
    )

    executor = ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix=f"piflow-batch-{batch_id}",
    )
    executor.submit(
        _execute_batch,
        batch_id,
        definition_json,
        item_specs,
        user_id=user_id,
        workspace_root=resolved_workspace_root,
        python_home=python_home,
        max_parallel=max_parallel,
        retry_count=retry_count,
        stop_on_failure=stop_on_failure,
        dag_submitter=dag_submitter,
    )
    executor.shutdown(wait=False)

    return {
        "batch_id": batch_id,
        "total": len(input_files),
        "status": "PENDING",
    }


def _execute_batch(
    batch_id: str,
    definition_json: dict[str, Any],
    item_specs: list[dict[str, Any]],
    *,
    user_id: str,
    workspace_root: Path,
    python_home: str | None,
    max_parallel: int,
    retry_count: int,
    stop_on_failure: bool,
    dag_submitter: Callable[..., Any],
) -> None:
    update_batch(batch_id, status="RUNNING")
    next_index = 0
    stopped = False
    pending = set()

    def submit_item(executor: ThreadPoolExecutor, spec: dict[str, Any]):
        return executor.submit(
            _run_one_item,
            definition_json,
            batch_id=batch_id,
            item_index=spec["item_index"],
            input_virtual_path=spec["input_path"],
            output_paths=spec["_filesystem_outputs"],
            output_virtual_paths=json.loads(spec["output_paths"]),
            user_id=user_id,
            workspace_root=workspace_root,
            python_home=python_home,
            retry_count=retry_count,
            dag_submitter=dag_submitter,
        )

    try:
        with ThreadPoolExecutor(max_workers=max_parallel) as executor:
            while next_index < len(item_specs) and len(pending) < max_parallel:
                pending.add(submit_item(executor, item_specs[next_index]))
                next_index += 1
                update_batch(batch_id, submitted_count=next_index)

            while pending:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    future.result()
                if stop_on_failure:
                    # The database is authoritative for whether a completed item failed.
                    from repositories.piflow_batch_store import get_batch
                    current = get_batch(batch_id, user_id)
                    stopped = any(item["status"] == "FAILED" for item in current["items"])
                if stopped:
                    remaining = len(item_specs) - next_index
                    for spec in item_specs[next_index:]:
                        update_batch_item(
                            batch_id,
                            spec["item_index"],
                            status="SKIPPED",
                        )
                    update_batch(
                        batch_id,
                        skipped_count=remaining,
                        status="STOPPED",
                    )
                    break
                while next_index < len(item_specs) and len(pending) < max_parallel:
                    pending.add(submit_item(executor, item_specs[next_index]))
                    next_index += 1
                    update_batch(batch_id, submitted_count=next_index)

        current = get_batch(batch_id, user_id)
        if current is None:
            raise RuntimeError(f"batch not found: {batch_id}")
        completed = sum(item["status"] == "COMPLETED" for item in current["items"])
        failed = sum(item["status"] == "FAILED" for item in current["items"])
        skipped = sum(item["status"] == "SKIPPED" for item in current["items"])
        status = "COMPLETED" if failed == 0 and skipped == 0 else "PARTIAL_FAILED"
        if stopped:
            status = "STOPPED"
        update_batch(
            batch_id,
            completed_count=completed,
            failed_count=failed,
            skipped_count=skipped,
            status=status,
        )
    except Exception as exc:
        update_batch(batch_id, status="FAILED", error_message=str(exc))
