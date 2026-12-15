from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from runtime.piflow_adapter import submit_frontend_dag

from .config import ChemicalConfig
from .dag_scheduler import schedule_chemical_dag
from .service import ChemicalService
from .resource_listener import ChemicalResourceTrackingListener
from .node_api import get_chemical_service


def _default_config_path() -> Path:
    env_path = os.getenv("CHEMICAL_CONFIG_PATH", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    package_dir = Path(__file__).resolve().parent
    configured = package_dir / "config.yaml"
    return configured if configured.exists() else package_dir / "config.example.yaml"


def submit_chemical_dag(
    definition_json: dict[str, Any],
    *,
    run_type: str = "SINGLE",
    config: ChemicalConfig | None = None,
    config_path: str | Path | None = None,
    workspace_root: str | Path | None = None,
    user_id: str | None = None,
    python_home: str | None = None,
) -> Any:
    """Schedule and submit a DAG using database-owned node software metadata.

    ``config`` is retained for compatibility, but its node software list is
    deliberately ignored. The database is the only source of truth for
    software availability; the optional config can only provide the main-node
    connection settings.
    """
    service = (
        get_chemical_service()
        if config_path is None
        else ChemicalService(config_path or _default_config_path())
    )
    database_config = service.get_effective_config()
    if config is not None:
        chemical_config = ChemicalConfig(
            main_node=config.main_node,
            nodes=database_config.nodes,
        )
    else:
        chemical_config = database_config
    flow_name = str(
        definition_json.get("flow_name")
        or definition_json.get("name")
        or definition_json.get("dag_name")
        or ""
    )
    plan = schedule_chemical_dag(
        definition_json,
        config=chemical_config,
        main_capacity_checker=service.has_available_software_bindings,
    )
    # Keep the submitted operators intact even when execution uses wrapper stops.
    targets = {decision.node_id: decision.execution_target or None for decision in plan.decisions}
    snapshot = {
        **definition_json,
        "nodes": [
            {**node, "execution_server": targets[str(node.get("node_id", ""))]}
            if isinstance(node, dict) else node
            for node in definition_json.get("nodes", [])
        ],
    }
    runtime_metadata = {
        decision.node_id: {
            "node_id": decision.node_id,
            "resource_node_name": decision.resource_node_name,
            "required_software": decision.required_software,
            "resource_bindings": decision.resource_bindings,
            "resource_requirements": tuple(
                {
                    "node_name": node_name,
                    "software_key": software_key,
                }
                for node_name, software_key in decision.resource_bindings
            ),
            "candidate_nodes": decision.candidate_nodes,
            "execution_node_name": decision.execution_node_name,
            "transformed": decision.transformed,
            "flow_name": flow_name,
            "user_id": user_id or "",
        }
        for decision in plan.decisions
        if decision.required_software
    }

    return submit_frontend_dag(
        definition_json=plan.dag_definition,
        snapshot_definition=snapshot,
        run_type=run_type,
        workspace_root=workspace_root,
        user_id=user_id,
        python_home=python_home,
        additional_listeners=[ChemicalResourceTrackingListener()],
        stop_runtime_metadata=runtime_metadata,
    )
