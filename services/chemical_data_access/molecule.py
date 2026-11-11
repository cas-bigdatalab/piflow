"""本地数据集的分子结构筛选：平铺正向条件 + 可选排除组。"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from ._vendor.molecule_cli_core.engine import Engine
from ._vendor.molecule_cli_core.models import (
    Condition,
    ExportRequest,
    FileRequest,
    Group,
    LoadRequest,
    SearchRequest,
    StructureField,
)
from .artifacts import build_temp_download, prepare_temp_dir
from .models import MoleculeSearchRequest
from .paths import resolve_workspace_path

_STRUCTURE_FIELD_FORMAT = {
    "smiles": "smiles",
    "canonicalsmiles": "smiles",
    "isomericsmiles": "smiles",
    "molecularsmiles": "smiles",
    "inchi": "inchi",
    "standardinchi": "inchi",
}


def _normalized_field_name(name: str) -> str:
    return "".join(ch for ch in name.casefold() if ch.isalnum())


def _resolve_structure_field(
    engine: Engine,
    dataset_path: Path,
    explicit: str | None,
) -> StructureField:
    """确定结构列：显式指定优先，否则自动识别并优先选择 SMILES 列。"""
    if explicit:
        field_format = _STRUCTURE_FIELD_FORMAT.get(_normalized_field_name(explicit))
        if field_format is None:
            raise ValueError(
                f"无法判断结构列格式: {explicit}，列名需包含 smiles 或 inchi"
            )
        return StructureField(name=explicit, format=field_format)

    inspection = engine.inspect_dataset(FileRequest(path=str(dataset_path)))
    candidates = inspection.structure_candidates
    if not candidates:
        raise ValueError(
            "未能识别结构列，请确认文件包含 SMILES 或 InChI 列，或用 structure_field 显式指定"
        )
    for candidate in candidates:
        if _normalized_field_name(candidate.name) == "smiles":
            return candidate
    if len(candidates) == 1:
        return candidates[0]

    names = [candidate.name for candidate in candidates]
    raise ValueError(
        f"检测到多个结构列 {names}，请用 structure_field 显式指定要使用的列"
    )


def _substructure_leaves(request: MoleculeSearchRequest) -> list[Condition]:
    leaves: list[Condition] = []
    for index, value in enumerate(request.include_motifs, 1):
        leaves.append(
            Condition(id=f"include_motif_{index}", type="substructure", format="motif", value=value)
        )
    for index, value in enumerate(request.include_smarts, 1):
        leaves.append(
            Condition(id=f"include_smarts_{index}", type="substructure", format="smarts", value=value)
        )
    for index, value in enumerate(request.include_smiles, 1):
        leaves.append(
            Condition(id=f"include_smiles_{index}", type="substructure", format="smiles", value=value)
        )
    return leaves


def _exclude_leaves(request: MoleculeSearchRequest) -> list[Condition]:
    leaves: list[Condition] = []
    for index, value in enumerate(request.exclude_motifs, 1):
        leaves.append(
            Condition(id=f"exclude_motif_{index}", type="substructure", format="motif", value=value)
        )
    for index, value in enumerate(request.exclude_smarts, 1):
        leaves.append(
            Condition(id=f"exclude_smarts_{index}", type="substructure", format="smarts", value=value)
        )
    for index, value in enumerate(request.exclude_smiles, 1):
        leaves.append(
            Condition(id=f"exclude_smiles_{index}", type="substructure", format="smiles", value=value)
        )
    return leaves


def build_expression(request: MoleculeSearchRequest):
    """按“一个正向组 + 一个可选排除组”构造引擎表达式。"""
    structural = _substructure_leaves(request)
    positive_parts: list[Any] = []
    if len(structural) == 1:
        positive_parts.append(structural[0])
    elif structural:
        positive_parts.append(
            Group(
                op=request.include_logic,
                scope="same_fragment" if request.same_fragment else "record",
                args=structural,
            )
        )

    for index, value in enumerate(request.exact_smiles, 1):
        positive_parts.append(
            Condition(id=f"exact_{index}", type="exact", format="smiles", value=value)
        )
    if request.similarity_smiles is not None:
        positive_parts.append(
            Condition(
                id="similarity",
                type="similarity",
                format="smiles",
                value=request.similarity_smiles,
                threshold=request.similarity_threshold / 100,
            )
        )

    positive = positive_parts[0] if len(positive_parts) == 1 else Group(op="and", args=positive_parts)

    excluded = _exclude_leaves(request)
    if not excluded:
        return positive
    excluded_body = excluded[0] if len(excluded) == 1 else Group(op="or", args=excluded)
    return Group(op="and", args=[positive, Group(op="not", args=[excluded_body])])


def search_molecules(
    request: MoleculeSearchRequest,
    *,
    public_base_url: str,
) -> dict[str, Any]:
    """在本地数据集上执行结构筛选并导出命中记录。"""
    dataset_path = resolve_workspace_path(request.dataset_path)
    if not dataset_path.is_file():
        raise FileNotFoundError(f"数据集文件不存在: {request.dataset_path}")

    engine = Engine()
    dataset_id: str | None = None
    try:
        structure_field = _resolve_structure_field(engine, dataset_path, request.structure_field)
        loaded = engine.load_dataset(
            LoadRequest(path=str(dataset_path), structure_field=structure_field)
        )
        dataset_id = loaded.metadata.dataset_id

        search = engine.search_molecules(
            SearchRequest(
                dataset_id=dataset_id,
                expression=build_expression(request),
                limit=1,
            )
        )

        output_dir = prepare_temp_dir()
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        file_name = (
            f"chemical-generated-{uuid.uuid4().hex[:12]}-{timestamp}.{request.output_format}"
        )
        export = engine.export_results(
            ExportRequest(
                result_id=search.result_id,
                output_path=str(output_dir / file_name),
                format=request.output_format,
                kind="analysis" if request.analyze else "records",
            )
        )
        artifact = output_dir / file_name
    finally:
        if dataset_id is not None:
            engine.release_dataset(dataset_id)

    result: dict[str, Any] = {
        **build_temp_download(artifact, public_base_url=public_base_url),
        "totalHits": search.total_hits,
        "exportedRecords": export.exported_records,
    }
    if export.summary is not None:
        result["analysis"] = export.summary.model_dump(mode="json")
    return result
