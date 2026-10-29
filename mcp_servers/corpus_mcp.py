"""Corpus dataset tools exposed through the in-process MCP endpoint."""

from __future__ import annotations

from functools import partial
from typing import Annotated, Any

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from services.dataset_service import (
    create_dataset_sample_download,
    get_dataset_detail,
    list_datasets,
    preview_dataset_file,
    preview_dataset_records,
    resolve_dataset_file,
)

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


def _drop_none(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


async def _call_dataset_service(function, *args, **kwargs):
    try:
        return await anyio.to_thread.run_sync(partial(function, *args, **kwargs))
    except FileNotFoundError as exc:
        raise ToolError(str(exc)) from exc
    except ValueError as exc:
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


def create_mcp_app():
    """Create the Streamable HTTP ASGI app mounted by ``server.py``."""
    return mcp.http_app(path="/", transport="streamable-http")
