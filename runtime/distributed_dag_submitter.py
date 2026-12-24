from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runtime.remote_dag_scheduler import (
    RemoteNodeResource,
    _is_corpus_source,
    _read_corpus_dataset_source_resource,
    _read_dataset_id,
    _read_remote_grpc_target,
    schedule_frontend_dag,
)


@dataclass(frozen=True)
class CrossDomainSubmitResult:
    process_id: str
    status: str
    remote_grpc_target: str
    dag_definition: dict[str, Any]
    logical_dag_definition: dict[str, Any]


def create_remote_execution_client(remote_grpc_target: str):
    from piflow_engine.cn.piflow.remote.client import RemoteExecutionClient

    return RemoteExecutionClient(remote_grpc_target)


def submit_cross_domain_dag(
    definition_json: dict[str, Any],
    *,
    remote_grpc_target: str | None = None,
    random_seed: int | None = None,
    workspace_root: str | Path | None = None,
    user_id: str | None = None,
    python_home: str | None = None,
) -> CrossDomainSubmitResult:
    remote_target = str(remote_grpc_target or "").strip()
    if remote_grpc_target is not None and not remote_target:
        raise ValueError("remote_grpc_target must not be empty")

    resource_resolver = _build_remote_resource_resolver()
    plan = schedule_frontend_dag(
        definition_json,
        remote_grpc_target=remote_target if remote_grpc_target is not None else None,
        random_seed=random_seed,
        resource_resolver=resource_resolver,
    )

    remote_target = plan.remote_grpc_target.strip()
    if not remote_target:
        raise ValueError("scheduler returned an empty remote_grpc_target")

    client = create_remote_execution_client(remote_target)
    try:
        response = client.submit_remote_root_dag(
            json.dumps(plan.physical_dag_definition, ensure_ascii=False),
            snapshot_definition_json=json.dumps(
                plan.logical_dag_definition, ensure_ascii=False
            ),
        )
    finally:
        client.close()

    from runtime.cross_domain_run_store import register_cross_domain_run

    register_cross_domain_run(
        remote_run_id=str(response.run_id),
        dag_task_id=str((definition_json.get("task") or {}).get("dag_task_id", "")),
        main_execution_server=remote_target,
        logical_definition_json=plan.logical_dag_definition,
    )

    return CrossDomainSubmitResult(
        process_id=str(response.run_id),
        status=str(response.status),
        remote_grpc_target=remote_target,
        dag_definition=plan.physical_dag_definition,
        logical_dag_definition=plan.logical_dag_definition,
    )


def _build_remote_resource_resolver():
    resource_cache: dict[str, RemoteNodeResource] = {}
    dataset_cache: dict[str, RemoteNodeResource] = {}

    def resolve(node: dict[str, Any]) -> RemoteNodeResource:
        if _is_corpus_source(node):
            dataset_id = _read_dataset_id(node)
            if dataset_id not in dataset_cache:
                dataset_cache[dataset_id] = _read_corpus_dataset_source_resource(node)
            return dataset_cache[dataset_id]

        remote_target = _read_remote_grpc_target(node)
        if remote_target in resource_cache:
            return resource_cache[remote_target]

        client = create_remote_execution_client(remote_target)
        try:
            resource = client.get_server_resource()
        finally:
            client.close()

        resolved = RemoteNodeResource(
            cpu_cores=float(resource.cpu_cores),
            available_memory_gb=float(resource.available_memory_gb),
            free_disk_gb=float(resource.free_disk_gb),
            remote_grpc_target=remote_target,
        )
        resource_cache[remote_target] = resolved
        return resolved

    return resolve
