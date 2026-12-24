from __future__ import annotations

import copy
import json
import random
from dataclasses import dataclass
from typing import Any, Callable

from piflow_engine.cn.piflow.engine.local.file_save_stop import result_save_node_id


FILE_SAVE_BUNDLE = "piflow_engine.cn.piflow.engine.local.file_save_stop.FileSaveStop"
REMOTE_SOURCE_BUNDLE = (
    "piflow_engine.cn.piflow.engine.local.remote_source_stop.RemoteSourceStop"
)
CORPUS_DATASET_SOURCE_BUNDLE = (
    "piflow_engine.cn.piflow.engine.local.corpus_dataset_source_stop.CorpusDatasetSourceStop"
)
REMOTE_SUBDAG_SOURCE_BUNDLE = (
    "piflow_engine.cn.piflow.engine.local.remote_subdag_source_stop.RemoteSubDagSourceStop"
)


@dataclass(frozen=True)
class ScheduledDagPlan:
    logical_dag_definition: dict[str, Any]
    physical_dag_definition: dict[str, Any]
    remote_grpc_target: str

    @property
    def dag_definition(self) -> dict[str, Any]:
        """Backward-compatible alias for the submitted physical DAG."""
        return self.physical_dag_definition


@dataclass(frozen=True)
class RemoteNodeResource:
    remote_grpc_target: str
    cpu_cores: float
    available_memory_gb: float
    free_disk_gb: float


def schedule_frontend_dag(
    dag_definition: dict[str, Any],
    *,
    remote_grpc_target: str | None = None,
    random_seed: int | None = None,
    resource_resolver: Callable[[dict[str, Any]], RemoteNodeResource] | None = None,
) -> ScheduledDagPlan:
    logical_definition = copy.deepcopy(dag_definition)
    definition = copy.deepcopy(dag_definition)
    nodes = definition.get("nodes", []) or []
    edges = definition.get("edges", []) or []
    bindings = definition.get("bindings", []) or []

    remote_sources = [
        node for node in nodes if _is_remote_source(node)
    ]
    if not remote_sources:
        raise ValueError("dag contains no supported remote source nodes")

    root_target = remote_grpc_target.strip() if remote_grpc_target is not None else None
    if root_target == "":
        raise ValueError("remote_grpc_target must not be empty")

    resolver = resource_resolver or _read_remote_node_resource
    source_targets: list[str] = []
    candidates: dict[str, RemoteNodeResource] = {}
    for source in remote_sources:
        # An explicit root only needs the branch addresses, not resource scores.
        if root_target is not None and not _is_corpus_source(source):
            source_targets.append(_read_remote_grpc_target(source))
            continue
        resource = resolver(source)
        target = resource.remote_grpc_target.strip()
        if not target:
            raise ValueError(f"missing remote_grpc_target for source {source['node_id']}")
        source_targets.append(target)
        candidates.setdefault(target, resource)

    if root_target is None:
        root_target = _choose_remote_grpc_target(list(candidates.values()), random_seed=random_seed)

    execution_server_by_node = {
        str(node["node_id"]): root_target for node in nodes if node.get("node_id")
    }

    incoming: dict[str, set[str]] = {node["node_id"]: set() for node in nodes}
    outgoing: dict[str, set[str]] = {node["node_id"]: set() for node in nodes}
    for edge in edges:
        from_id = str(edge.get("from_node_id", ""))
        to_id = str(edge.get("to_node_id", ""))
        if from_id and to_id:
            outgoing.setdefault(from_id, set()).add(to_id)
            incoming.setdefault(to_id, set()).add(from_id)

    nodes_to_remove: set[str] = set()
    added_nodes: list[dict[str, Any]] = []
    added_edges: list[dict[str, Any]] = []
    added_bindings: list[dict[str, Any]] = []

    for source, source_target in zip(remote_sources, source_targets):
        if source_target == root_target:
            continue

        branch_node_ids = _collect_remote_branch(
            source_node_id=str(source["node_id"]),
            incoming=incoming,
            outgoing=outgoing,
        )
        for node_id in branch_node_ids:
            existing_target = execution_server_by_node.get(node_id)
            if existing_target != root_target and existing_target != source_target:
                raise ValueError(
                    f"node {node_id} was assigned to multiple execution targets"
                )
            execution_server_by_node[node_id] = source_target
        nodes_to_remove.update(branch_node_ids)

        subdag = _build_subdag(
            definition=definition,
            branch_node_ids=branch_node_ids,
        )
        outputs = _collect_subdag_outputs(subdag, bindings, branch_node_ids)
        _append_output_file_save_stops(subdag, outputs)
        synthetic_node = _build_remote_subdag_source_node(
            outports=list(outputs.values()),
            logical_stop_uuids=sorted(branch_node_ids),
            source_remote_grpc_target=source_target,
            subdag_definition=subdag,
            source_node=source,
        )
        synthetic_id = synthetic_node["node_id"]
        if synthetic_id in incoming or len(synthetic_id) > 128:
            raise ValueError(f"conflicting or oversized remote source id: {synthetic_id}")
        added_nodes.append(synthetic_node)

        for binding in bindings:
            from_node_id = str(binding.get("from_node_id", ""))
            to_node_id = str(binding.get("to_node_id", ""))
            if from_node_id in branch_node_ids and to_node_id not in branch_node_ids:
                added_bindings.append(
                    {
                        **binding,
                        "binding_id": f"binding-{synthetic_node['node_id']}-{to_node_id}-{binding.get('to_param_name', 'input')}",
                        "from_node_id": synthetic_node["node_id"],
                        "from_param_name": outputs[_binding_source(binding)],
                    }
                )
        connected: set[str] = set()
        for edge in edges:
            from_node_id = str(edge.get("from_node_id", ""))
            to_node_id = str(edge.get("to_node_id", ""))
            if from_node_id in branch_node_ids and to_node_id not in branch_node_ids:
                if to_node_id in connected:
                    continue
                connected.add(to_node_id)
                added_edges.append(
                    {
                        **edge,
                        "edge_id": f"edge-{synthetic_node['node_id']}-{to_node_id}",
                        "from_node_id": synthetic_node["node_id"],
                    }
                )

    for node in logical_definition.get("nodes", []):
        node_id = str(node.get("node_id", ""))
        if node_id in execution_server_by_node:
            node["execution_server"] = execution_server_by_node[node_id]

    if not nodes_to_remove:
        return ScheduledDagPlan(logical_definition, definition, root_target)

    definition["nodes"] = [
        node for node in nodes if node["node_id"] not in nodes_to_remove
    ] + added_nodes
    definition["edges"] = [
        edge
        for edge in edges
        if str(edge.get("from_node_id", "")) not in nodes_to_remove
        and str(edge.get("to_node_id", "")) not in nodes_to_remove
    ] + added_edges
    definition["bindings"] = [
        binding
        for binding in bindings
        if str(binding.get("from_node_id", "")) not in nodes_to_remove
        and str(binding.get("to_node_id", "")) not in nodes_to_remove
    ] + added_bindings

    return ScheduledDagPlan(logical_definition, definition, root_target)


def _collect_remote_branch(
    *,
    source_node_id: str,
    incoming: dict[str, set[str]],
    outgoing: dict[str, set[str]],
) -> set[str]:
    branch: set[str] = {source_node_id}
    queue: list[str] = [source_node_id]

    while queue:
        current = queue.pop(0)
        for successor in sorted(outgoing.get(current, set())):
            predecessor_ids = incoming.get(successor, set())
            if predecessor_ids and predecessor_ids.issubset(branch):
                if successor not in branch:
                    branch.add(successor)
                    queue.append(successor)
    return branch


def _build_subdag(
    *,
    definition: dict[str, Any],
    branch_node_ids: set[str],
) -> dict[str, Any]:
    subdag = copy.deepcopy(definition)
    subdag["nodes"] = [
        node for node in subdag.get("nodes", []) if node["node_id"] in branch_node_ids
    ]
    subdag["edges"] = [
        edge
        for edge in subdag.get("edges", [])
        if str(edge.get("from_node_id", "")) in branch_node_ids
        and str(edge.get("to_node_id", "")) in branch_node_ids
    ]
    subdag["bindings"] = [
        binding
        for binding in subdag.get("bindings", [])
        if str(binding.get("from_node_id", "")) in branch_node_ids
        and str(binding.get("to_node_id", "")) in branch_node_ids
    ]
    return subdag


def _binding_source(binding: dict[str, Any]) -> tuple[str, str]:
    return str(binding["from_node_id"]), str(binding.get("from_param_name") or "output")


def _collect_subdag_outputs(
    subdag: dict[str, Any],
    bindings: list[dict[str, Any]],
    branch: set[str],
) -> dict[tuple[str, str], str]:
    # A port feeding both local and external consumers must still be exported.
    consumed = {_binding_source(b) for b in subdag["bindings"]}
    outputs = {}
    for binding in bindings:
        if binding["from_node_id"] in branch and binding["to_node_id"] not in branch:
            node_id, port = _binding_source(binding)
            outputs[node_id, port] = f"{node_id}__{port}"

    for node in subdag["nodes"]:
        node_id = node["node_id"]
        params = node.get("output_params", node.get("out_params")) or []
        for param in params:
            port = param.get("param_name")
            kind = str(param.get("param_type") or "file").lower()
            is_file = kind in {"file", "file_artifact", "fileartifact"} or kind.endswith("_file")
            if port and is_file and (node_id, port) not in consumed:
                outputs[node_id, port] = f"{node_id}__{port}"
    return outputs


def _append_output_file_save_stops(
    subdag: dict[str, Any], outputs: dict[tuple[str, str], str],
) -> None:
    node_ids = {node["node_id"] for node in subdag["nodes"]}
    for (node_id, port), name in outputs.items():
        save_id = result_save_node_id(name)
        if save_id in node_ids:
            raise ValueError(f"duplicate result save node id: {save_id}")
        node_ids.add(save_id)
        subdag["nodes"].append({
            "node_id": save_id,
            "node_name": save_id,
            "node_type": "sink_stop",
            "skill": {"skill_id": FILE_SAVE_BUNDLE, "skill_name": "file_save_stop", "version": "1.0.0"},
            "input_params": [_manual_param("result_output_name", name)],
            "out_params": [{"param_name": "output", "param_type": "file_artifact"}],
        })
        endpoints = {"from_node_id": node_id, "to_node_id": save_id}
        subdag["edges"].append({**endpoints, "edge_id": f"edge-{save_id}"})
        subdag["bindings"].append({
            **endpoints,
            "binding_id": f"binding-{save_id}",
            "from_param_name": port,
            "to_param_name": "output",
        })


def _build_remote_subdag_source_node(
    *,
    outports: list[str],
    logical_stop_uuids: list[str],
    source_remote_grpc_target: str,
    subdag_definition: dict[str, Any],
    source_node: dict[str, Any],
) -> dict[str, Any]:
    source_node_id = str(source_node["node_id"])
    inputs = [
        _manual_param("remote_grpc_target", source_remote_grpc_target),
        _manual_param("subdag_definition_json", json.dumps(subdag_definition, ensure_ascii=False)),
    ]
    if outports:
        inputs.append(_manual_param("outport_list", json.dumps(outports, ensure_ascii=False)))
    inputs.append(_manual_param(
        "logical_stop_uuids", json.dumps(logical_stop_uuids, ensure_ascii=False)
    ))
    return {
        "node_id": f"remote-subdag-source-{source_node_id}",
        "node_name": f"Remote subdag source for {source_node.get('node_name', source_node_id)}",
        "node_type": "synthetic_remote_source",
        "position": copy.deepcopy(source_node.get("position", {"x": 0, "y": 0})),
        "icon_path": source_node.get("icon_path", ""),
        "skill": {
            "skill_id": REMOTE_SUBDAG_SOURCE_BUNDLE,
            "skill_name": "remoteSubDagSourceNode",
            "version": "1.0.0",
        },
        "input_params": inputs,
        "out_params": [
            {"param_name": port, "param_type": "file_artifact"}
            for port in outports or ["output"]
        ],
    }


def _manual_param(name: str, value: str) -> dict[str, Any]:
    return {
        "binding_id": "",
        "param_name": name,
        "param_type": "string",
        "value_mode": "manual",
        "param_value": value,
        "value_source": "default",
    }


def _is_corpus_source(node: dict[str, Any]) -> bool:
    skill = node.get("skill") or {}
    return (skill.get("skill_id") == CORPUS_DATASET_SOURCE_BUNDLE
            or skill.get("skill_name") == "corpus_dataset_source_stop")


def _is_remote_source(node: dict[str, Any]) -> bool:
    skill = node.get("skill") or {}
    skill_id = str(skill.get("skill_id", "") or "")
    skill_name = str(skill.get("skill_name", "") or "")
    return (
        skill_id == REMOTE_SOURCE_BUNDLE
        or skill_name == "remote_source_stop"
        or _is_corpus_source(node)
    )


def _read_remote_node_resource(node: dict[str, Any]) -> RemoteNodeResource:
    if _is_corpus_source(node):
        return _read_corpus_dataset_source_resource(node)

    params = node.get("input_params", []) or []
    values = {
        str(param.get("param_name", "") or ""): param.get("param_value", "")
        for param in params
    }
    return RemoteNodeResource(
        cpu_cores=_read_numeric_param(values, "cpu_cores", legacy_keys=("cpu",)),
        available_memory_gb=_read_numeric_param(values, "available_memory_gb"),
        free_disk_gb=_read_numeric_param(
            values,
            "free_disk_gb",
            legacy_keys=("disk", "disk_gb", "available_disk_gb"),
        ),
        remote_grpc_target=_read_remote_grpc_target(node),
    )


def _read_corpus_dataset_source_resource(node: dict[str, Any]) -> RemoteNodeResource:
    dataset_id = _read_dataset_id(node)
    from services.corpus_connector_service import get_dataset_connector_detail_with_resource

    resolved = get_dataset_connector_detail_with_resource(dataset_id)
    resource = resolved.get("resource") or {}
    remote_grpc_target = str(resolved.get("remote_grpc_target", "") or "").strip()
    if not remote_grpc_target:
        raise ValueError(f"dataset_id {dataset_id} does not resolve to a remote_grpc_target")

    return RemoteNodeResource(
        cpu_cores=float(resource.get("cpu_cores", 0.0) or 0.0),
        available_memory_gb=float(resource.get("available_memory_gb", 0.0) or 0.0),
        free_disk_gb=float(resource.get("free_disk_gb", 0.0) or 0.0),
        remote_grpc_target=remote_grpc_target,
    )


def _read_dataset_id(node: dict[str, Any]) -> str:
    for param in node.get("input_params", []) or []:
        if param.get("param_name") == "dataset_id":
            value = str(param.get("param_value", "") or "").strip()
            if value:
                return value
            break
    raise ValueError(f"corpus dataset source node missing dataset_id param: {node.get('node_id')}")


def _read_remote_grpc_target(node: dict[str, Any]) -> str:
    for param in node.get("input_params", []) or []:
        if param.get("param_name") == "remote_grpc_target":
            value = str(param.get("param_value", "") or "").strip()
            if value:
                return value
            break
    raise ValueError(f"remote source node missing remote_grpc_target param: {node.get('node_id')}")


def _read_numeric_param(
    values: dict[str, Any],
    key: str,
    *,
    legacy_keys: tuple[str, ...] = (),
) -> float:
    for candidate in (key, *legacy_keys):
        if candidate not in values:
            continue
        raw = values.get(candidate)
        if raw in (None, ""):
            return 0.0
        try:
            value = float(str(raw).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(f"remote source param '{key}' must be numeric") from exc
        if value < 0:
            raise ValueError(f"remote source param '{key}' must be non-negative")
        return value
    return 0.0


def _choose_remote_grpc_target(
    resources: list[RemoteNodeResource],
    *,
    random_seed: int | None,
) -> str:
    if not resources:
        raise ValueError("no remote node resources available")

    ranked = sorted(
        resources,
        key=lambda item: (
            item.cpu_cores,
            item.available_memory_gb,
            item.free_disk_gb,
        ),
        reverse=True,
    )
    best = ranked[0]
    tied = [
        item for item in ranked
        if (
            item.cpu_cores == best.cpu_cores
            and item.available_memory_gb == best.available_memory_gb
            and item.free_disk_gb == best.free_disk_gb
        )
    ]
    return random.Random(random_seed).choice(tied).remote_grpc_target.strip()
