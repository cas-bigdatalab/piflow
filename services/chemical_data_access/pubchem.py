"""PubChem 化合物条件下载：正向结构组合 + 数值属性范围 + 排除组差集。"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

from ._vendor.pubchem_core.download import download
from ._vendor.pubchem_core.fields import DEFAULT_PROPERTIES
from ._vendor.pubchem_core.models import DownloadQuery, StructureQuery
from ._vendor.pubchem_core.models import NumericRange as CoreNumericRange
from .artifacts import build_temp_download, prepare_temp_dir
from .models import PubChemDownloadRequest

_SAFE_FILE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


def _structure_queries(request: PubChemDownloadRequest) -> list[StructureQuery]:
    queries = []
    for structure in request.include_structures:
        payload: dict[str, Any] = {
            "mode": structure.mode,
            "format": structure.format,
            "value": structure.value,
        }
        if structure.mode == "similarity":
            payload["threshold"] = structure.threshold
        queries.append(StructureQuery(**payload))
    return queries


def _exclude_queries(request: PubChemDownloadRequest) -> list[StructureQuery]:
    return [
        StructureQuery(mode="substructure", format=structure.format, value=structure.value)
        for structure in request.exclude_structures
    ]


def _output_file_name(request: PubChemDownloadRequest) -> str:
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    if not request.output_filename:
        return f"chemical-generated-{uuid.uuid4().hex[:12]}-{timestamp}.csv"

    stem = _SAFE_FILE_NAME.sub("-", request.output_filename.strip()).strip(".-")
    if not stem:
        raise ValueError("output_filename 不合法，请使用字母、数字、下划线或中划线")
    if not stem.casefold().endswith(".csv"):
        stem = f"{stem}.csv"
    return stem


def download_compounds(
    request: PubChemDownloadRequest,
    *,
    public_base_url: str,
) -> dict[str, Any]:
    """执行 PubChem 条件检索并把结果写入临时 CSV。"""
    query = DownloadQuery(
        structures=_structure_queries(request),
        combine=request.include_combine,
        filters={
            name: CoreNumericRange(min=bounds.min, max=bounds.max)
            for name, bounds in request.filters.items()
        },
        properties=(
            request.properties if request.properties is not None else DEFAULT_PROPERTIES.copy()
        ),
        max_records=request.max_records,
        candidate_limit=request.candidate_limit,
        allow_partial=request.allow_partial,
    )

    output_dir = prepare_temp_dir()
    output_path = output_dir / _output_file_name(request)
    if output_path.exists():
        raise ValueError(f"输出文件已存在，请换一个 output_filename: {output_path.name}")

    manifest = download(query, output_path, exclude=_exclude_queries(request))
    return {
        **build_temp_download(output_path, public_base_url=public_base_url),
        "recordCount": manifest["exported_records"],
        "extractionComplete": manifest["extraction_complete"],
    }
