from __future__ import annotations

import argparse
import os
import time
from concurrent import futures
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Iterator

import grpc

from infra.config_loader import resolve_workspace_root

try:
    from .proto import remote_execution_pb2, remote_execution_pb2_grpc
    from .result_resolver import RemoteExecutionError
    from ..runtime.logging import get_logger
except ImportError:  # pragma: no cover - compatibility for direct script execution
    from proto import remote_execution_pb2, remote_execution_pb2_grpc
    from result_resolver import RemoteExecutionError
    from runtime.logging import get_logger

if TYPE_CHECKING:
    from .facade import RemoteExecutionFacade


_ERROR_CODE_MAP = {
    "INVALID_ARGUMENT": grpc.StatusCode.INVALID_ARGUMENT,
    "DEADLINE_EXCEEDED": grpc.StatusCode.DEADLINE_EXCEEDED,
    "LOG_NOT_FOUND": grpc.StatusCode.NOT_FOUND,
    "LOG_PENDING": grpc.StatusCode.FAILED_PRECONDITION,
    "RUN_NOT_FOUND": grpc.StatusCode.NOT_FOUND,
    "RUN_NOT_FINISHED": grpc.StatusCode.FAILED_PRECONDITION,
    "RESULT_NOT_FOUND": grpc.StatusCode.NOT_FOUND,
    "RESULT_FILE_NOT_FOUND": grpc.StatusCode.NOT_FOUND,
    "FILE_NOT_FOUND": grpc.StatusCode.NOT_FOUND,
    "FILE_OUTSIDE_WORKSPACE": grpc.StatusCode.PERMISSION_DENIED,
    "WORKSPACE_NOT_CONFIGURED": grpc.StatusCode.FAILED_PRECONDITION,
    "INTERNAL_ERROR": grpc.StatusCode.INTERNAL,
}

logger = get_logger(__name__)


class RemoteExecutionService(remote_execution_pb2_grpc.RemoteExecutionServiceServicer):
    def __init__(self, facade: "RemoteExecutionFacade | None" = None, *, chunk_size: int = 1024 * 1024):
        if facade is None:
            from .facade import RemoteExecutionFacade

            facade = RemoteExecutionFacade()
        self._facade = facade
        self._chunk_size = chunk_size

    def SubmitDag(self, request, context):
        try:
            logger.info("SubmitDag request received")
            snapshot_definition_json = getattr(request, "snapshot_definition_json", "")
            if snapshot_definition_json:
                run_id, status = self._facade.submit_dag(
                    request.dag_definition_json,
                    snapshot_definition_json=snapshot_definition_json,
                )
            else:
                run_id, status = self._facade.submit_dag(request.dag_definition_json)
            logger.info("SubmitDag completed: run_id=%s status=%s", run_id, status)
            return remote_execution_pb2.SubmitDagResponse(
                run_id=run_id,
                status=status,
                message="",
            )
        except Exception as exc:
            logger.exception("SubmitDag failed")
            self._abort(context, exc)

    def GetRunStatus(self, request, context):
        try:
            logger.debug("GetRunStatus request: run_id=%s", request.run_id)
            run_id, status, message = self._facade.get_run_status(request.run_id)
            return remote_execution_pb2.GetRunStatusResponse(
                run_id=run_id,
                status=status,
                message=message,
            )
        except Exception as exc:
            logger.exception("GetRunStatus failed: run_id=%s", request.run_id)
            self._abort(context, exc)

    def GetRunStatusDetail(self, request, context):
        try:
            detail = self._facade.get_run_status_detail(request.run_id)
            return remote_execution_pb2.GetRunStatusDetailResponse(**detail)
        except Exception as exc:
            logger.exception("GetRunStatusDetail failed: run_id=%s", request.run_id)
            self._abort(context, exc)

    def GetJobLog(self, request, context):
        yield from self._stream_log(self._facade.get_job_log, request, context)

    def GetRunLog(self, request, context):
        yield from self._stream_log(self._facade.get_run_log, request, context)

    def _stream_log(self, read, request, context):
        try:
            content = read(request, context.time_remaining())
            for offset in range(0, len(content), self._chunk_size):
                if not context.is_active():
                    return
                yield remote_execution_pb2.LogChunk(data=content[offset:offset + self._chunk_size])
        except RemoteExecutionError as exc:
            self._abort(context, exc)
        except grpc.RpcError as exc:
            context.abort(exc.code(), "child log query failed")
        except Exception:
            logger.exception("Log query failed for run %s", request.run_id)
            context.abort(grpc.StatusCode.INTERNAL, "log query failed")

    def GetServerResource(self, request, context):
        try:
            logger.debug("GetServerResource request received")
            resource = self._facade.get_server_resource()
            logger.info(
                "GetServerResource completed: cpu=%.2f memory=%.2f disk=%.2f host=%s",
                resource.cpu_cores,
                resource.memory_gb,
                resource.free_disk_gb,
                resource.hostname,
            )
            return remote_execution_pb2.GetServerResourceResponse(
                cpu_cores=resource.cpu_cores,
                cpu_usage_percent=resource.cpu_usage_percent,
                memory_usage_percent=resource.memory_usage_percent,
                available_memory_gb=resource.available_memory_gb,
                total_memory_gb=resource.total_memory_gb,
                memory_gb=resource.memory_gb,
                free_disk_gb=resource.free_disk_gb,
                used_disk_gb=resource.used_disk_gb,
                total_disk_gb=resource.total_disk_gb,
                hostname=resource.hostname,
                os_name=resource.os_name,
                os_version=resource.os_version,
            )
        except Exception as exc:
            logger.exception("GetServerResource failed")
            self._abort(context, exc)

    def GetRunResultMeta(self, request, context):
        try:
            logger.debug(
                "GetRunResultMeta request: run_id=%s result_node_id=%s result_output_name=%s",
                request.run_id,
                request.result_node_id,
                request.result_output_name,
            )
            meta = self._facade.get_run_result_meta(
                run_id=request.run_id,
                result_node_id=request.result_node_id,
                result_output_name=request.result_output_name,
            )
            return remote_execution_pb2.GetRunResultMetaResponse(
                status=meta.status,
                file_name=meta.file_name,
                file_size=meta.file_size,
                mime_type=meta.mime_type,
            )
        except Exception as exc:
            logger.exception("GetRunResultMeta failed: run_id=%s", request.run_id)
            self._abort(context, exc)

    def ListRunOutputs(self, request, context):
        try:
            files = self._facade.list_run_outputs(request.run_id)
            return remote_execution_pb2.ListRunOutputsResponse(files=files)
        except RemoteExecutionError as exc:
            self._abort(context, exc)
        except Exception:
            logger.exception("ListRunOutputs failed for run %s", request.run_id)
            context.abort(grpc.StatusCode.INTERNAL, "output query failed")

    def DownloadRunOutput(self, request, context):
        try:
            with self._facade.open_run_output(request.run_id, request.job_id) as stream:
                context.send_initial_metadata((
                    ("file-name-bin", Path(stream.name).name.encode("utf-8")),
                    ("file-size", str(os.fstat(stream.fileno()).st_size)),
                ))
                while context.is_active():
                    data = stream.read(self._chunk_size)
                    if not data:
                        break
                    yield remote_execution_pb2.DownloadResultChunk(content=data)
        except RemoteExecutionError as exc:
            self._abort(context, exc)
        except Exception:
            logger.exception("DownloadRunOutput failed for run %s", request.run_id)
            context.abort(grpc.StatusCode.INTERNAL, "output download failed")

    def DownloadResult(self, request, context) -> Iterator[remote_execution_pb2.DownloadResultChunk]:
        try:
            logger.info(
                "DownloadResult request: run_id=%s result_node_id=%s result_output_name=%s",
                request.run_id,
                request.result_node_id,
                request.result_output_name,
            )
            file_obj = self._facade.open_result_file(
                run_id=request.run_id,
                result_node_id=request.result_node_id,
                result_output_name=request.result_output_name,
            )
        except Exception as exc:
            logger.exception("DownloadResult failed to open file: run_id=%s", request.run_id)
            self._abort(context, exc)
            return

        with file_obj:
            chunk_count = 0
            while True:
                chunk = file_obj.read(self._chunk_size)
                if not chunk:
                    break
                chunk_count += 1
                yield remote_execution_pb2.DownloadResultChunk(content=chunk)
            logger.info("DownloadResult completed: run_id=%s chunks=%s", request.run_id, chunk_count)

    def ListDirectory(self, request, context):
        try:
            return remote_execution_pb2.ListDirectoryResponse(
                items=self._facade.list_directory(request.path)
            )
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid directory")
        except (FileNotFoundError, NotADirectoryError):
            context.abort(grpc.StatusCode.NOT_FOUND, "directory not found")
        except PermissionError:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "directory access denied")
        except OSError:
            context.abort(grpc.StatusCode.INTERNAL, "directory listing failed")

    def DownloadFile(
        self,
        request,
        context,
    ) -> Iterator[remote_execution_pb2.DownloadFileChunk]:
        try:
            file_path = str(request.file_path or "").strip()
            if not file_path:
                raise RemoteExecutionError("INVALID_ARGUMENT", "file_path is required")

            path = Path(file_path).expanduser().resolve()
            if not path.exists() or not path.is_file():
                raise RemoteExecutionError(
                    "FILE_NOT_FOUND",
                    f"file not found: {file_path}",
                )

            workspace_root = getattr(self._facade, "_workspace_root", None)
            if not workspace_root:
                raise RemoteExecutionError("WORKSPACE_NOT_CONFIGURED", "workspace root is not configured")

            workspace_root_path = Path(str(workspace_root)).expanduser().resolve()
            try:
                path.relative_to(workspace_root_path)
            except ValueError as exc:
                raise RemoteExecutionError(
                    "FILE_OUTSIDE_WORKSPACE",
                    f"file is outside workspace: {file_path}",
                ) from exc

            logger.info("DownloadFile request: file_path=%s", path)
            with path.open("rb") as file_obj:
                while True:
                    chunk = file_obj.read(self._chunk_size)
                    if not chunk:
                        break
                    yield remote_execution_pb2.DownloadFileChunk(content=chunk)
            logger.info("DownloadFile completed: file_path=%s", path)
        except Exception as exc:
            logger.exception("DownloadFile failed: file_path=%s", request.file_path)
            self._abort(context, exc)
            return

    def _abort(self, context, exc: Exception):
        if isinstance(exc, RemoteExecutionError):
            status_code = _ERROR_CODE_MAP.get(exc.code, grpc.StatusCode.UNKNOWN)
            context.abort(status_code, f"{exc.code}: {exc.message}")
        context.abort(grpc.StatusCode.INTERNAL, f"INTERNAL_ERROR: {exc}")


def create_server(
    *,
    facade: "RemoteExecutionFacade | None" = None,
    max_workers: int = 10,
    chunk_size: int = 1024 * 1024,
) -> grpc.Server:
    logger.info("creating remote execution grpc server: max_workers=%s chunk_size=%s", max_workers, chunk_size)
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=max_workers))
    remote_execution_pb2_grpc.add_RemoteExecutionServiceServicer_to_server(
        RemoteExecutionService(facade=facade, chunk_size=chunk_size),
        server,
    )
    return server


def serve(
    *,
    host: str = "0.0.0.0",
    port: int = 50061,
    facade: "RemoteExecutionFacade | None" = None,
    max_workers: int = 10,
) -> grpc.Server:
    server = create_server(facade=facade, max_workers=max_workers)
    server.add_insecure_port(f"{host}:{port}")
    server.start()
    logger.info("remote execution grpc server started on %s:%s", host, port)
    return server


def main() -> None:
    from .facade import RemoteExecutionFacade

    parser = argparse.ArgumentParser(description="Start the PiFlow remote execution gRPC server.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=50061)
    parser.add_argument(
        "--workspace-root",
        default=str(resolve_workspace_root()),
        help="Workspace root for DAG execution and file transfer. "
        "Defaults to config/app.yaml workspace.root.",
    )
    parser.add_argument("--user-id", default=None)
    parser.add_argument("--python-home", default=None)
    args = parser.parse_args()

    facade = RemoteExecutionFacade(
        workspace_root=args.workspace_root,
        user_id=args.user_id,
        python_home=args.python_home,
    )
    logger.info(
        "starting remote execution server with host=%s port=%s workspace_root=%s user_id=%s python_home=%s",
        args.host,
        args.port,
        args.workspace_root,
        args.user_id,
        args.python_home,
    )
    server = serve(host=args.host, port=args.port, facade=facade)
    try:
        logger.info("remote execution server is running")
        while True:
            time.sleep(60 * 60)
    except KeyboardInterrupt:
        logger.info("remote execution server shutting down")
        server.stop(grace=5)


if __name__ == "__main__":
    main()
