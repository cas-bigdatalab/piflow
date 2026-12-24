from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Protocol

from piflow_engine.cn.piflow.core.artifact import FileArtifact
from piflow_engine.cn.piflow.core.runtime_context import JobContext, ProcessContext
from piflow_engine.cn.piflow.core.stop import ConfigurableStop
from piflow_engine.cn.piflow.core.stream import JobInputStream, JobOutputStream
from piflow_engine.cn.piflow.engine.local.constants import RUNNER_CONTEXT_WORKSPACE_ROOT
from piflow_engine.cn.piflow.runtime.logging.path_utils import safe_name
from piflow_engine.cn.piflow.remote.timeouts import (
    DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
    DEFAULT_POLL_INTERVAL_SECONDS,
    DEFAULT_RPC_TIMEOUT_SECONDS,
    DEFAULT_SUBDAG_WAIT_TIMEOUT_SECONDS,
    positive_timeout_seconds,
)


class RemoteExecutionGateway(Protocol):
    def submit_dag(self, dag_definition_json: str): ...

    def submit_remote_subdag(self, dag_definition_json: str): ...

    def get_run_status(self, run_id: str, *, timeout_seconds: float | None = None): ...

    def get_run_result_meta(
        self,
        *,
        run_id: str,
        result_node_id: str = "",
        result_output_name: str = "",
    ): ...

    def download_result(
        self,
        *,
        run_id: str,
        result_node_id: str = "",
        result_output_name: str = "",
        target_path: str | Path,
    ) -> str: ...

    def close(self) -> None: ...


OUTPUT_PORT = "output"


class RemoteSubDagSourceStop(ConfigurableStop):
    author_email = ""
    description = (
        "Scheduler-internal synthetic source stop that submits a remote sub-DAG "
        "and exposes its results as file artifacts."
    )
    inport_list: list[str] = []
    outport_list = [OUTPUT_PORT]
    is_data_source = True

    client_factory = None

    def __init__(self) -> None:
        super().__init__()
        self._named_outputs = False
        self.remote_grpc_target = ""
        self.subdag_definition_json = ""
        self.logical_stop_uuids: list[str] = []
        self.rpc_timeout_seconds = DEFAULT_RPC_TIMEOUT_SECONDS
        self.download_timeout_seconds = DEFAULT_DOWNLOAD_TIMEOUT_SECONDS
        self.wait_timeout_seconds = DEFAULT_SUBDAG_WAIT_TIMEOUT_SECONDS
        self.poll_interval_seconds = DEFAULT_POLL_INTERVAL_SECONDS
        self._workspace_root: Path | None = None

    def set_properties(self, properties: dict[str, Any]) -> None:
        self.remote_grpc_target = _require_non_empty_string(
            properties.get("remote_grpc_target", ""),
            name="remote_grpc_target",
        )
        self.subdag_definition_json = _normalize_json(
            properties.get("subdag_definition_json", ""),
            name="subdag_definition_json",
        )
        self._named_outputs = "outport_list" in properties
        raw_stop_ids = properties.get("logical_stop_uuids", "[]")
        if isinstance(raw_stop_ids, str):
            raw_stop_ids = json.loads(raw_stop_ids)
        if not isinstance(raw_stop_ids, list) or any(not isinstance(item, str) for item in raw_stop_ids):
            raise ValueError("logical_stop_uuids must be a list of strings")
        self.logical_stop_uuids = list(dict.fromkeys(raw_stop_ids))
        ports = properties.get("outport_list", [OUTPUT_PORT])
        if isinstance(ports, str):
            ports = json.loads(ports)
        if not isinstance(ports, list) or not ports or any(
            not isinstance(port, str) or not port or port.strip() != port for port in ports
        ):
            raise ValueError("outport_list must be a non-empty list of port names")
        self.outport_list = list(dict.fromkeys(ports))
        for name in (
            "rpc_timeout_seconds", "download_timeout_seconds",
            "wait_timeout_seconds", "poll_interval_seconds",
        ):
            setattr(self, name, positive_timeout_seconds(
                properties.get(name, getattr(self, name)), name=name
            ))

    def initialize(self, ctx: ProcessContext) -> None:
        workspace_root = ctx.get(RUNNER_CONTEXT_WORKSPACE_ROOT, ".piflow/workspace")
        self._workspace_root = Path(str(workspace_root)).expanduser().resolve()
        self._workspace_root.mkdir(parents=True, exist_ok=True)

    def perform(
        self,
        inputs: JobInputStream,
        outputs: JobOutputStream,
        ctx: JobContext,
    ) -> None:
        client = self._create_client()
        try:
            submit_resp = client.submit_remote_subdag(self.subdag_definition_json)
            run_id = str(submit_resp.run_id)
            parent_run_id = str(ctx.get_process_context().get_process().pid())
            parent_stop_uuid = str(getattr(self, "piflow_stop_uuid", ""))
            if parent_stop_uuid and self.logical_stop_uuids:
                from runtime.cross_domain_run_store import register_cross_domain_subdag

                register_cross_domain_subdag(
                    parent_remote_run_id=parent_run_id,
                    parent_stop_uuid=parent_stop_uuid,
                    child_remote_run_id=run_id,
                    remote_grpc_target=self.remote_grpc_target,
                    logical_stop_uuids=self.logical_stop_uuids,
                )
            self._wait_for_success(client, run_id)
            for port in self.outport_list:
                request = {
                    "run_id": run_id,
                    "result_node_id": "",
                    "result_output_name": port if self._named_outputs else "",
                }
                meta = client.get_run_result_meta(**request)
                target_path = self._prepare_output_path(ctx, meta.file_name or "remote_result.bin")
                local_path = client.download_result(**request, target_path=target_path)
                outputs.write(FileArtifact(path=str(local_path)), port)
        finally:
            client.close()

    def _create_client(self) -> RemoteExecutionGateway:
        factory = getattr(self, "client_factory", None)
        if callable(factory):
            return factory(self)

        from piflow_engine.cn.piflow.remote.client import RemoteExecutionClient

        return RemoteExecutionClient(
            self.remote_grpc_target,
            rpc_timeout_seconds=self.rpc_timeout_seconds,
            download_timeout_seconds=self.download_timeout_seconds,
        )

    def _wait_for_success(self, client: RemoteExecutionGateway, run_id: str) -> None:
        # Bound the entire polling phase, including time spent inside status RPCs.
        deadline = time.monotonic() + self.wait_timeout_seconds

        def remaining_seconds() -> float:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # There is currently no cancel RPC. The remote run may continue.
                raise TimeoutError(
                    f"remote subdag wait timed out after {self.wait_timeout_seconds:g}s: "
                    f"run_id={run_id}, remote_grpc_target={self.remote_grpc_target}. "
                    "The remote run has not been cancelled."
                )
            return remaining

        while True:
            timeout = min(self.rpc_timeout_seconds, remaining_seconds())
            try:
                status_resp = client.get_run_status(run_id, timeout_seconds=timeout)
            except Exception:
                remaining_seconds()
                raise
            remaining_seconds()
            status = str(status_resp.status or "")
            if status == "SUCCESS":
                return
            if status in {"FAILED", "CANCELLED"}:
                raise RuntimeError(f"remote subdag failed with status {status}: {status_resp.message}")
            time.sleep(min(self.poll_interval_seconds, remaining_seconds()))

    def _prepare_output_path(self, ctx: JobContext, file_name: str) -> Path:
        if self._workspace_root is None:
            raise RuntimeError("workspace root is not initialized")

        process_id = ctx.get_process_context().get_process().pid()
        stop_name = safe_name(ctx.get_stop_job().get_stop_name())
        job_id = ctx.get_stop_job().jid()
        output_dir = (
            self._workspace_root
            / process_id
            / f"{stop_name}_{job_id}_{uuid.uuid4().hex[:8]}"
            / "output"
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        output_file_name = Path(file_name).name or "remote_result.bin"
        return output_dir / output_file_name


def _require_non_empty_string(value: Any, *, name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{name} must not be empty")
    return text


def _normalize_json(value: Any, *, name: str) -> str:
    text = _require_non_empty_string(value, name=name)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} must be valid json") from exc
    return json.dumps(parsed, ensure_ascii=False)
