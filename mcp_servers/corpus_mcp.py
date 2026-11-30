"""Corpus dataset tools exposed through the in-process MCP endpoint."""

from __future__ import annotations

from contextlib import nullcontext
from functools import partial
from typing import Annotated, Any, Literal

import anyio
from aiohttp.web_fileresponse import FileResponse
from anthropic import BaseModel
from fastmcp import FastMCP, Context
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_request
from mcp.types import CallToolResult, TextContent, Request
from pydantic import Field, ConfigDict
from starlette.responses import FileResponse as StarletteFileResponse, JSONResponse

from infra import logging
from scientific_agents.dataset_qa.artifact_storage import request_download_base, download_base_context, \
    ArtifactStorageError, local_download
from services.chemical_data_access import (
    download_compounds,
    register_file_as_dataset as register_workspace_file_as_dataset,
    search_molecules,
)
from services.chemical_data_access._vendor.pubchem_core.client import (
    APIError,
    IncompleteResult,
)
from services.chemical_data_access.models import (
    ExcludeStructure,
    IncludeStructure,
    MoleculeSearchRequest,
    NumericRange,
    PubChemDownloadRequest,
)
from services.corpus_connector_service import export_record_file, query_pubchem_records, CompoundSearchType, \
    CompoundProperty
from services.dataset_service import (
    create_dataset_sample_download,
    get_dataset_detail,
    list_datasets,
    preview_dataset_file,
    preview_dataset_records,
    resolve_dataset_file,
)
from tools import ToolResult

PUBLIC_DOWNLOAD_BASE_URL = "http://10.0.87.111:8082"


mcp = FastMCP(
    "piflow-corpus",
    version="1.0.0",
    instructions=(
        "检索和查看服务中当前可见的数据集。 "
        "当数据集 ID 未知时，请先使用 search_corpus_datasets，再请求数据集详情。"
    ),
)

_MCP_ENDPOINT_EXAMPLE = "http://172.31.3.81:8086/api/piflow/v1/mcp/"

_SEARCH_USAGE_EXAMPLE = f'''from fastmcp import Client

MCP_ENDPOINT = "{_MCP_ENDPOINT_EXAMPLE}"


async def main():
    async with Client(MCP_ENDPOINT) as client:
        result = await client.call_tool(
            "search_corpus_datasets",
            {{
                "query": "锂电池",
                "page": 1,
                "page_size": 5,
            }},
        )
        print(result)
'''

_DETAIL_USAGE_EXAMPLE = f'''from fastmcp import Client

MCP_ENDPOINT = "{_MCP_ENDPOINT_EXAMPLE}"


async def main():
    async with Client(MCP_ENDPOINT) as client:
        result = await client.call_tool(
            "get_corpus_dataset_detail",
            {{"cstr": "dataset_001"}},
        )
        print(result)
'''

_SAMPLE_USAGE_EXAMPLE = f'''from fastmcp import Client

MCP_ENDPOINT = "{_MCP_ENDPOINT_EXAMPLE}"


async def main():
    async with Client(MCP_ENDPOINT) as client:
        result = await client.call_tool(
            "sample_corpus_dataset",
            {{"cstr": "dataset_001", "size": 5}},
        )
        print(result)
'''

_DIRECTORY_USAGE_EXAMPLE = f'''from fastmcp import Client

MCP_ENDPOINT = "{_MCP_ENDPOINT_EXAMPLE}"


async def main():
    async with Client(MCP_ENDPOINT) as client:
        result = await client.call_tool(
            "get_corpus_dataset_directory",
            {{"cstr": "dataset_001"}},
        )
        print(result)
'''

_CONTENT_PREVIEW_USAGE_EXAMPLE = f'''from fastmcp import Client

MCP_ENDPOINT = "{_MCP_ENDPOINT_EXAMPLE}"


async def main():
    async with Client(MCP_ENDPOINT) as client:
        result = await client.call_tool(
            "preview_corpus_dataset_records",
            {{"cstr": "dataset_001", "count": 20}},
        )
        print(result)
'''

_RESOLVE_FILE_USAGE_EXAMPLE = f'''from fastmcp import Client

MCP_ENDPOINT = "{_MCP_ENDPOINT_EXAMPLE}"


async def main():
    async with Client(MCP_ENDPOINT) as client:
        result = await client.call_tool(
            "resolve_corpus_dataset_file",
            {{"cstr": "dataset_001"}},
        )
        print(result)
'''


_PUBHCHEM_USAGE_EXAMPLE = f'''from fastmcp import Client

MCP_ENDPOINT = "{_MCP_ENDPOINT_EXAMPLE}"


async def main():
    async with Client(MCP_ENDPOINT) as client:
        result = await client.call_tool(
            "pubchem_download_compounds",
            {{
                "include_structures": [
                    {{"mode": "substructure", "format": "smiles", "value": "c1ccccc1"}}
                ],
                "exclude_structures": [
                    {{"format": "smiles", "value": "[N+](=O)[O-]"}}
                ],
                "filters": {{"MolecularWeight": {{"min": 100, "max": 500}}}},
                "max_records": 2000,
            }},
        )
        print(result)
'''

_MOLECULE_USAGE_EXAMPLE = f'''from fastmcp import Client

MCP_ENDPOINT = "{_MCP_ENDPOINT_EXAMPLE}"


async def main():
    async with Client(MCP_ENDPOINT) as client:
        result = await client.call_tool(
            "molecule_search_compounds",
            {{
                "dataset_path": "dataset/compounds_1000.csv",
                "include_motifs": ["benzene_ring", "carboxyl"],
                "include_logic": "and",
                "same_fragment": True,
                "exclude_motifs": ["nitro"],
                "analyze": True,
            }},
        )
        print(result)
'''

_REGISTER_FILE_USAGE_EXAMPLE = f'''from fastmcp import Client

MCP_ENDPOINT = "{_MCP_ENDPOINT_EXAMPLE}"


async def main():
    async with Client(MCP_ENDPOINT) as client:
        result = await client.call_tool(
            "register_file_as_dataset",
            {{
                "file_path": "dataset/temp/chemical-generated-xxx.csv",
                "title": "苯环羧基筛选结果",
                "description": "PubChem 子结构检索结果",
            }},
        )
        print(result)
'''


def _drop_none(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


async def _call_dataset_service(function, *args, **kwargs):
    try:
        return await anyio.to_thread.run_sync(partial(function, *args, **kwargs))
    except FileNotFoundError as exc:
        raise ToolError(str(exc)) from exc
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


async def _call_chemical_service(function, *args, **kwargs):
    try:
        return await anyio.to_thread.run_sync(partial(function, *args, **kwargs))
    except (FileNotFoundError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    except (APIError, IncompleteResult) as exc:
        raise ToolError(str(exc)) from exc


def _dataset_filters(
    *,
    query: str | None,
    title: str | None,
    field: str | None,
    corpus_type: str | None,
    publisher: str | None,
    source: str | None,
    dataset_type: str | None,
    subject: str | None,
    author: str | None,
    doi: str | None,
    sources: list[str] | None,
) -> dict[str, Any]:
    if query is not None and title is not None:
        raise ToolError("query and title are mutually exclusive")
    unsupported = {
        "subject": subject,
        "author": author,
        "doi": doi,
        "sources": sources,
    }
    requested_unsupported = [
        name for name, value in unsupported.items()
        if value and (not isinstance(value, str) or value.strip())
    ]
    if requested_unsupported:
        raise ToolError(
            "本地数据集服务不支持以下筛选条件: " + ", ".join(requested_unsupported)
        )
    return _drop_none(
        {
            "keyword": query,
            "title": title,
            "field": field,
            "corpus_type": corpus_type,
            "publisher": publisher,
            "source": source,
            "dataset_type": dataset_type,
        }
    )


@mcp.tool(
    annotations={
        "title": "数据集检索",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    meta={
        "piflow": {
            "displayName": "数据集检索",
            "category": "数据集发现",
            "icon": "database-search",
            "view_type": "detail",
            "riskLevel": "low",
            "version": "1.0.0",
            "tags": ["corpus", "dataset", "search"],
            "usageExample": _SEARCH_USAGE_EXAMPLE,
        }
    },
)
async def search_corpus_datasets(
    query: Annotated[str | None, Field(description="关键词，模糊匹配标题、CSTR 和来源")] = None,
    title: Annotated[str | None, Field(description="标题关键字，模糊匹配；不能与 query 同时传入")] = None,
    field: Annotated[str | None, Field(description="领域，精确匹配")] = None,
    corpus_type: Annotated[str | None, Field(description="语料类型，精确匹配")] = None,
    publisher: Annotated[str | None, Field(description="发布方，精确匹配")] = None,
    source: Annotated[str | None, Field(description="来源，精确匹配")] = None,
    dataset_type: Annotated[str | None, Field(description="数据集类型，精确匹配")] = None,
    subject: Annotated[str | None, Field(description="本地数据集服务不支持该筛选条件")] = None,
    author: Annotated[str | None, Field(description="本地数据集服务不支持该筛选条件")] = None,
    doi: Annotated[str | None, Field(description="本地数据集服务不支持该筛选条件")] = None,
    sources: Annotated[list[str] | None, Field(description="本地数据集服务不支持该筛选条件")] = None,
    page: Annotated[int, Field(description="页码，从 1 开始", ge=1)] = 1,
    page_size: Annotated[int, Field(description="每页返回数量，默认 5 条，范围为 1 到 5；更多结果通过 page 翻页获取", ge=1, le=5)] = 5,
) -> dict[str, Any]:
    """按元数据筛选条件和分页参数检索当前可见的数据集。

    `query` 模糊匹配标题、CSTR 和来源；`field`、`corpus_type`、`publisher`、`source`、`dataset_type` 精确匹配。
    `subject`、`author`、`doi`、`sources` 暂不支持，传入非空值会明确报错。
    空结果只表示当前条件未匹配，不代表用户需求不明确或整个相关领域没有数据。
    """
    filters = _dataset_filters(
        query=query,
        title=title,
        field=field,
        corpus_type=corpus_type,
        publisher=publisher,
        source=source,
        dataset_type=dataset_type,
        subject=subject,
        author=author,
        doi=doi,
        sources=sources,
    )

    result = await _call_dataset_service(
        list_datasets,
        page=page,
        page_size=page_size,
        **filters,
    )
    return {
        "items": result["data"],
        "pagination": {
            "pageNum": result["page"],
            "pageSize": result["page_size"],
            "total": result["total"],
        },
    }


@mcp.tool(
    annotations={
        "title": "数据集详情",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    meta={
        "piflow": {
            "displayName": "数据集详情",
            "category": "数据集访问",
            "icon": "database",
            "view_type": "data",
            "riskLevel": "low",
            "version": "1.0.0",
            "tags": ["corpus", "dataset", "detail"],
            "usageExample": _DETAIL_USAGE_EXAMPLE,
        }
    },
)
async def get_corpus_dataset_detail(
    cstr: Annotated[str, Field(description="数据集 CSTR 标识")],
) -> dict[str, Any]:
    """根据数据集 CSTR 从本地数据集表获取数据集说明与元信息。

    用户希望了解某个数据集，或仅说“看看这个数据集”且上下文未指向其他操作时使用。
    文件和文件夹列表、目录结构及子目录展开由目录工具提供。
    """
    return await _call_dataset_service(get_dataset_detail, cstr)


@mcp.tool(
    annotations={
        "title": "数据集实体路径",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    meta={
        "piflow": {
            "displayName": "数据集实体路径",
            "category": "数据集访问",
            "icon": "database-file",
            "view_type": "path",
            "riskLevel": "low",
            "version": "1.0.0",
            "tags": ["corpus", "dataset", "path"],
            "usageExample": _RESOLVE_FILE_USAGE_EXAMPLE,
        }
    },
)
async def resolve_corpus_dataset_file(
    cstr: Annotated[str, Field(description="数据集 CSTR 标识")],
) -> dict[str, Any]:
    """把数据集 CSTR 解析为服务内可直接引用的实体文件相对路径。

    在 DAG 中把数据集作为输入时使用：返回值中的 `dataset_path` 可直接填入
    `dataset_stop` 的 `dataset_path` 参数；`format` / `size` 用于确认格式与大小。
    `exists=false` 表示本地实体文件尚未就绪，此时不要生成 `dataset_stop` 节点。
    路径大小写以磁盘实际文件为准，禁止自行拼接或改写返回值。
    """
    return await _call_dataset_service(resolve_dataset_file, cstr)


@mcp.tool(
    annotations={"title": "数据集采样", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    meta={"piflow": {"displayName": "数据集采样", "category": "数据集采样", "icon": "database-sample", "view_type": "url", "riskLevel": "low", "version": "1.0.0", "tags": ["corpus", "dataset", "sample"], "usageExample": _SAMPLE_USAGE_EXAMPLE}},
)
async def sample_corpus_dataset(
    cstr: Annotated[str, Field(description="数据集 CSTR 标识")],
    size: Annotated[int, Field(description="采样条数，默认 20 条", ge=1)] = 20,
) -> dict[str, Any]:
    """从本地数据集采样，并返回临时 TAR 文件下载地址。"""
    return await _call_dataset_service(
        create_dataset_sample_download,
        cstr,
        count=size,
        public_base_url=PUBLIC_DOWNLOAD_BASE_URL,
    )


@mcp.tool(
    annotations={"title": "查看数据内容", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    meta={"piflow": {"displayName": "查看数据内容", "category": "数据内容查看", "icon": "database-directory", "view_type": "directory", "riskLevel": "low", "version": "1.0.0", "tags": ["corpus", "dataset", "content"], "usageExample": _DIRECTORY_USAGE_EXAMPLE}},
)
async def get_corpus_dataset_directory(
    cstr: Annotated[str, Field(description="数据集 CSTR 标识")],
    file_id: Annotated[str | None, Field(description="要展开的目录节点 fileId；不传时获取目录根层")] = None,
    page: Annotated[int, Field(description="页码，从 1 开始", ge=1)] = 1,
    page_size: Annotated[int, Field(description="每页节点数，默认 20，最大 100", ge=1, le=100)] = 20,
) -> dict[str, Any]:
    """根据数据集 CSTR 浏览本地数据文件和归档目录。

    当前服务中的“预览”或“查看数据内容”指目录浏览，返回内容组织结构，不读取文件正文或采样记录。
    省略 file_id 获取目录根层；传入已有目录节点的 fileId 获取该节点的下一层。
    数据集简介、大小、格式、来源等元信息由详情工具提供。
    """
    return await _call_dataset_service(
        preview_dataset_file,
        cstr,
        fileld=file_id,
        page=page,
        page_size=page_size,
    )


@mcp.tool(
    annotations={"title": "读取数据集样例记录", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    meta={"piflow": {"displayName": "数据集 JSON 记录预览", "category": "数据内容查看", "icon": "database-preview", "view_type": "table", "riskLevel": "low", "version": "1.0.0", "tags": ["corpus", "dataset", "preview", "json"], "usageExample": _CONTENT_PREVIEW_USAGE_EXAMPLE}},
)
async def preview_corpus_dataset_records(
    cstr: Annotated[str, Field(description="数据集 CSTR 标识")],
    count: Annotated[int, Field(description="返回记录条数，范围 1 到 100", ge=1, le=100)] = 20,
) -> dict[str, Any]:
    """自动选择数据集中的 JSON、JSONL 或 XLSX 文件，按指定条数返回 JSON 记录。"""
    return await _call_dataset_service(preview_dataset_records, cstr, limit=count)


# @mcp.tool(
#     annotations={"title": "PubChem 化合物下载", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
#     meta={"piflow": {"displayName": "PubChem 化合物下载", "category": "数据获取", "icon": "flask-conical", "view_type": "url", "riskLevel": "medium", "version": "1.0.0", "tags": ["chemical", "pubchem", "download", "structure"], "usageExample": _PUBHCHEM_USAGE_EXAMPLE}},
# )
# async def pubchem_download_compounds(
#     include_structures: Annotated[
#         list[IncludeStructure] | None,
#         Field(description="正向结构条件列表，最多 8 个；多个条件按 include_combine 组合。相似度模式的 threshold 为 0-100 百分比整数且必填"),
#     ] = None,
#     include_combine: Annotated[
#         Literal["and", "or"],
#         Field(description="正向结构条件之间的关系：and=全部满足；or=满足任意一个"),
#     ] = "and",
#     exclude_structures: Annotated[
#         list[ExcludeStructure] | None,
#         Field(description="排除结构条件列表，最多 8 个，多个条件取并集后整体排除（NOT）；仅支持子结构匹配，format 可为 smiles/smarts"),
#     ] = None,
#     filters: Annotated[
#         dict[str, NumericRange] | None,
#         Field(description="数值属性闭区间过滤，键为 PubChem 字段名（如 MolecularWeight、XLogP、TPSA、HBondDonorCount、HeavyAtomCount、Charge），值为 {min, max}"),
#     ] = None,
#     properties: Annotated[
#         list[str] | None,
#         Field(description="需要导出的 PubChem 属性名列表；不传使用默认属性集合，传了不支持的属性名会报错"),
#     ] = None,
#     max_records: Annotated[
#         int | None,
#         Field(ge=1, le=1000000, description="最多导出记录条数，默认 10000；传 null 表示不限制（仍受 candidate_limit 约束）"),
#     ] = 10000,
#     candidate_limit: Annotated[
#         int,
#         Field(ge=1, le=1000000, description="候选集上限，默认 100000；结构搜索返回的 CID 超过该值会被截断"),
#     ] = 100000,
#     allow_partial: Annotated[
#         bool,
#         Field(description="候选集被截断或结果不完整时是否允许返回部分数据；默认 false 会直接报错"),
#     ] = False,
#     output_filename: Annotated[
#         str | None,
#         Field(description="可选输出文件名（不含目录，自动补 .csv），不传则自动生成"),
#     ] = None,
# ) -> dict[str, Any]:
#     """按结构条件与数值属性范围从 PubChem 检索化合物，并返回 CSV 临时下载地址。
#
#     语义为 `(正向结构组) MINUS (排除结构并集) AND (数值属性范围)`：
#     正向条件按 `include_combine` 做 AND/OR 组合，排除条件只支持子结构匹配并在本地做差集（NOT）。
#     相似度阈值统一使用 0-100 的百分比整数。结果写入 `workspace/dataset/temp`，24 小时后自动清理。
#     返回 `recordCount` 为实际导出条数，`extractionComplete=false` 表示结果被上限截断。
#     """
#     request = PubChemDownloadRequest(
#         include_structures=include_structures or [],
#         include_combine=include_combine,
#         exclude_structures=exclude_structures or [],
#         filters=filters or {},
#         properties=properties,
#         max_records=max_records,
#         candidate_limit=candidate_limit,
#         allow_partial=allow_partial,
#         output_filename=output_filename,
#     )
#     return await _call_chemical_service(
#         download_compounds,
#         request,
#         public_base_url=PUBLIC_DOWNLOAD_BASE_URL,
#     )


@mcp.tool(
    annotations={"title": "分子结构筛选", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    meta={"piflow": {"displayName": "分子结构筛选", "category": "数据筛选", "icon": "filter", "view_type": "url", "riskLevel": "low", "version": "1.0.0", "tags": ["chemical", "molecule", "substructure", "smarts", "filter"], "usageExample": _MOLECULE_USAGE_EXAMPLE}},
)
async def molecule_search_compounds(
    dataset_path: Annotated[
        str,
        Field(description="workspace 相对路径，指向待筛选的 CSV/JSON 文件，例如 dataset/compounds_1000.csv"),
    ],
    include_motifs: Annotated[
        list[str] | None,
        Field(description="正向内置官能团：benzene_ring、carboxyl、carboxylic_acid、carboxylate、ester、amide、hydroxyl、nitro、cyano、halogen"),
    ] = None,
    include_smarts: Annotated[list[str] | None, Field(description="正向 SMARTS 子结构条件列表")] = None,
    include_smiles: Annotated[list[str] | None, Field(description="正向 SMILES 子结构条件列表（子结构匹配，非精确匹配）")] = None,
    include_logic: Annotated[
        Literal["and", "or"],
        Field(description="正向子结构条件之间的关系：and=全部满足；or=满足任意一个"),
    ] = "and",
    same_fragment: Annotated[
        bool,
        Field(description="正向子结构条件是否必须落在同一个分子片段上；多片段盐/混合物常用 true"),
    ] = True,
    exclude_motifs: Annotated[list[str] | None, Field(description="排除的内置官能团名称，命中任意一个即排除该记录")] = None,
    exclude_smarts: Annotated[list[str] | None, Field(description="排除的 SMARTS 子结构列表，命中任意一个即排除该记录")] = None,
    exclude_smiles: Annotated[list[str] | None, Field(description="排除的 SMILES 子结构列表，命中任意一个即排除该记录")] = None,
    exact_smiles: Annotated[list[str] | None, Field(description="精确结构匹配的 SMILES 列表（规范化结构相等，不做子结构匹配）")] = None,
    similarity_smiles: Annotated[str | None, Field(description="相似度检索的参考 SMILES；传入时必须同时传入 similarity_threshold")] = None,
    similarity_threshold: Annotated[
        int | None,
        Field(ge=0, le=100, description="相似度阈值百分比，0-100 整数；Tanimoto 相似度 >= 该值。仅 similarity_smiles 使用且必填"),
    ] = None,
    structure_field: Annotated[
        str | None,
        Field(description="结构列名；不传时自动识别 smiles/inchi 列，多列结构时需显式指定"),
    ] = None,
    analyze: Annotated[
        bool,
        Field(description="是否同时计算描述符与官能团统计（分子量、logP、TPSA、命中数等）"),
    ] = True,
    output_format: Annotated[Literal["csv", "json"], Field(description="导出文件格式")] = "csv",
) -> dict[str, Any]:
    """在本地数据集上按结构条件筛选化合物，并返回命中记录的下载地址。

    筛选语义为 `(正向组) AND (NOT 排除组)`：正向子结构条件用 `include_logic` 组合，
    `same_fragment=true` 时要求这些子结构落在同一分子片段上；排除条件命中任意一个即剔除。
    输出文件写入 `workspace/dataset/temp`，24 小时后自动清理。
    返回 `totalHits` 为命中记录数，`exportedRecords` 为实际导出行数，`analysis` 为描述符与官能团统计。
    """
    request = MoleculeSearchRequest(
        dataset_path=dataset_path,
        include_motifs=include_motifs or [],
        include_smarts=include_smarts or [],
        include_smiles=include_smiles or [],
        include_logic=include_logic,
        same_fragment=same_fragment,
        exclude_motifs=exclude_motifs or [],
        exclude_smarts=exclude_smarts or [],
        exclude_smiles=exclude_smiles or [],
        exact_smiles=exact_smiles or [],
        similarity_smiles=similarity_smiles,
        similarity_threshold=similarity_threshold,
        structure_field=structure_field,
        analyze=analyze,
        output_format=output_format,
    )
    return await _call_chemical_service(
        search_molecules,
        request,
        public_base_url=PUBLIC_DOWNLOAD_BASE_URL,
    )


@mcp.tool(
    annotations={"title": "文件登记为数据集", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    meta={"piflow": {"displayName": "文件登记为数据集", "category": "数据衍生", "icon": "database-plus", "view_type": "data", "riskLevel": "medium", "version": "1.0.0", "tags": ["corpus", "dataset", "register", "chemical"], "usageExample": _REGISTER_FILE_USAGE_EXAMPLE}},
)
async def register_file_as_dataset(
    file_path: Annotated[
        str,
        Field(description="workspace 相对路径，指向要入库的单个文件，例如 dataset/temp/chemical-generated-xxx.csv"),
    ],
    title: Annotated[str | None, Field(description="数据集标题，默认使用原文件名")] = None,
    description: Annotated[str | None, Field(description="数据集描述")] = None,
) -> dict[str, Any]:
    """把 workspace 中的单个文件登记为数据集库中可浏览的数据集。

    支持 csv / xlsx / tar：保持文件原格式作为数据集实体（CSV 不会转成 xlsx），
    并同步到 RustFS，使数据集库的详情文件列表、预览与采样可用。
    登记后生成新的 CSTR，原文件保持不变。
    适合把 PubChem 下载或结构筛选产出的 CSV 固化为可复用数据集。
    """
    return await _call_chemical_service(
        register_workspace_file_as_dataset,
        file_path,
        title,
        description,
        public_base_url=PUBLIC_DOWNLOAD_BASE_URL,
    )

def _file_capability(kind, group, source, operations, inputs, outputs, *, consume=None, plan_required=False):
    label = "PubChem 化合物检索与筛选" if source == "PubChem" else "导出数据文件"
    return {"piflow": {"displayName": label, "category": "化合物发现" if source else "数据处理",
        "icon": "database-search" if source else "download", "riskLevel": "low", "version": "1.0.0",
        "tags": [group, *operations], "view_type": "url", "qa": {
        "label": label,
        "atomic": True, "object": "/resource", "plan_required": plan_required,
        "bind": {consume: ["/source_ref"]} if consume else {},
        "routing": {"group": group, "source": source, "operations": operations, "inputs": inputs, "outputs": outputs},
        "artifact": {"path": "/resource", "consume": consume, "execution_context": True, "replay_safe": True},
        "result": {"kind": kind, "requires": [{"path": "/resource/source_ref"},
            {"path": "/record_count", "test": "at_least", "value": 1}],
            "unavailable_when": [{"path": "/resource", "test": "equals", "value": None}],
            "argument_paths": {"format": "/resource/format"} if consume else {},
            "target_paths": ["/record_count"]}}}}


def _execution_context(ctx):
    request = ctx.request_context
    meta = request.meta.model_dump() if request and request.meta else {}
    return meta.get("piflow_execution", {})


def _artifact_download_context():
    # Use this transport's mount and the shared deployment-aware origin resolver.
    # Remote MCP must not inherit the QA server's unrelated public file route.
    try:
        request = get_http_request()
    except RuntimeError:
        # Keep the original QA HTTP adapter's public origin for in-process MCP.
        return nullcontext()
    base = request.url.replace(path=request.scope.get("root_path", ""), query="", fragment="")
    return download_base_context(request_download_base(str(base), request=request))



class _ToolFailure(ToolResult):
    """Preserve typed error metadata through FastMCP's result conversion."""
    def to_mcp_result(self):
        return CallToolResult(isError=True, content=self.content, _meta=self.meta)


def _artifact_error(error):
    phase = getattr(error, "phase", "storage")
    logging.getLogger("flow.corpus.artifacts").warning("Artifact storage unavailable: phase=%s", phase, exc_info=True)
    return _ToolFailure(
        content=[TextContent(type="text", text="本次结果文件尚未准备好，当前还不能提供下载。")],
        meta={"piflow": {"error_code": "artifact_unavailable", "phase": phase}})


class CompoundPropertyRange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    field: Literal["MolecularWeight", "XLogP"]
    minimum: int | float | None = None
    maximum: int | float | None = None


@mcp.tool(annotations={"title": "PubChem 化合物检索与筛选", "readOnlyHint": False,
    "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    meta=_file_capability("record_resource", "pubchem", "PubChem",
        ["similarity_search", "substructure_search", "superstructure_search", "property_filter"],
        ["SMILES", "SMARTS", "property_ranges"], ["jsonl", "record_resource"], plan_required=True))
async def query_pubchem_compounds(
    ctx: Context,
    smiles: Annotated[str | None, Field(min_length=1, max_length=4000, description="用户提供的 SMILES 原值；similarity/superstructure 必填，substructure 与 smarts 二选一，property 不填")]=None,
    similarity_threshold: Annotated[int, Field(ge=1, le=100, description="仅 similarity 使用：PubChem 二维 Tanimoto 百分比下限，默认 80；其他模式不要设置。结果不提供每条相似度分数")]=80,
    filters: Annotated[list[CompoundPropertyRange] | None, Field(max_length=8, description="AND 数值范围，至少一个上下限且包含边界。MolecularWeight:g/mol；XLogP:计算值；TPSA:Å²；Complexity:复杂度；Charge:整数形式电荷。缺失值不通过指定条件")]=None,
    limit: Annotated[int | None, Field(ge=1, le=20000, description="筛选后期望条数；不是最低交付条数。省略时处理本次候选直到完成或预算截止，不承诺全库穷尽")]=None,
    search_type: Annotated[CompoundSearchType, Field(description="similarity=相似分子(默认)；substructure=结果包含输入结构；superstructure=输入分子包含结果结构；property=仅按数值属性检索，filters 必填")]="similarity",
    smarts: Annotated[str | None, Field(min_length=1, max_length=4000, description="仅 substructure 使用的 SMARTS 模式，与 smiles 二选一；保留用户原值")]=None,
    properties: Annotated[list[CompoundProperty] | None, Field(max_length=6, description="所需结果属性列及顺序。支持 MolecularFormula、MolecularWeight、XLogP、TPSA、Complexity、Charge；始终保留 CID、SMILES。省略保持原默认 MolecularWeight/XLogP；MolecularFormula 不能作数值筛选")]=None,
) -> dict[str, Any]:
    """从 PubChem 按结构、属性或两者组合检索化合物，不检索数据集目录。

    工具内部批量获取属性、筛选、按 CID 去重并保存 JSONL；不是让模型逐条计算。
    properties 控制输出列；filters 所需的额外属性仅参与筛选。仅输出字段缺失保留空值并统计。
    返回 resource、record_count、target_count/target_met、statistics、coverage、stop_reason。
    任意数量的合格结果均可交付；不足目标不改条件重搜，截断不代表数据源穷尽。
    需要 CSV 时将 resource 引用交给 export_dataset；不要重跑检索或调用随机采样。
    文件写入有副作用，使用调用方签名的 _meta.piflow_execution 进行身份、期限和重放校验；不是模型参数。
    """
    try:
        rules = [value.model_dump(exclude_unset=True) for value in filters] if filters is not None else None
        with _artifact_download_context():
            return await anyio.to_thread.run_sync(partial(query_pubchem_records, smiles,
                similarity_threshold, rules, limit, search_type=search_type, smarts=smarts,
                properties=properties, execution=_execution_context(ctx)))
    except (ArtifactStorageError, OSError) as exc:
        return _artifact_error(exc)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError("本次结果文件暂未准备完成，已有查询条件已保留") from exc


@mcp.tool(annotations={"title": "导出数据文件", "readOnlyHint": False,
    "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    meta=_file_capability("exported_file", "data_processing", "", ["export"],
        ["record_resource"], ["csv", "jsonl"], consume="source_ref"))
async def export_dataset(
    ctx: Context,
    source_ref: Annotated[str, Field(min_length=1, max_length=4000, description="本服务已生成 resource 中的 source_ref 原值；QA 可以用其产物对象绑定。不是 artifact_id、文件路径或自行构造的 URL")],
    format: Literal["csv", "jsonl"]="csv",
) -> dict[str, Any]:
    """将已取得的结构化记录资源导出为 CSV 或 JSONL；与原数据来源无关。

    本期接收本服务签发的资源引用，不接受任意文件路径或外部 URL，不执行额外检索/筛选。
    原文件保留，返回 resource、downloadUrl、record_count 和继承的筛选统计。
    同一源文件与格式复用已校验的导出，刷新下载地址不重新检索。需签名执行上下文，同查询工具。
    """
    try:
        with _artifact_download_context():
            return await anyio.to_thread.run_sync(partial(export_record_file, source_ref, format,
                execution=_execution_context(ctx)))
    except (ArtifactStorageError, OSError) as exc:
        return _artifact_error(exc)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        raise ToolError("本次导出文件暂未准备完成，已取得的数据仍可继续使用") from exc


@mcp.custom_route("/artifacts/{token}/{name}", methods=["GET"], include_in_schema=False)
async def download_artifact(request: Request):
    """Download capability, separate from model tools and arbitrary file paths."""
    headers = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
               "X-Content-Type-Options": "nosniff"}
    try:
        path, name, fmt = await anyio.to_thread.run_sync(partial(local_download,
            request.path_params["token"], request.path_params["name"], 64 * 1024 * 1024))
        return StarletteFileResponse(path, filename=name, headers=headers,
            media_type="text/csv; charset=utf-8" if fmt == "csv" else "application/x-ndjson")
    except ArtifactStorageError:
        logging.getLogger("flow.corpus.artifacts").warning("Artifact download unavailable", exc_info=True)
        return JSONResponse({"message": "结果文件暂不可下载，您可以返回对话继续获取。"}, status_code=503, headers=headers)
    except FileNotFoundError:
        return JSONResponse({"message": "当前结果文件不可用，您可以返回对话重新获取。"}, status_code=404, headers=headers)
    except ValueError:
        return JSONResponse({"message": "下载链接已过期或无效，请返回对话获取新的链接。"}, status_code=403, headers=headers)

def create_mcp_app():
    """Create the Streamable HTTP ASGI app mounted by ``server.py``."""
    return mcp.http_app(path="/", transport="streamable-http")
