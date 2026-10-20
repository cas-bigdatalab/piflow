"""Decoupled FastAPI routes for the process-simulation property catalog.

The router exposes catalog data needed by the component/property dialog. It
does not create flowsheets or import IDAES/ThermoLib runtime objects.
"""
from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..model.core import OperatorError
from ..model.property_catalog import PropertyCatalog
from ..model.thermolib_manifest import SUPPORTED_FRONTEND_METHODS


router = APIRouter(
    prefix="/chemical/property-catalogs",
    tags=["chemical-property-catalog"],
)


class PropertySelectionRequest(BaseModel):
    components: list[str] = Field(min_length=1)
    method: str


class _CatalogService:
    """Small API-facing adapter; the catalog remains read-only and reusable."""

    def __init__(self, catalog: PropertyCatalog | None = None):
        self.catalog = catalog or PropertyCatalog.bundled()
        self._names_zh = self._load_chinese_names()

    def _load_chinese_names(self) -> dict[str, str]:
        path = self.catalog.root / "cas_names_zh.json"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return {
            str(item["cas"]): str(item["name_zh"])
            for item in payload.get("records", [])
            if item.get("cas") and item.get("name_zh")
        }

    def component_summary(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "cas": row["cas"],
            "name": row.get("name", row["cas"]),
            "name_zh": self._names_zh.get(row["cas"]),
            "formula": row.get("formula", ""),
            "family": row.get("family", ""),
            "available": True,
        }

    def matching_components(self, keyword: str | None) -> list[dict[str, Any]]:
        """Match all UI search fields, including Chinese names from the mapping."""
        rows = self.catalog.list_components()
        if not keyword or not keyword.strip():
            return rows
        needle = keyword.strip().casefold()
        return [
            row for row in rows
            if any(
                needle in str(value).casefold()
                for value in (
                    row.get("cas", ""),
                    row.get("name", ""),
                    self._names_zh.get(row["cas"], ""),
                    row.get("formula", ""),
                    row.get("family", ""),
                )
            )
        ]

    def component_detail(self, cas: str) -> dict[str, Any]:
        row = self.catalog.get_component(cas)
        result = self.component_summary(row)
        result.update({
            "properties": deepcopy(row.get("properties", {})),
            "correlations": deepcopy(row.get("correlations", {})),
        })
        return result

    def options(self) -> dict[str, Any]:
        metadata = self.catalog.metadata
        properties = []
        sample = self.catalog.list_components()[:1]
        sample_detail = self.component_detail(sample[0]["cas"]) if sample else {}
        for code, info in metadata.get("properties", {}).items():
            quantity = sample_detail.get("properties", {}).get(code) or {}
            properties.append({
                "code": code,
                "label": info.get("label", code),
                "unit": quantity.get("unit"),
            })
        correlations = [
            {"code": code, "label": info.get("label", code), "formula": info.get("formula")}
            for code, info in metadata.get("correlations", {}).items()
        ]
        methods = [
            {"code": code, "name": info.get("name", code), "supported_phases": ["Liq", "Vap"]}
            for code, info in metadata.get("methods", {}).items()
            if code in SUPPORTED_FRONTEND_METHODS
        ]
        return {
            "version": self.catalog.version,
            "name": metadata.get("name", ""),
            "source": deepcopy(metadata.get("source", {})),
            "methods": methods,
            "pure_properties": properties,
            "correlations": correlations,
        }

    def validate_selection(self, request: PropertySelectionRequest) -> dict[str, Any]:
        component_ids = list(dict.fromkeys(request.components))
        if len(component_ids) != len(request.components):
            raise OperatorError("component list contains duplicates")
        if request.method not in SUPPORTED_FRONTEND_METHODS:
            raise OperatorError(f"unsupported property method: {request.method!r}")

        details = [self.component_detail(cas) for cas in component_ids]
        required_properties = ("TC", "PC", "OMEGA", "DHFORM")
        missing_pure = [
            detail["name"] for detail in details
            if any(detail["properties"].get(key) is None for key in required_properties)
            or detail["correlations"].get("DIPPR_107") is None
            or detail["correlations"].get("Extended_Antoine") is None
        ]
        missing_pairs: list[list[str]] = []
        available_pairs = 0
        for index, first in enumerate(component_ids):
            for second in component_ids[index + 1:]:
                if self.catalog.get_binary(request.method, first, second) is None:
                    missing_pairs.append([first, second])
                else:
                    available_pairs += 1
        required_pairs = len(component_ids) * (len(component_ids) - 1) // 2
        can_build = not missing_pure and not missing_pairs
        return {
            "valid": can_build,
            "component_count": len(component_ids),
            "components": [self.component_summary(detail) for detail in details],
            "required_binary_pairs": required_pairs,
            "available_binary_pairs": available_pairs,
            "missing_binary_pairs": missing_pairs,
            "missing_pure_components": missing_pure,
            "can_build_property_package": can_build,
        }

    def advanced(self, request: PropertySelectionRequest) -> dict[str, Any]:
        validation = self.validate_selection(request)
        components = [self.component_detail(cas) for cas in request.components]
        pairs = []
        for index, first in enumerate(request.components):
            for second in request.components[index + 1:]:
                item = self.catalog.get_binary(request.method, first, second)
                if item is None:
                    pairs.append({
                        "method": request.method,
                        "components": [first, second],
                        "parameters": {},
                        "available": False,
                        "source": None,
                    })
                else:
                    pairs.append({
                        "method": request.method,
                        "components": item["components"],
                        "parameters": deepcopy(item["coefficients"]),
                        "temperature_min": deepcopy(item["temperature_min"]),
                        "temperature_max": deepcopy(item["temperature_max"]),
                        "available": True,
                        "source": item.get("source"),
                    })
        return {
            "version": self.catalog.version,
            "method": request.method,
            "components": components,
            "binary_interactions": pairs,
            "validation": validation,
        }


_SERVICE: _CatalogService | None = None


def get_property_catalog_service() -> _CatalogService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = _CatalogService()
    return _SERVICE


def _service_for_version(version: str) -> _CatalogService:
    service = get_property_catalog_service()
    if version != service.catalog.version:
        raise HTTPException(status_code=404, detail=f"unknown property catalog version: {version}")
    return service


@router.get("/{version}/components")
async def list_components(
    version: str,
    q: str | None = Query(default=None),
    family: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    service = _service_for_version(version)
    rows = service.matching_components(q)
    if family:
        rows = [row for row in rows if row.get("family") == family]
    total = len(rows)
    start = (page - 1) * page_size
    return {
        "items": [service.component_summary(row) for row in rows[start:start + page_size]],
        "page": page,
        "page_size": page_size,
        "total": total,
    }


@router.get("/{version}/options")
async def property_options(version: str):
    return _service_for_version(version).options()


@router.post("/{version}/selection/validate")
async def validate_selection(version: str, request: PropertySelectionRequest):
    try:
        return _service_for_version(version).validate_selection(request)
    except (OperatorError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{version}/advanced")
async def advanced_properties(version: str, request: PropertySelectionRequest):
    try:
        return _service_for_version(version).advanced(request)
    except (OperatorError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


__all__ = ["get_property_catalog_service", "router"]
