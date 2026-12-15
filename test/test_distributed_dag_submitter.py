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

    def submit_remote_root_dag(self, dag_definition_json: str):
        type(self).last_payload = json.loads(dag_definition_json)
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

    def _fake_schedule(definition_json, *, resource_resolver, execution_node_id=None, random_seed=None):
        assert callable(resource_resolver)
        assert definition_json == {"task": {"dag_task_id": "dag-1"}}
        assert execution_node_id is None
        assert random_seed == 7

        class _Plan:
            execution_node_id = "10.0.0.2"
            dag_definition = scheduled_definition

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
    assert result.execution_node_id == "10.0.0.2"
    assert result.remote_grpc_target == "192.168.1.20:50061"
    assert result.dag_definition == scheduled_definition
    assert _FakeRemoteExecutionClient.last_target == "192.168.1.20:50061"
    assert _FakeRemoteExecutionClient.last_payload == scheduled_definition
    assert _FakeRemoteExecutionClient.closed is True


def test_submit_cross_domain_dag_requires_remote_target():
    try:
        submit_cross_domain_dag(
            {"task": {"dag_task_id": "dag-1"}},
            remote_grpc_target=" ",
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
            {"param_name": "node_id", "param_value": server},
            {"param_name": "remote_grpc_target", "param_value": f"{server}:50061"},
        ],
    }


@pytest.mark.parametrize("options, expected", [
    ({}, "b"),
    ({"remote_grpc_target": None, "execution_node_id": "a"}, "a"),
])
def test_submit_to_planned_root(monkeypatch, options, expected):
    class Client(_FakeRemoteExecutionClient):
        def get_server_resource(self):
            cores = 8 if self.last_target == "b:50061" else 2
            return SimpleNamespace(cpu_cores=cores, available_memory_gb=4, free_disk_gb=10)

    monkeypatch.setattr("runtime.distributed_dag_submitter.create_remote_execution_client", Client)
    dag = {"nodes": [_source("one", "a"), _source("two", "b"), _source("three", "b")]}
    result = submit_cross_domain_dag(dag, **options)
    assert result.execution_node_id == expected
    assert Client.last_target == result.remote_grpc_target == f"{expected}:50061"
    assert Client.last_payload["nodes"][0]["node_id"] == ("one" if expected == "a" else "two")
    with pytest.raises(ValueError, match="no remote_grpc_target for execution node missing"):
        submit_cross_domain_dag(dag, execution_node_id="missing")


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
