from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, logger
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from starlette.background import BackgroundTask

from infra.config_loader import get_cross_domain_nodes
from security.auth_dependency import get_current_user
from services.dag_runtime_service import (
    get_dag_execution_type,
    get_dag_task_identity_by_process_id,
    get_dag_run_detail,
    get_cross_domain_run_status,
    get_cross_domain_definition_snapshot,
    get_dag_run_definition_snapshot,
    create_dag_run_output_archive,
    get_dag_run_executions,
    get_dag_run_progress,
    get_dag_runtime_process_status_counts,
    get_dag_runtime_processes,
    get_stop_log_paths_by_job_id,
    get_stop_log_content_by_job_id,
    get_dag_run_log_content,
    get_stop_output_path_by_job_id,
    is_dag_task_owned_by_user,
    run_dag_task,
    stop_dag_run,
)
from services.piflow_batch_service import get_batch_dag_status, submit_batch_dag
from schemas.dag.batch_runtime_schema import BatchDagSubmitRequest

router = APIRouter(tags=["DAG Runtime"])


@router.get("/dag/runtime/cross-domain/nodes")
def list_cross_domain_nodes(current_user=Depends(get_current_user)):
    return {"code": 200, "message": "success", "result": get_cross_domain_nodes()}


@router.get("/dag/runtime/cross-domain/files/list")
def list_cross_domain_files(node_name: str, path: str = "/", current_user=Depends(get_current_user)):
    from contextlib import closing
    from pathlib import PurePosixPath

    import grpc
    from piflow_engine.cn.piflow.remote.client import RemoteExecutionClient

    node = next((n for n in get_cross_domain_nodes() if n.node_name == node_name), None)
    if node is None:
        raise HTTPException(404, "cross-domain node not found")
    try:
        with closing(RemoteExecutionClient(node.remote_grpc_target)) as client:
            listing = client.list_directory(path)
    except grpc.RpcError as exc:
        code, detail = {
            grpc.StatusCode.INVALID_ARGUMENT: (400, "invalid directory"),
            grpc.StatusCode.PERMISSION_DENIED: (403, "directory access denied"),
            grpc.StatusCode.NOT_FOUND: (404, "directory not found"),
            grpc.StatusCode.UNAVAILABLE: (503, "execution node unavailable"),
            grpc.StatusCode.DEADLINE_EXCEEDED: (504, "directory query timed out"),
        }.get(exc.code(), (502, "remote directory query failed"))
        raise HTTPException(code, detail) from exc

    current = PurePosixPath("/") / path
    items = [
        {
            "name": item.name,
            "type": "directory" if item.is_directory else "file",
            "path": str(current / item.name),
            "size": None if item.is_directory else item.size,
            "file_path": None if item.is_directory else item.file_path,
        }
        for item in listing.items
    ]
    return {"code": 200, "message": "success", "result": {
        "node_name": node.node_name, "remote_grpc_target": node.remote_grpc_target,
        "path": str(current), "items": items,
    }}


@router.get("/dag/runtime/cross-domain/execution/definition")
def get_cross_domain_execution_definition_api(
    process_id: str,
    current_user=Depends(get_current_user),
):
    result = get_cross_domain_definition_snapshot(process_id=process_id)
    if result is None:
        raise HTTPException(404, "cross-domain definition snapshot not found")
    if not is_dag_task_owned_by_user(
        dag_task_id=result["dag_task_id"], user_id=current_user["user_id"]
    ):
        raise HTTPException(403, "no permission to access this dag run")
    return {"message": "success", "result": result, "code": 200}


@router.get("/dag/runtime/cross-domain/execution/status")
async def get_cross_domain_execution_status_api(
    process_id: str,
    current_user=Depends(get_current_user),
):
    try:
        result = get_cross_domain_run_status(process_id=process_id)
        if result is None:
            raise HTTPException(status_code=404, detail=f"cross-domain run not found: {process_id}")
        if not is_dag_task_owned_by_user(
            dag_task_id=result.get("dag_task_id") or "",
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to access this dag run")
        return {"message": "success", "result": result, "code": 200}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/dag/runtime/batch/run")
async def run_batch_dag_runtime_api(
    req: BatchDagSubmitRequest,
    current_user=Depends(get_current_user),
):
    try:
        result = submit_batch_dag(
            definition_id=req.definition_id,
            input_dir=req.input_dir,
            user_id=current_user["user_id"],
            max_parallel=req.max_parallel,
            retry_count=req.retry_count,
            stop_on_failure=req.stop_on_failure,
            output_dir=req.output_dir,
        )
        return {"message": "success", "result": result, "code": 200}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/dag/runtime/batch/status")
async def get_batch_dag_runtime_status_api(
    batch_id: str,
    current_user=Depends(get_current_user),
):
    result = get_batch_dag_status(
        batch_id=batch_id,
        user_id=current_user["user_id"],
    )
    if result is None:
        raise HTTPException(status_code=404, detail=f"batch not found: {batch_id}")
    return {"message": "success", "result": result, "code": 200}


@router.post("/dag/runtime/run")
async def run_dag_runtime_api(
    current_user=Depends(get_current_user),
    dag_task_id: str = Body(..., description="任务id"),
):
    try:
        if not is_dag_task_owned_by_user(
            dag_task_id=dag_task_id,
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to run this dag task")
        result = run_dag_task(
            create_user_id=current_user["user_id"],
            dag_task_id=dag_task_id,
        )
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dag/runtime/execution/type")
def get_dag_execution_type_api(process_id: str, current_user=Depends(get_current_user)):
    try:
        result = get_dag_execution_type(process_id=process_id, user_id=current_user["user_id"])
    except PermissionError as exc:
        raise HTTPException(403, "no permission to access this dag run") from exc
    if result is None:
        raise HTTPException(404, "piflow run not found")
    return {"code": 200, "message": "success", "result": result}


@router.get("/dag/runtime/execution/detail")
async def get_dag_runtime_execution_detail_api(
    process_id: str,
    current_user=Depends(get_current_user),
):
    try:
        identity = get_dag_task_identity_by_process_id(process_id=process_id)
        if identity is None:
            raise HTTPException(status_code=404, detail=f"piflow run not found: {process_id}")
        if not is_dag_task_owned_by_user(
            dag_task_id=identity["dag_task_id"],
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to access this dag run")
        result = get_dag_run_detail(process_id=process_id)
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dag/runtime/execution/definition")
async def get_dag_runtime_execution_definition_api(
    process_id: str,
    current_user=Depends(get_current_user),
):
    try:
        identity = get_dag_task_identity_by_process_id(process_id=process_id)
        if identity is None:
            raise HTTPException(status_code=404, detail=f"piflow run not found: {process_id}")
        if not is_dag_task_owned_by_user(
            dag_task_id=identity["dag_task_id"],
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to access this dag run")
        result = get_dag_run_definition_snapshot(process_id=process_id)
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dag/runtime/execution/download")
async def download_dag_runtime_outputs_api(
    process_id: str,
    current_user=Depends(get_current_user),
):
    try:
        identity = get_dag_task_identity_by_process_id(process_id=process_id)
        if identity is None:
            raise HTTPException(status_code=404, detail=f"piflow run not found: {process_id}")
        if not is_dag_task_owned_by_user(
            dag_task_id=identity["dag_task_id"],
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to download this dag run")

        archive_path, download_name = create_dag_run_output_archive(process_id=process_id)
        return FileResponse(
            path=archive_path,
            filename=download_name,
            media_type="application/zip",
            background=BackgroundTask(archive_path.unlink, missing_ok=True),
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/dag/runtime/execution/log")
async def get_dag_runtime_execution_log_api(
    process_id: str,
    current_user=Depends(get_current_user),
):
    try:
        identity = get_dag_task_identity_by_process_id(process_id=process_id)
        if identity is None:
            raise HTTPException(status_code=404, detail=f"piflow run not found: {process_id}")
        if not is_dag_task_owned_by_user(
            dag_task_id=identity["dag_task_id"],
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to access this dag run log")

        result = get_dag_run_log_content(process_id=process_id, max_lines=2000)
        if result is None:
            raise HTTPException(status_code=404, detail=f"piflow run not found: {process_id}")
        return PlainTextResponse(
            content=result["content"],
            media_type="text/plain",
            headers={
                "Content-Disposition": 'inline; filename="flow.log"',
                "X-Log-Line-Count": str(result["line_count"]),
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/dag/runtime/execution/progress")
async def get_dag_runtime_execution_progress_api(
    process_id: str,
    current_user=Depends(get_current_user),
):
    try:
        identity = get_dag_task_identity_by_process_id(process_id=process_id)
        if identity is None:
            raise HTTPException(status_code=404, detail=f"piflow run not found: {process_id}")
        if not is_dag_task_owned_by_user(
            dag_task_id=identity["dag_task_id"],
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to access this dag run")
        result = get_dag_run_progress(process_id=process_id)
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dag/runtime/executions")
async def get_dag_runtime_executions_api(
    current_user=Depends(get_current_user),
    dag_task_id: str = "",
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
):
    try:
        if not dag_task_id:
            raise HTTPException(status_code=400, detail="dag_task_id is required")
        if not is_dag_task_owned_by_user(
            dag_task_id=dag_task_id,
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to access this dag task")
        result = get_dag_run_executions(
            dag_task_id=dag_task_id,
            page=page,
            page_size=page_size,
            status=status,
        )
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dag/runtime/processes")
async def get_dag_runtime_processes_api(
    current_user=Depends(get_current_user),
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
    run_type: str | None = None,
    dag_task_id: str | None = None,
    running_only: bool | None = None,
    keyword: str | None = None,
):
    try:
        result = get_dag_runtime_processes(
            page=page,
            page_size=page_size,
            status=status,
            run_type=run_type,
            dag_task_id=dag_task_id,
            running_only=running_only,
            keyword=keyword,
            user_id=current_user["user_id"],
        )
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dag/runtime/processes/status-counts")
async def get_dag_runtime_process_status_counts_api(
    current_user=Depends(get_current_user),
    dag_task_id: str | None = None,
    keyword: str | None = None,
):
    try:
        if dag_task_id and not is_dag_task_owned_by_user(
            dag_task_id=dag_task_id,
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to access this dag task")
        result = get_dag_runtime_process_status_counts(
            dag_task_id=dag_task_id,
            keyword=keyword,
            user_id=current_user["user_id"],
        )
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/dag/runtime/stop")
async def stop_dag_runtime_api(
    current_user=Depends(get_current_user),
    process_id: str = Body(..., description="运行实例ID"),
):
    try:
        identity = get_dag_task_identity_by_process_id(process_id=process_id)
        if identity is None:
            raise HTTPException(status_code=404, detail=f"piflow run not found: {process_id}")
        if not is_dag_task_owned_by_user(
            dag_task_id=identity["dag_task_id"],
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to stop this dag run")
        result = stop_dag_run(process_id=process_id, run_progress=identity)
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dag/runtime/stop/log-paths")
async def get_dag_runtime_stop_log_paths_api(
    job_id: str,
    current_user=Depends(get_current_user),
):
    try:
        result = get_stop_log_paths_by_job_id(job_id=job_id)
        if result is None:
            raise HTTPException(status_code=404, detail=f"piflow stop job not found: {job_id}")
        if not is_dag_task_owned_by_user(
            dag_task_id=result["dag_task_id"],
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to access this stop log")
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/dag/runtime/stop/output-path")
async def get_dag_runtime_stop_output_path_api(
    job_id: str,
    current_user=Depends(get_current_user),
):
    try:
        result = get_stop_output_path_by_job_id(job_id=job_id)
        if result is None:
            raise HTTPException(status_code=404, detail=f"piflow stop job not found: {job_id}")
        if not is_dag_task_owned_by_user(
            dag_task_id=result["dag_task_id"],
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to access this stop output")
        return {
            "message": "success",
            "result": result,
            "code": 200,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


async def _get_stop_log_content_response(
    *,
    job_id: str,
    log_type: str,
    current_user,
):
    try:
        result = get_stop_log_content_by_job_id(
            job_id=job_id,
            log_type=log_type,
            max_lines=2000,
        )
        if result is None:
            raise HTTPException(status_code=404, detail=f"piflow stop job not found: {job_id}")
        if not is_dag_task_owned_by_user(
            dag_task_id=result["dag_task_id"],
            user_id=current_user["user_id"],
        ):
            raise HTTPException(status_code=403, detail="no permission to access this stop log")

        return PlainTextResponse(
            content=result["content"],
            media_type="text/plain",
            headers={
                "Content-Disposition": f'inline; filename="{result["file_name"]}"',
                "X-Log-Line-Count": str(result["line_count"]),
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/dag/runtime/stop/business-log")
async def get_dag_runtime_stop_business_log_api(
    job_id: str,
    current_user=Depends(get_current_user),
):
    return await _get_stop_log_content_response(
        job_id=job_id,
        log_type="business",
        current_user=current_user,
    )


@router.get("/dag/runtime/stop/stdout-log")
async def get_dag_runtime_stop_stdout_log_api(
    job_id: str,
    current_user=Depends(get_current_user),
):
    return await _get_stop_log_content_response(
        job_id=job_id,
        log_type="stdout",
        current_user=current_user,
    )


@router.get("/dag/runtime/stop/stderr-log")
async def get_dag_runtime_stop_stderr_log_api(
    job_id: str,
    current_user=Depends(get_current_user),
):
    return await _get_stop_log_content_response(
        job_id=job_id,
        log_type="stderr",
        current_user=current_user,
    )


def _cross_domain_log_response(process_id, current_user, log_type, stop_uuid=None, job_id=None):
    import grpc
    from services.dag_runtime_service import get_cross_domain_log_content

    try:
        content = get_cross_domain_log_content(
            process_id=process_id, user_id=current_user["user_id"], log_type=log_type,
            stop_uuid=stop_uuid, job_id=job_id,
        )
    except LookupError as exc:
        raise HTTPException(404, "cross-domain run or stop not found") from exc
    except PermissionError as exc:
        raise HTTPException(403, "no permission to access this dag run log") from exc
    except grpc.RpcError as exc:
        if exc.code() == grpc.StatusCode.FAILED_PRECONDITION:
            return PlainTextResponse("", status_code=204, headers={"X-Log-Line-Count": "0"})
        code, message = {
            grpc.StatusCode.INVALID_ARGUMENT: (400, "invalid log parameters"),
            grpc.StatusCode.NOT_FOUND: (404, "run, job or log file not found"),
            grpc.StatusCode.PERMISSION_DENIED: (403, "log access denied"),
            grpc.StatusCode.DEADLINE_EXCEEDED: (504, "log query timed out"),
            grpc.StatusCode.UNAVAILABLE: (503, "execution node unavailable"),
        }.get(exc.code(), (502, "remote log query failed"))
        raise HTTPException(code, message) from exc

    filename = "stop.log" if log_type == "business" else f"{log_type}.log"
    return PlainTextResponse(content, headers={
        "Content-Disposition": f'inline; filename="{filename}"',
        "X-Log-Line-Count": str(len(content.splitlines())),
        "Cache-Control": "no-store",
    })


@router.get("/dag/runtime/cross-domain/execution/log", response_class=PlainTextResponse)
def cross_domain_run_log(process_id: str, current_user=Depends(get_current_user)):
    return _cross_domain_log_response(process_id, current_user, "flow")


@router.get("/dag/runtime/cross-domain/stop/business-log", response_class=PlainTextResponse)
def cross_domain_business_log(process_id: str, stop_uuid: str, job_id: str, current_user=Depends(get_current_user)):
    return _cross_domain_log_response(process_id, current_user, "business", stop_uuid, job_id)


@router.get("/dag/runtime/cross-domain/stop/stdout-log", response_class=PlainTextResponse)
def cross_domain_stdout_log(process_id: str, stop_uuid: str, job_id: str, current_user=Depends(get_current_user)):
    return _cross_domain_log_response(process_id, current_user, "stdout", stop_uuid, job_id)


@router.get("/dag/runtime/cross-domain/stop/stderr-log", response_class=PlainTextResponse)
def cross_domain_stderr_log(process_id: str, stop_uuid: str, job_id: str, current_user=Depends(get_current_user)):
    return _cross_domain_log_response(process_id, current_user, "stderr", stop_uuid, job_id)


def _output_client(process_id: str, current_user=Depends(get_current_user)):
    from services.dag_runtime_service import get_cross_domain_output_client

    try:
        client = get_cross_domain_output_client(process_id=process_id, user_id=current_user["user_id"])
    except LookupError as exc:
        raise HTTPException(404, "cross-domain run not found") from exc
    except PermissionError as exc:
        raise HTTPException(403, "no permission to access this dag run") from exc
    try:
        yield client
    finally:
        # Request-scoped dependency stays open until streaming completes or disconnects.
        client.close()


def _output_error(exc):
    import grpc

    code, message = {
        grpc.StatusCode.INVALID_ARGUMENT: (400, "invalid run or job ID"),
        grpc.StatusCode.NOT_FOUND: (404, "output not found for this run and job"),
        grpc.StatusCode.PERMISSION_DENIED: (403, "output access denied"),
        grpc.StatusCode.DEADLINE_EXCEEDED: (504, "output request timed out"),
        grpc.StatusCode.UNAVAILABLE: (503, "execution node unavailable"),
    }.get(exc.code(), (502, "remote output request failed"))
    return HTTPException(code, message)


@router.get("/dag/runtime/cross-domain/execution/outputs")
def cross_domain_outputs(process_id: str, client=Depends(_output_client)):
    import grpc

    try:
        response = client.list_run_outputs(process_id)
    except grpc.RpcError as exc:
        raise _output_error(exc) from exc
    files = [
        {"job_id": item.job_id, "stop_name": item.stop_name,
         "file_name": item.file_name, "file_size": item.file_size}
        for item in response.files
    ]
    return {"code": 200, "message": "success", "result": {"process_id": process_id, "files": files}}


@router.get("/dag/runtime/cross-domain/execution/output/download", response_class=StreamingResponse)
def download_cross_domain_output(process_id: str, job_id: str, client=Depends(_output_client)):
    import grpc
    from urllib.parse import quote

    try:
        name, size, chunks = client.download_run_output(process_id, job_id)
    except grpc.RpcError as exc:
        raise _output_error(exc) from exc
    return StreamingResponse(chunks, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
        "Content-Length": str(size),
        "Cache-Control": "no-store",
    })
