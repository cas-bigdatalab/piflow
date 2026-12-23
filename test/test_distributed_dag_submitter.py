from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from runtime.distributed_dag_submitter import submit_cross_domain_dag


class _FakeSubmitResponse:
    def __init__(self, run_id: str, status: str):
        self.run_id = run_id
        self.status = status


class _FakeRemoteExecutionClient:
    last_target = None
    last_payload = None
    closed = False

    def __init__(self, target: str):
        type(self).last_target = target
        type(self).closed = False

    def submit_remote_root_dag(self, dag_definition_json: str, *, snapshot_definition_json=""):
        type(self).last_payload = json.loads(dag_definition_json)
        type(self).last_snapshot = json.loads(snapshot_definition_json) if snapshot_definition_json else None
        return _FakeSubmitResponse("remote-process-1", "SUBMITTED")

    def close(self) -> None:
        type(self).closed = True


def test_submit_cross_domain_dag_schedules_and_submits_remotely(monkeypatch):
    scheduled_definition = {
        "task": {"dag_task_id": "dag-1"},
        "nodes": [{"node_id": "remote-subdag-source-B"}],
        "edges": [],
        "bindings": [],
    }

    def _fake_schedule(definition_json, *, resource_resolver, remote_grpc_target, random_seed=None):
        assert callable(resource_resolver)
        assert definition_json == {"task": {"dag_task_id": "dag-1"}}
        assert random_seed == 7
        assert remote_grpc_target == "192.168.1.20:50061"

        class _Plan:
            remote_grpc_target = "192.168.1.20:50061"
            dag_definition = scheduled_definition
            physical_dag_definition = scheduled_definition
            logical_dag_definition = {"task": {"dag_task_id": "dag-1"}, "nodes": [], "edges": [], "bindings": []}

        return _Plan()

    monkeypatch.setattr(
        "runtime.distributed_dag_submitter.schedule_frontend_dag",
        _fake_schedule,
    )
    monkeypatch.setattr(
        "runtime.distributed_dag_submitter.create_remote_execution_client",
        _FakeRemoteExecutionClient,
    )

    result = submit_cross_domain_dag(
        {"task": {"dag_task_id": "dag-1"}},
        remote_grpc_target="192.168.1.20:50061",
        random_seed=7,
    )

    assert result.process_id == "remote-process-1"
    assert result.status == "SUBMITTED"
    assert result.remote_grpc_target == "192.168.1.20:50061"
    assert result.dag_definition == scheduled_definition
    assert _FakeRemoteExecutionClient.last_target == "192.168.1.20:50061"
    assert _FakeRemoteExecutionClient.last_payload == scheduled_definition
    assert result.logical_dag_definition == _FakeRemoteExecutionClient.last_snapshot
    assert _FakeRemoteExecutionClient.closed is True


@pytest.mark.parametrize("target", ["", " ", "\t\n"])
def test_submit_cross_domain_dag_requires_remote_target(monkeypatch, target):
    def unexpected_schedule(*args, **kwargs):
        raise AssertionError("invalid target must be rejected before scheduling")

    monkeypatch.setattr("runtime.distributed_dag_submitter.schedule_frontend_dag", unexpected_schedule)
    try:
        submit_cross_domain_dag(
            {"task": {"dag_task_id": "dag-1"}},
            remote_grpc_target=target,
        )
    except ValueError as exc:
        assert str(exc) == "remote_grpc_target must not be empty"
    else:
        raise AssertionError("expected ValueError")


def _source(name, server):
    return {
        "node_id": name,
        "skill": {"skill_name": "remote_source_stop"},
        "input_params": [
            {"param_name": "remote_grpc_target", "param_value": f"{server}:50061"},
        ],
    }


@pytest.mark.parametrize("options, expected", [
    ({}, "b"),
    ({"remote_grpc_target": None}, "b"),
    ({"remote_grpc_target": " a:50061 "}, "a"),
])
def test_submit_to_planned_root(monkeypatch, options, expected):
    class Client(_FakeRemoteExecutionClient):
        def get_server_resource(self):
            cores = 8 if self.last_target == "b:50061" else 2
            return SimpleNamespace(cpu_cores=cores, available_memory_gb=4, free_disk_gb=10)

    monkeypatch.setattr("runtime.distributed_dag_submitter.create_remote_execution_client", Client)
    dag = {"nodes": [_source("one", "a"), _source("two", "b"), _source("three", "b")]}
    result = submit_cross_domain_dag(dag, **options)
    assert Client.last_target == result.remote_grpc_target == f"{expected}:50061"
    assert Client.last_payload["nodes"][0]["node_id"] == ("one" if expected == "a" else "two")


def test_equal_cpu_prefers_available_memory_over_used_memory_and_disk(monkeypatch):
    class Client(_FakeRemoteExecutionClient):
        def get_server_resource(self):
            busy = self.last_target == "a:50061"
            return SimpleNamespace(
                cpu_cores=8, memory_gb=32 if busy else 8,
                available_memory_gb=0 if busy else 24,
                free_disk_gb=100 if busy else 10,
            )

    monkeypatch.setattr("runtime.distributed_dag_submitter.create_remote_execution_client", Client)
    result = submit_cross_domain_dag({"nodes": [_source("one", "a"), _source("two", "b")]})
    assert result.remote_grpc_target == "b:50061"


@pytest.mark.parametrize("operation", ["resource", "submit"])
def test_client_is_closed_on_remote_timeout(monkeypatch, operation):
    class Client(_FakeRemoteExecutionClient):
        def get_server_resource(self):
            if operation == "resource":
                raise TimeoutError("resource query timed out")
            return SimpleNamespace(cpu_cores=2, available_memory_gb=4, free_disk_gb=10)

        def submit_remote_root_dag(self, dag_definition_json, *, snapshot_definition_json=""):
            raise TimeoutError("submission timed out")

    monkeypatch.setattr("runtime.distributed_dag_submitter.create_remote_execution_client", Client)
    with pytest.raises(TimeoutError, match="timed out"):
        submit_cross_domain_dag({"nodes": [_source("one", "a")]})
    assert Client.closed is True


def test_submit_to_compute_only_node(monkeypatch):
    # No resource RPC or node registry is required for an explicit root.
    Client = _FakeRemoteExecutionClient
    monkeypatch.setattr("runtime.distributed_dag_submitter.create_remote_execution_client", Client)
    edges = [{"from_node_id": src, "to_node_id": "merge"} for src in ("one", "two")]
    dag = {
        "nodes": [_source("one", "a"), _source("two", "b"), {"node_id": "merge"}],
        "edges": edges, "bindings": edges,
    }
    result = submit_cross_domain_dag(dag, remote_grpc_target=" compute:50061 ")
    assert Client.last_target == result.remote_grpc_target == "compute:50061"
    root = Client.last_payload
    assert [n["node_id"] for n in root["nodes"]] == [
        "merge", "remote-subdag-source-one", "remote-subdag-source-two",
    ]
    for node, src, target in zip(root["nodes"][1:], ("one", "two"), ("a:50061", "b:50061")):
        params = {p["param_name"]: p["param_value"] for p in node["input_params"]}
        assert params["remote_grpc_target"] == target
        assert json.loads(params["subdag_definition_json"])["nodes"][0]["node_id"] == src
    for key in ("edges", "bindings"):
        assert {e["from_node_id"] for e in root[key]} == {
            "remote-subdag-source-one", "remote-subdag-source-two",
        }


def test_legacy_source_ids_do_not_affect_routing(monkeypatch):
    monkeypatch.setattr("runtime.distributed_dag_submitter.create_remote_execution_client",
                        _FakeRemoteExecutionClient)
    sources = [_source("one", "a"), _source("two", "a"), _source("three", "b")]
    for source, legacy_id in zip(sources, ("same", "other", "same")):
        source["input_params"].append({"param_name": "node_id", "param_value": legacy_id})
    result = submit_cross_domain_dag({"nodes": sources}, remote_grpc_target="a:50061")
    assert [n["node_id"] for n in result.dag_definition["nodes"]] == [
        "one", "two", "remote-subdag-source-three",
    ]


def test_no_node_id_fallback_for_source():
    source = _source("one", "a")
    source["input_params"] = [{"param_name": "node_id", "param_value": "legacy"}]
    with pytest.raises(ValueError, match="missing remote_grpc_target"):
        submit_cross_domain_dag({"nodes": [source]}, remote_grpc_target="a:50061")


def test_corpus_routing_uses_resolved_address(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "services.corpus_connector_service", SimpleNamespace(
        get_dataset_connector_detail_with_resource=lambda dataset_id: {
            "remote_grpc_target": f"{dataset_id}:50061",
            "resource": {"cpu_cores": 4 if dataset_id == "a" else 8},
        },
    ))
    monkeypatch.setattr("runtime.distributed_dag_submitter.create_remote_execution_client",
                        _FakeRemoteExecutionClient)
    dag = {"nodes": [
        {"node_id": key, "skill": {"skill_name": "corpus_dataset_source_stop"},
         "input_params": [{"param_name": "dataset_id", "param_value": key}]}
        for key in ("a", "b")
    ]}
    for target, expected in [(None, "b"), ("a:50061", "a")]:
        result = submit_cross_domain_dag(dag, remote_grpc_target=target)
        assert result.remote_grpc_target == f"{expected}:50061"
        assert result.dag_definition["nodes"][0]["node_id"] == expected
