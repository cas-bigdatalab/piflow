"""Application service for process-simulation draft lifecycle."""
from __future__ import annotations

from datetime import date
from typing import Any

from . import simulation_repository as repository
from .editor_converter import CONVERTER_VERSION, EditorConversionError, convert_editor_to_v5
from .run_executor import SimulationRunExecutor, read_simulation_run_log


_run_executor = SimulationRunExecutor()


class RevisionConflict(Exception):
    def __init__(self, current: dict[str, Any]):
        self.current = current
        super().__init__("process simulation has changed; reload the latest revision")


class SimulationNotExecutable(Exception):
    def __init__(self, *, revision: int, status: str, error: Any):
        self.revision = revision
        self.status = status
        self.error = error
        super().__init__("current process simulation revision is not executable")


def initialize_schema() -> None:
    repository.initialize_schema()


def shutdown_run_executor() -> None:
    _run_executor.shutdown()


def create(*, owner_user_id: str, name: str, description: str,
           editor_json: dict[str, Any] | None = None,
           property_config_json: dict[str, Any] | None = None,
           configuration: dict[str, Any] | None = None) -> dict[str, Any]:
    prepared = _prepare_revision(editor_json, property_config_json, configuration=configuration)
    row = repository.create_simulation(
        owner_user_id=owner_user_id,
        name=name,
        description=description,
        **prepared,
    )
    return {**row, **_public_revision(prepared, configuration)}


def get_latest(*, simulation_id: str, owner_user_id: str) -> dict[str, Any] | None:
    row = repository.get_latest_simulation(
        simulation_id=simulation_id,
        owner_user_id=owner_user_id,
    )
    if row is None:
        return None
    legacy = row.pop("configuration_json", {})
    row.pop("revision_name", None)
    row.pop("revision_description", None)
    row["configuration"] = legacy
    row["property_config_json"] = row.pop("property_config_json", {})
    return row


def list_simulations(*, owner_user_id: str, keyword: str | None,
                     page: int, page_size: int) -> dict[str, Any]:
    return repository.list_simulations(
        owner_user_id=owner_user_id,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )


def run_current(*, simulation_id: str, owner_user_id: str) -> dict[str, Any]:
    row = repository.get_latest_simulation(simulation_id=simulation_id, owner_user_id=owner_user_id)
    if row is None:
        raise KeyError("process simulation not found")
    if row.get("conversion_status") != "converted" or not row.get("executable_json"):
        raise SimulationNotExecutable(
            revision=row["current_revision"],
            status=row.get("conversion_status", "pending"),
            error=row.get("conversion_error"),
        )
    context = _run_executor.submit(
        simulation_id=simulation_id,
        revision=row["current_revision"],
        executable_json=row["executable_json"],
    )
    return {
        "run_id": context.run_id,
        "simulation_id": context.simulation_id,
        "revision": context.revision,
        "status": "queued",
    }


def get_run(*, simulation_id: str, run_id: str, owner_user_id: str) -> dict[str, Any] | None:
    return repository.get_simulation_run(
        run_id=run_id, simulation_id=simulation_id, owner_user_id=owner_user_id
    )


def get_run_log(*, simulation_id: str, run_id: str, owner_user_id: str) -> dict[str, Any] | None:
    """Return an owned run's current log, including while it is still running."""
    run = repository.get_simulation_run(
        run_id=run_id, simulation_id=simulation_id, owner_user_id=owner_user_id
    )
    if run is None:
        return None
    log = read_simulation_run_log(run_id)
    return {
        "run_id": run_id,
        "simulation_id": simulation_id,
        "revision": run["revision"],
        "status": run["status"],
        "content": log["content"] if log else "",
        "available": log is not None,
        "truncated": log["truncated"] if log else False,
        "size_bytes": log["size_bytes"] if log else 0,
        "updated_at": log["updated_at"] if log else None,
    }


def list_runs(*, simulation_id: str, owner_user_id: str, limit: int = 20) -> list[dict[str, Any]]:
    return repository.list_simulation_runs(
        simulation_id=simulation_id, owner_user_id=owner_user_id, limit=limit
    )


def list_run_history(*, owner_user_id: str, page: int = 1, page_size: int = 20,
                     keyword: str | None = None, status: str | None = None,
                     simulation_id: str | None = None, from_date: date | None = None,
                     to_date: date | None = None) -> dict[str, Any]:
    return repository.list_run_history(
        owner_user_id=owner_user_id,
        keyword=keyword,
        status=status,
        simulation_id=simulation_id,
        from_date=from_date,
        to_date=to_date,
        page=page,
        page_size=page_size,
    )


def delete(*, simulation_id: str, owner_user_id: str) -> None:
    if not repository.delete_simulation(
        simulation_id=simulation_id,
        owner_user_id=owner_user_id,
    ):
        raise KeyError("process simulation not found")


def delete_run(*, simulation_id: str, run_id: str, owner_user_id: str) -> None:
    if not repository.delete_simulation_run(
        simulation_id=simulation_id,
        run_id=run_id,
        owner_user_id=owner_user_id,
    ):
        raise KeyError("simulation run not found")


def save(*, simulation_id: str, owner_user_id: str, base_revision: int,
         name: str, description: str, editor_json: dict[str, Any] | None = None,
         property_config_json: dict[str, Any] | None = None,
         configuration: dict[str, Any] | None = None) -> dict[str, Any]:
    current = repository.get_latest_simulation(
        simulation_id=simulation_id,
        owner_user_id=owner_user_id,
    )
    if current is None:
        raise KeyError("process simulation not found")
    if current["current_revision"] != base_revision:
        raise RevisionConflict(get_latest(simulation_id=simulation_id, owner_user_id=owner_user_id) or current)

    prepared = _prepare_revision(
        editor_json,
        property_config_json,
        configuration=configuration,
    )
    row = repository.save_simulation(
        simulation_id=simulation_id,
        owner_user_id=owner_user_id,
        base_revision=base_revision,
        name=name,
        description=description,
        **prepared,
    )
    if row is not None:
        return {**row, **_public_revision(prepared, configuration)}
    current = get_latest(simulation_id=simulation_id, owner_user_id=owner_user_id)
    if current is None:
        raise KeyError("process simulation not found")
    raise RevisionConflict(current)


def _prepare_revision(editor_json: dict[str, Any] | None,
                      property_config_json: dict[str, Any] | None, *,
                      configuration: dict[str, Any] | None = None) -> dict[str, Any]:
    legacy = configuration if isinstance(configuration, dict) else {}
    editor = editor_json
    prop_config = property_config_json
    legacy_executable = None

    if editor is None and legacy.get("editor_schema") == "process-simulation-v1":
        flow = legacy.get("flow") if isinstance(legacy.get("flow"), dict) else {}
        editor = {
            "editor_schema": "piflow-process-editor-v3",
            "canvas": {
                "nodes": flow.get("nodes", []),
                "edges": flow.get("edges", []),
                "edgeSeq": flow.get("edgeSeq", len(flow.get("edges", []))),
            },
            "view": {"zoom": 1, "scroll_left": 0, "scroll_top": 0,
                     "selected_id": None, "show_terminal_streams": True},
        }
        prop_config = prop_config or {
            "components": flow.get("components", []),
            "method": flow.get("method", ""),
            **(flow.get("property_configuration") or {}),
            "simulation": {
                "units": flow.get("units", "SI"),
                "solver": flow.get("solver", "默认求解设置"),
                "tol": flow.get("tol", 1e-6),
                "maxIter": flow.get("maxIter", 300),
            },
        }
    elif editor is None and _is_v5(legacy):
        legacy_executable = legacy
        editor = {}
        if prop_config is None:
            package = (legacy.get("property_packages") or [{}])[0].get("configuration", {})
            prop_config = {
                "components": package.get("components", []),
                "method": package.get("method", ""),
                "database": {"version": package.get("database_version", "")},
                "overrides": {},
            }
    elif editor is None:
        editor = {
            "editor_schema": "piflow-process-editor-v3",
            "canvas": {"nodes": [], "edges": [], "edgeSeq": 0},
            "view": {"zoom": 1, "scroll_left": 0, "scroll_top": 0,
                     "selected_id": None, "show_terminal_streams": True},
        }

    if not prop_config and isinstance(legacy.get("components"), list):
        prop_config = {
            **legacy,
            "components": legacy.get("components", []),
            "property_configuration": legacy.get("property_configuration", {}),
        }
    prop_config = prop_config if isinstance(prop_config, dict) else {}

    executable = None
    error = None
    status = "failed"
    if legacy_executable is not None:
        try:
            ChemicalFlowsheetExecutor._validate_top_level(legacy_executable)
            executable = legacy_executable
            status = "converted"
        except Exception as exc:
            error = {"code": "invalid_v5_definition", "message": str(exc), "path": "configuration"}
    else:
        try:
            executable = convert_editor_to_v5(editor, prop_config)
            status = "converted"
        except EditorConversionError as exc:
            error = exc.as_dict()
        except Exception as exc:  # Preserve the draft even if an unexpected converter failure occurs.
            error = {"code": "conversion_error", "message": str(exc), "path": ""}

    return {
        "editor_json": editor,
        "property_config_json": prop_config,
        "executable_json": executable,
        "conversion_status": status,
        "conversion_error": error,
        "converter_version": CONVERTER_VERSION,
        "legacy_configuration": legacy,
    }


def _public_revision(prepared: dict[str, Any], legacy: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "editor_json": prepared["editor_json"],
        "property_config_json": prepared["property_config_json"],
        "executable_json": prepared["executable_json"],
        "conversion_status": prepared["conversion_status"],
        "conversion_error": prepared["conversion_error"],
        "converter_version": prepared["converter_version"],
        "configuration": legacy or {},
    }


def _is_v5(value: dict[str, Any]) -> bool:
    return value.get("schema_version") == 5 and value.get("kind") == "flowsheet_definition"


__all__ = [
    "RevisionConflict",
    "SimulationNotExecutable",
    "create",
    "get_latest",
    "initialize_schema",
    "shutdown_run_executor",
    "list_simulations",
    "list_run_history",
    "save",
    "run_current",
    "get_run",
    "list_runs",
    "delete",
    "delete_run",
]
