from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

import grpc

from .proto import remote_execution_pb2, remote_execution_pb2_grpc
from .timeouts import (
    DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
    DEFAULT_RPC_TIMEOUT_SECONDS,
    positive_timeout_seconds,
)


class RemoteExecutionClient:
    def __init__(
        self,
        target: str,
        *,
        rpc_timeout_seconds: float = DEFAULT_RPC_TIMEOUT_SECONDS,
        download_timeout_seconds: float = DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
    ):
        target = str(target or "").strip()
        if not target:
            raise ValueError("remote_grpc_target must not be empty")
        self._rpc_timeout_seconds = positive_timeout_seconds(
            rpc_timeout_seconds, name="rpc_timeout_seconds"
        )
        self._download_timeout_seconds = positive_timeout_seconds(
            download_timeout_seconds, name="download_timeout_seconds"
        )
        self._channel = grpc.insecure_channel(target)
        self._stub = remote_execution_pb2_grpc.RemoteExecutionServiceStub(self._channel)

    def close(self) -> None:
        self._channel.close()

    def submit_remote_subdag(self, dag_definition_json: str) -> remote_execution_pb2.SubmitDagResponse:
        # Used by scheduler-generated remote branch execution. Callers are
        # expected to pass a self-contained sub-DAG whose result will later be
        # materialized back into the parent flow as a file artifact.
        return self._submit_remote_dag(
            dag_definition_json,
            submission_kind="subdag",
        )

    def submit_remote_root_dag(
        self,
        dag_definition_json: str,
        *,
        snapshot_definition_json: str = "",
    ) -> remote_execution_pb2.SubmitDagResponse:
        # Used when the scheduled root DAG should execute on a remote primary
        # node. Node selection and DAG rewriting should already be completed
        # before this call, so this method only performs remote submission.
        # The long-term direction is to evolve this root submission path toward
        # an async run-handle model with richer execution metadata.
        return self._submit_remote_dag(
            dag_definition_json,
            submission_kind="root_dag",
            snapshot_definition_json=snapshot_definition_json,
        )

    def submit_dag(self, dag_definition_json: str) -> remote_execution_pb2.SubmitDagResponse:
        return self._submit_remote_dag(
            dag_definition_json,
            submission_kind="generic",
        )

    def _submit_remote_dag(
        self,
        dag_definition_json: str,
        *,
        submission_kind: Literal["generic", "subdag", "root_dag"],
        snapshot_definition_json: str = "",
    ) -> remote_execution_pb2.SubmitDagResponse:
        # Keep the semantic submission entry points separate while sharing the
        # same RPC transport and optional run-history snapshot payload.
        parsed = json.loads(dag_definition_json)
        if not isinstance(parsed, dict):
            raise ValueError("dag_definition_json must decode to a json object")

        return self._stub.SubmitDag(
            remote_execution_pb2.SubmitDagRequest(
                dag_definition_json=dag_definition_json,
                snapshot_definition_json=snapshot_definition_json,
            ),
            timeout=self._rpc_timeout_seconds,
        )

    def get_run_status(
        self, run_id: str, *, timeout_seconds: float | None = None
    ) -> remote_execution_pb2.GetRunStatusResponse:
        timeout = self._rpc_timeout_seconds
        if timeout_seconds is not None:
            timeout = min(timeout, positive_timeout_seconds(timeout_seconds, name="timeout_seconds"))
        return self._stub.GetRunStatus(
            remote_execution_pb2.GetRunStatusRequest(run_id=run_id), timeout=timeout
        )

    def get_run_status_detail(self, run_id: str) -> remote_execution_pb2.GetRunStatusDetailResponse:
        return self._stub.GetRunStatusDetail(
            remote_execution_pb2.GetRunStatusRequest(run_id=run_id),
            timeout=self._rpc_timeout_seconds,
        )

    def get_job_log(self, run_id: str, *, job_id: str, stop_uuid: str, log_type: str,
                    max_lines: int = 2000, local_only: bool = False) -> bytes:
        request = remote_execution_pb2.GetJobLogRequest(
            run_id=run_id, job_id=job_id, stop_uuid=stop_uuid, log_type=log_type,
            max_lines=max_lines, local_only=local_only,
        )
        return b"".join(chunk.data for chunk in self._stub.GetJobLog(
            request, timeout=self._rpc_timeout_seconds
        ))

    def get_run_log(self, run_id: str, *, max_lines: int = 2000, local_only: bool = False) -> bytes:
        request = remote_execution_pb2.GetRunLogRequest(
            run_id=run_id, max_lines=max_lines, local_only=local_only,
        )
        return b"".join(chunk.data for chunk in self._stub.GetRunLog(
            request, timeout=self._rpc_timeout_seconds
        ))

    def get_server_resource(self) -> remote_execution_pb2.GetServerResourceResponse:
        return self._stub.GetServerResource(
            remote_execution_pb2.GetServerResourceRequest(), timeout=self._rpc_timeout_seconds
        )

    def list_run_outputs(self, run_id: str) -> remote_execution_pb2.ListRunOutputsResponse:
        return self._stub.ListRunOutputs(
            remote_execution_pb2.ListRunOutputsRequest(run_id=run_id),
            timeout=self._rpc_timeout_seconds,
        )

    def download_run_output(self, run_id: str, job_id: str):
        call = self._stub.DownloadRunOutput(
            remote_execution_pb2.DownloadRunOutputRequest(run_id=run_id, job_id=job_id),
            timeout=self._download_timeout_seconds,
        )
        # Surface missing files before the HTTP response sends its headers.
        first = next(call, None)
        metadata = dict(call.initial_metadata())
        name = metadata["file-name-bin"].decode("utf-8")
        size = int(metadata["file-size"])

        def chunks():
            if first is not None:
                yield first.content
            for chunk in call:
                yield chunk.content

        return name, size, chunks()

    def get_run_result_meta(
        self,
        *,
        run_id: str,
        result_node_id: str = "",
        result_output_name: str = "",
    ) -> remote_execution_pb2.GetRunResultMetaResponse:
        return self._stub.GetRunResultMeta(
            remote_execution_pb2.GetRunResultMetaRequest(
                run_id=run_id,
                result_node_id=result_node_id,
                result_output_name=result_output_name,
            ),
            timeout=self._rpc_timeout_seconds,
        )

    def download_result(
        self,
        *,
        run_id: str,
        result_node_id: str = "",
        result_output_name: str = "",
        target_path: str | Path,
    ) -> str:
        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        stream = self._stub.DownloadResult(
            remote_execution_pb2.DownloadResultRequest(
                run_id=run_id,
                result_node_id=result_node_id,
                result_output_name=result_output_name,
            ),
            timeout=self._download_timeout_seconds,
        )
        with target.open("wb") as fp:
            for chunk in stream:
                if chunk.content:
                    fp.write(chunk.content)
        return str(target)

    def list_directory(self, path: str):
        return self._stub.ListDirectory(
            remote_execution_pb2.ListDirectoryRequest(path=path),
            timeout=self._rpc_timeout_seconds,
        )

    def download_file(
        self,
        *,
        file_path: str,
        target_path: str | Path,
    ) -> str:
        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        stream = self._stub.DownloadFile(
            remote_execution_pb2.DownloadFileRequest(
                file_path=file_path,
            ),
            timeout=self._download_timeout_seconds,
        )
        with target.open("wb") as fp:
            for chunk in stream:
                if chunk.content:
                    fp.write(chunk.content)
        return str(target)
