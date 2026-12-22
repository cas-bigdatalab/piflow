from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from piflow_engine.cn.piflow.core.flow import FlowImpl
from piflow_engine.cn.piflow.core.process_impl import ProcessImpl
from piflow_engine.cn.piflow.core.runner import Runner
from piflow_engine.cn.piflow.core.stop_job import StopJobImpl
from piflow_engine.cn.piflow.engine.local.constants import RUNNER_CONTEXT_WORKSPACE_ROOT
from piflow_engine.cn.piflow.engine.local.remote_subdag_source_stop import RemoteSubDagSourceStop


class _FakeSubmitResponse:
    def __init__(self, run_id: str):
        self.run_id = run_id


class _FakeStatusResponse:
    def __init__(self, status: str, message: str = ""):
        self.status = status
        self.message = message


class _FakeMetaResponse:
    def __init__(self, file_name: str):
        self.file_name = file_name


class _FakeRemoteClient:
    def __init__(self, remote_file: Path):
        self.remote_file = remote_file

    def submit_remote_subdag(self, dag_definition_json: str):
        return self.submit_dag(dag_definition_json)

    def submit_dag(self, dag_definition_json: str):
        assert dag_definition_json == '{"task": {"dag_task_id": "b"}}'
        return _FakeSubmitResponse("process-remote-1")

    def get_run_status(self, run_id: str, *, timeout_seconds=None):
        assert run_id == "process-remote-1"
        return _FakeStatusResponse("SUCCESS")

    def get_run_result_meta(self, *, run_id: str, result_node_id: str = "", result_output_name: str = ""):
        assert run_id == "process-remote-1"
        assert result_node_id == ""
        assert result_output_name == ""
        return _FakeMetaResponse(self.remote_file.name)

    def download_result(
        self,
        *,
        run_id: str,
        result_node_id: str = "",
        result_output_name: str = "",
        target_path: str | Path,
    ) -> str:
        assert run_id == "process-remote-1"
        Path(target_path).write_bytes(self.remote_file.read_bytes())
        return str(target_path)

    def close(self) -> None:
        return None


def test_remote_subdag_source_stop_outputs_file_artifact(tmp_path: Path):
    remote_file = tmp_path / "remote.csv"
    remote_file.write_text("a,b\n1,2\n", encoding="utf-8")

    stop = RemoteSubDagSourceStop()
    stop.client_factory = lambda _stop: _FakeRemoteClient(remote_file)
    stop.set_properties(
        {
            "remote_grpc_target": "127.0.0.1:50061",
            "subdag_definition_json": '{"task": {"dag_task_id": "b"}}',
        }
    )

    runner = Runner.create().bind(RUNNER_CONTEXT_WORKSPACE_ROOT, str(tmp_path / "workspace"))
    flow = FlowImpl(name="test", uuid="flow-1")
    process = ProcessImpl(flow, runner.context, runner)
    process_context = process._process_context

    stop.initialize(process_context)
    stop_job = StopJobImpl("远端结果源", stop, process_context)
    outputs = stop_job.perform({})

    artifact = outputs.get_artifact("output")
    assert artifact.path
    assert Path(artifact.path).exists()
    assert Path(artifact.path).read_text(encoding="utf-8") == "a,b\n1,2\n"


def _configured_stop(**properties):
    stop = RemoteSubDagSourceStop()
    stop.set_properties({
        "remote_grpc_target": "peer:50061",
        "subdag_definition_json": '{"task": {"dag_task_id": "b"}}',
        **properties,
    })
    return stop


@pytest.mark.parametrize("name", [
    "rpc_timeout_seconds", "download_timeout_seconds",
    "wait_timeout_seconds", "poll_interval_seconds",
])
@pytest.mark.parametrize("value", [0, -1, "invalid", None, True, float("nan"), float("inf")])
def test_remote_subdag_rejects_invalid_timeouts(name, value):
    with pytest.raises(ValueError, match=f"{name} must be a finite positive number"):
        _configured_stop(**{name: value})


def _fake_clock(monkeypatch):
    clock = SimpleNamespace(now=0.0, sleeps=[])

    def sleep(seconds):
        clock.sleeps.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(
        "piflow_engine.cn.piflow.engine.local.remote_subdag_source_stop.time",
        SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep),
    )
    return clock


def test_subdag_total_wait_timeout_closes_client(monkeypatch, tmp_path):
    clock = _fake_clock(monkeypatch)
    budgets = []

    class Client(_FakeRemoteClient):
        closed = False

        def get_run_status(self, run_id, *, timeout_seconds):
            budgets.append(timeout_seconds)
            clock.now += 0.25
            return _FakeStatusResponse("RUNNING")

        def get_run_result_meta(self, **kwargs):
            raise AssertionError("must not download a result after timeout")

        def close(self):
            self.closed = True

    client = Client(tmp_path / "unused")
    stop = _configured_stop(wait_timeout_seconds="1", poll_interval_seconds=0.5)
    stop.client_factory = lambda _: client
    with pytest.raises(TimeoutError, match="run_id=process-remote-1.*peer:50061"):
        stop.perform(None, None, None)
    assert client.closed
    assert budgets == [1.0, 0.25]
    assert clock.sleeps == [0.5]
    assert clock.now == 1.0


def test_subdag_poll_sleep_does_not_exceed_remaining_wait(monkeypatch):
    clock = _fake_clock(monkeypatch)
    stop = _configured_stop(wait_timeout_seconds=0.25, poll_interval_seconds=10)
    client = SimpleNamespace(get_run_status=lambda *args, **kwargs: _FakeStatusResponse("RUNNING"))
    with pytest.raises(TimeoutError, match="has not been cancelled"):
        stop._wait_for_success(client, "run-1")
    assert clock.sleeps == [0.25]


def test_subdag_status_rpc_is_limited_and_timeout_is_reported(monkeypatch):
    clock = _fake_clock(monkeypatch)
    stop = _configured_stop(wait_timeout_seconds=10, rpc_timeout_seconds=2)

    def query(run_id, *, timeout_seconds):
        assert timeout_seconds == 2
        clock.now += timeout_seconds
        raise RuntimeError("RPC deadline exceeded")

    with pytest.raises(RuntimeError, match="RPC deadline exceeded"):
        stop._wait_for_success(SimpleNamespace(get_run_status=query), "run-1")

    stop.wait_timeout_seconds = 1

    def query_past_deadline(run_id, *, timeout_seconds):
        assert timeout_seconds == 1
        clock.now += timeout_seconds
        raise RuntimeError("RPC deadline exceeded")

    with pytest.raises(TimeoutError, match="run_id=run-2"):
        stop._wait_for_success(SimpleNamespace(get_run_status=query_past_deadline), "run-2")


@pytest.mark.parametrize("status", ["FAILED", "CANCELLED"])
def test_subdag_terminal_failure_closes_client(monkeypatch, tmp_path, status):
    _fake_clock(monkeypatch)
    client = _FakeRemoteClient(tmp_path / "unused")
    client.get_run_status = lambda *args, **kwargs: _FakeStatusResponse(status, "failure detail")
    client.closed = False
    client.close = lambda: setattr(client, "closed", True)
    stop = _configured_stop()
    stop.client_factory = lambda _: client
    with pytest.raises(RuntimeError, match=f"{status}: failure detail"):
        stop.perform(None, None, None)
    assert client.closed


def test_subdag_passes_configured_timeouts_to_client(monkeypatch):
    captured = {}

    def factory(target, **kwargs):
        captured.update(target=target, **kwargs)
        return "client"

    monkeypatch.setitem(
        sys.modules, "piflow_engine.cn.piflow.remote.client",
        SimpleNamespace(RemoteExecutionClient=factory),
    )
    stop = _configured_stop(rpc_timeout_seconds="5", download_timeout_seconds=90)
    assert stop._create_client() == "client"
    assert captured == {
        "target": "peer:50061", "rpc_timeout_seconds": 5.0, "download_timeout_seconds": 90.0,
    }
