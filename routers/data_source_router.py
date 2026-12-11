from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from services.data_connections import (
    DataSourceProviderError,
    ProviderValidationError,
    default_registry,
    default_data_source_service,
)

log = logging.getLogger("flow.api")
router = APIRouter(tags=["Unified Data Sources"])


class DataSourceCreateRequest(BaseModel):
    type_code: str
    name: str
    config: dict[str, Any] = Field(default_factory=dict)


class DataSourceUpdateRequest(DataSourceCreateRequest):
    source_id: str


class DataSourceIdRequest(BaseModel):
    source_id: str


class DataSourceValidateRequest(BaseModel):
    type_code: str
    config: dict[str, Any] = Field(default_factory=dict)
    source_id: str | None = None


class DataSourceTypeRequest(BaseModel):
    type_code: str


class DataSourceResourceListRequest(BaseModel):
    source_id: str
    resource: str = ""
    keyword: str = ""


class DataSourceColumnsRequest(BaseModel):
    source_id: str
    table_name: str


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, ProviderValidationError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, DataSourceProviderError):
        status = 404 if getattr(exc, "code", "") == "source_not_found" else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    log.exception("unified data-source API failed")
    raise HTTPException(status_code=500, detail="unified data-source operation failed") from exc


@router.post("/data-sources/create")
async def create_data_source_api(req: DataSourceCreateRequest):
    try:
        source = default_data_source_service.create(
            type_code=req.type_code,
            name=req.name,
            config=req.config,
        )
        return {"code": 200, "result": {"source": source}}
    except Exception as exc:
        _raise_http(exc)


@router.post("/data-sources/update")
async def update_data_source_api(req: DataSourceUpdateRequest):
    try:
        source = default_data_source_service.update(
            source_id=req.source_id,
            name=req.name,
            config=req.config,
        )
        return {"code": 200, "result": {"source": source}}
    except Exception as exc:
        _raise_http(exc)


@router.post("/data-sources/delete")
async def delete_data_source_api(req: DataSourceIdRequest):
    try:
        default_data_source_service.delete(source_id=req.source_id)
        return {"code": 200, "result": {"source_id": req.source_id.strip()}}
    except Exception as exc:
        _raise_http(exc)


@router.post("/data-sources/list")
async def list_data_sources_api():
    try:
        return {
            "code": 200,
            "result": {"items": default_data_source_service.list()},
        }
    except Exception as exc:
        _raise_http(exc)


@router.post("/data-sources/detail")
async def get_data_source_detail_api(req: DataSourceIdRequest):
    try:
        return {
            "code": 200,
            "result": {"source": default_data_source_service.get(source_id=req.source_id)},
        }
    except Exception as exc:
        _raise_http(exc)


@router.post("/data-sources/validate")
async def validate_data_source_api(req: DataSourceValidateRequest):
    try:
        result = default_data_source_service.validate(
            type_code=req.type_code,
            config=req.config,
            source_id=req.source_id,
        )
        return {
            "code": 200,
            "result": {
                "valid": result.valid,
                "type_code": result.type_code,
                "source_id": result.source_id,
                "message": result.message,
                "details": dict(result.details),
                "warnings": list(result.warnings),
            },
        }
    except Exception as exc:
        _raise_http(exc)


@router.post("/data-sources/validate/by-id")
async def validate_registered_data_source_api(req: DataSourceIdRequest):
    """Validate the connection using the configuration stored for source_id."""

    try:
        result = default_data_source_service.validate_by_id(
            source_id=req.source_id,
        )
        return {
            "code": 200,
            "result": {
                "valid": result.valid,
                "type_code": result.type_code,
                "source_id": result.source_id,
                "message": result.message,
                "details": dict(result.details),
                "warnings": list(result.warnings),
            },
        }
    except Exception as exc:
        _raise_http(exc)


@router.post("/data-sources/resources/list")
async def list_data_source_resources_api(req: DataSourceResourceListRequest):
    try:
        result = default_data_source_service.list_resources(
            source_id=req.source_id,
            resource=req.resource,
            keyword=req.keyword,
        )
        return {
            "code": 200,
            "result": {
                "type_code": result.type_code,
                "source_id": result.source_id,
                "parent": result.parent,
                "next_cursor": result.next_cursor,
                "items": [
                    {
                        "name": item.name,
                        "resource": item.resource,
                        "kind": item.kind,
                        "metadata": dict(item.metadata),
                    }
                    for item in result.items
                ],
            },
        }
    except Exception as exc:
        _raise_http(exc)


@router.post("/data-sources/resources/columns")
async def list_data_source_columns_api(req: DataSourceColumnsRequest):
    try:
        columns = default_data_source_service.list_columns(
            source_id=req.source_id,
            table_name=req.table_name,
        )
        return {
            "code": 200,
            "result": {
                "source_id": req.source_id,
                "table_name": req.table_name,
                "columns": [dict(column) for column in columns],
            },
        }
    except Exception as exc:
        _raise_http(exc)


@router.post("/data-sources/types/list")
async def list_data_source_types_api():
    try:
        providers = sorted(
            default_registry.list(),
            key=lambda provider: (provider.sort_order, provider.type_code),
        )
        return {
            "code": 200,
            "result": {"items": [provider.metadata() for provider in providers]},
        }
    except Exception as exc:
        _raise_http(exc)


@router.post("/data-sources/types/detail")
async def get_data_source_type_detail_api(req: DataSourceTypeRequest):
    try:
        provider = default_registry.get(req.type_code)
        return {
            "code": 200,
            "result": {"catalog": provider.metadata()},
        }
    except Exception as exc:
        _raise_http(exc)
