"""FastAPI routes for chemical node operations."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Query

from .service import ChemicalService

router = APIRouter(prefix="/chemical", tags=["Chemical Nodes"])
_SERVICE: ChemicalService | None = None


def _serialize_node(detail, *, include_running: bool = False) -> dict:
    result = dict(detail.__dict__)
    for field in (
        "cpu_usage_percent",
        "memory_usage_percent",
        "available_memory_gb",
        "total_memory_gb",
        "memory_gb",
        "free_disk_gb",
        "used_disk_gb",
        "total_disk_gb",
    ):
        value = result.get(field)
        if value is not None:
            result[field] = round(float(value), 2)
    result["scheduling_status"] = (
        "participating" if detail.enabled else "not_participating"
    )
    result["software"] = list(detail.software_details)
    result.pop("software_details", None)
    if not include_running:
        result.pop("current_running", None)
    else:
        result["current_running"] = list(detail.current_running)
    return result


def _resolve_config_path() -> Path:
    env_path = os.getenv("CHEMICAL_CONFIG_PATH", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()

    package_dir = Path(__file__).resolve().parent
    default_path = package_dir / "config.yaml"
    if default_path.exists():
        return default_path
    return package_dir / "config.example.yaml"


def get_chemical_service() -> ChemicalService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = ChemicalService(_resolve_config_path())
    return _SERVICE


@router.get("/nodes")
async def list_nodes(
    keyword: str | None = Query(None, description="按节点名称或 IP 模糊搜索"),
    status: list[str] | None = Query(
        None, description="节点状态，可重复传参或使用逗号分隔"
    ),
    software_instance_name: str | None = Query(
        None, description="按软件实例名称模糊搜索"
    ),
    include_running: bool = Query(False),
):
    try:
        details = get_chemical_service().list_node_details(
            keyword=keyword,
            statuses=status,
            software_instance_name=software_instance_name,
            include_running=include_running,
        )
        result = [
            _serialize_node(item, include_running=include_running)
            for item in details
        ]
        statistics = {
            "node_count": len(details),
            "software_instance_total": sum(
                len(item.software_details) for item in details
            ),
            "running_instance_count": sum(
                sum(int(count) for count in item.software_instances.values())
                for item in details
            ),
            "abnormal_node_count": sum(
                1 for item in details if item.status != "healthy"
            ),
        }
        return {
            "code": 200,
            "message": "success",
            "result": result,
            "statistics": statistics,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/nodes/filter-options")
async def list_node_filter_options(
    include_disabled: bool = Query(
        False,
        description="是否包含已禁用的软件实例，默认不包含",
    ),
):
    try:
        result = get_chemical_service().list_node_filter_options(
            include_disabled=include_disabled,
        )
        return {"code": 200, "message": "success", "result": result}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/nodes/{node_name}")
async def get_node(node_name: str, include_running: bool = Query(False)):
    try:
        result = _serialize_node(
            get_chemical_service().get_node_detail(
                node_name,
                include_running=include_running,
            ),
            include_running=include_running,
        )
        return {"code": 200, "message": "success", "result": result}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/nodes/{node_name}/running-jobs")
async def list_running_jobs(node_name: str):
    try:
        result = get_chemical_service().list_running_jobs(node_name)
        return {"code": 200, "message": "success", "result": result}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.patch("/nodes/{node_name}")
async def update_node(node_name: str, payload: dict = Body(...)):
    try:
        if "description" not in payload:
            raise ValueError("description is required")
        get_chemical_service().update_description(
            node_name,
            payload.get("description") or "",
        )
        result = _serialize_node(
            get_chemical_service().get_node_detail(node_name)
        )
        return {"code": 200, "message": "success", "result": result}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/nodes/refresh")
async def refresh_nodes():
    try:
        result = [_serialize_node(item) for item in get_chemical_service().refresh()]
        return {"code": 200, "message": "success", "result": result}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/nodes/{node_name}/software-instances")
async def list_software_instances(node_name: str):
    try:
        result = get_chemical_service().list_software_instances(node_name=node_name)
        return {"code": 200, "message": "success", "result": result}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/nodes/{node_name}/software-instances")
async def add_software_instance(
    node_name: str,
    payload: dict = Body(...),
):
    try:
        software_key = payload.get("software_key")
        if not isinstance(software_key, str) or not software_key.strip():
            raise ValueError("software_key must be a non-empty string")
        instance_name = payload.get("instance_name")
        concurrency_limit = payload.get("concurrency_limit")
        if not isinstance(instance_name, str) or not instance_name.strip():
            raise ValueError("instance_name must be a non-empty string")
        if isinstance(concurrency_limit, bool) or not isinstance(concurrency_limit, int):
            raise ValueError("concurrency_limit must be an integer")
        result = get_chemical_service().add_software_instance(
            node_name,
            software_key,
            display_name=payload.get("display_name"),
            instance_name=instance_name,
            concurrency_limit=concurrency_limit,
            enabled=payload.get("enabled", True),
        )
        return {"code": 200, "message": "success", "result": result}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.patch("/nodes/{node_name}/software-instances/{instance_id}")
async def update_software_instance(
    node_name: str,
    instance_id: int,
    payload: dict = Body(...),
):
    try:
        concurrency_limit = payload.get("concurrency_limit")
        if isinstance(concurrency_limit, bool):
            raise ValueError("concurrency_limit must be an integer")
        if concurrency_limit is not None and not isinstance(concurrency_limit, int):
            raise ValueError("concurrency_limit must be an integer")
        result = get_chemical_service().update_software_instance(
            instance_id,
            node_name=node_name,
            display_name=payload.get("display_name"),
            instance_name=payload.get("instance_name"),
            concurrency_limit=concurrency_limit,
            enabled=payload.get("enabled"),
        )
        return {"code": 200, "message": "success", "result": result}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete("/nodes/{node_name}/software-instances/{instance_id}")
async def delete_software_instance(node_name: str, instance_id: int):
    try:
        get_chemical_service().delete_software_instance(
            instance_id, node_name=node_name
        )
        return {"code": 200, "message": "success", "result": None}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
