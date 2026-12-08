"""BDBE tools using shared QA capability and result contracts."""
from __future__ import annotations

from functools import partial
import json
import logging
from typing import Annotated, Any

import anyio
from fastmcp import Context
from fastmcp.exceptions import ToolError
from pydantic import Field

from services.bdbe_service import (BdbeEmptyResult, BdbeUpstreamError,
    download_genbank_file, get_db_indexes, get_metadata_detail, metadata_detail,
    metadata_page, query_metadata)
from mcp_servers.corpus_mcp import (_artifact_download_context, _artifact_error,
    _execution_context, mcp)
from mcp_servers.errors import http_error, upstream_error
from scientific_agents.dataset_qa.artifact_storage import ArtifactStorageError


log = logging.getLogger("flow.bdbe_mcp")


def _metadata(title, operation, view, **contract):
    return {"piflow": {"displayName": title, "category": "BDBE", "icon": "database",
        "view_type": view, "riskLevel": "low", "version": "1.1.0", "tags": ["bdbe", operation],
        "qa": {"label": title, "routing": {"group": "bdbe", "source": "BDBE",
            "operations": [operation], "inputs": [], "outputs": []}, **contract}}}


def _upstream_tool_error(exc):
    log.warning("BDBE request failed: status=%s detail=%s", exc.status_code, exc)
    if exc.status_code is None:
        return upstream_error(exc, str(exc))
    return http_error(exc.status_code, str(exc), retry_after=exc.retry_after)


_SOURCE = [{"path": "/source", "test": "equals", "value": "BDBE"}]


def _log_genbank_result(result: dict[str, Any]) -> dict[str, Any]:
    """Log the complete tool result before returning it to the MCP caller."""
    log.info(
        "download_bdbe_genbank result=%s",
        json.dumps(result, ensure_ascii=False, sort_keys=True, default=str),
    )
    return result


@mcp.tool(
    annotations={"title": "BDBE 数据检索", "readOnlyHint": True, "destructiveHint": False,
        "idempotentHint": True, "openWorldHint": True},
    meta=_metadata("BDBE 数据检索", "search", "table", collection="/items", name_paths=["/title"],
        search={"query": "term", "page": "page", "page_size": "pagesize", "total": "/pagination/total",
            "identity": ["/source", "/db", "/id"], "identity_mode": "composite"},
        result={"kind": "metadata_candidates", "requires": [{"path": "/items"}]}),
)
async def search_bdbe_metadata(
    db: Annotated[str, Field(min_length=1, max_length=200, description="必填的 BDBE 数据库标识；使用用户指定或数据库索引工具确认的值，不自行默认数据库")],
    term: Annotated[str | None, Field(max_length=500, description="可选关键词；用户仅浏览指定数据库时省略，有关键词条件时保留用户原词")] = None,
    page: Annotated[int, Field(ge=1, description="页码，从 1 开始")] = 1,
    pagesize: Annotated[int, Field(ge=1, le=1000, description="每页数量，默认 5；按需分页，避免一次获取大量长文本")] = 5,
    genome_next: Annotated[str | None, Field(alias="genomeNext", max_length=200, description="上游明确提供的 Genome 聚合分页参数；通常省略，不自行生成")] = None,
    language: Annotated[str, Field(max_length=20, description="BDBE 返回语言，默认 ch")] = "ch",
    userid: Annotated[str, Field(max_length=100, description="BDBE 用户标识，默认 1")] = "1",
    sessionid: Annotated[str | None, Field(max_length=500, description="上游明确提供的会话标识；通常省略，不使用 QA 会话 ID 代替")] = None,
) -> dict[str, Any]:
    """在 BDBE 检索元数据候选，返回 items 和 pagination，不读取实体文件。

    db 必填；仅浏览数据库有哪些数据时，只传 db 并按需分页，不补造关键词。
    同时提供 db 和 term 时，在指定数据库内按关键词检索。term 为空时不发送关键词条件。
    数据库未明确时，先通过数据库索引信息定位；仍不能确定时请用户选择，不默认使用 BIE。
    items 保留 source、db、sdi、id、title、description、raw；存在真实 Accession 时才有 accessions。
    BDBE 记录可能是项目、序列或其他元数据，不一定是可下载数据集。total=null 表示总量未知。
    详情使用记录的 db 与 sdi；GenBank 下载把记录的 accessions（源字段 Accession）传入 dataids，不能使用元数据记录 id 替代。
    本工具不执行分子结构相似度计算、性质区间筛选或文件格式导出。
    """
    db = db.strip()
    log.info(
        "search_bdbe_metadata params=%s",
        {
            "term": term,
            "db": db,
            "page": page,
            "pagesize": pagesize,
            "genomeNext": genome_next,
            "language": language,
            "userid": userid,
            "sessionid_provided": bool(sessionid),
        },
    )

    def run():
        raw = query_metadata(term=term, db=db, page=page, pagesize=pagesize, genome_next=genome_next, language=language, userid=userid, sessionid=sessionid)
        return metadata_page(raw, db=db, page=page, pagesize=pagesize)
    try:
        return await anyio.to_thread.run_sync(run)
    except BdbeUpstreamError as exc:
        return _upstream_tool_error(exc)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(
    annotations={"title": "BDBE 数据详情", "readOnlyHint": True, "destructiveHint": False,
        "idempotentHint": True, "openWorldHint": True},
    meta=_metadata("BDBE 数据详情", "detail", "data", atomic=True, object="/item", name_paths=["/title"],
        bind={"db": ["/db"], "sdi": ["/sdi"]}, identity_paths=["/source", "/db"], input_checks=_SOURCE,
        result={"kind": "metadata_detail", "requires": [{"path": "/item"}],
            "unavailable_when": [{"path": "/item", "test": "equals", "value": None}],
            "argument_paths": {"db": "/item/db", "sdi": "/item/sdi"}}),
)
async def get_bdbe_metadata_detail(
    db: Annotated[str, Field(min_length=1, max_length=200, description="用户明确提供或已选 BDBE 记录中的 db 原值")],
    sdi: Annotated[str, Field(min_length=1, max_length=500, description="已选 BDBE 记录中的 sdi/SDI；不是 UID、CSTR 或 Accession")],
    fmt: Annotated[str | None, Field(max_length=100, description="上游支持的详情表示格式；通常省略，不是下载文件的导出格式")] = None,
    itype: Annotated[str | None, Field(max_length=100, description="上游明确支持的数据项类型；通常省略")] = None,
    sessionid: Annotated[str | None, Field(max_length=500, description="上游明确提供的会话标识；通常省略")] = None,
) -> dict[str, Any]:
    """读取已定位 BDBE 记录的详细元数据，返回 status 与 item。

    已有 db 和 sdi 时直接查询，不重复检索。item 保留真实标识、标题和完整 raw 元数据。
    item=null 表示本次没有取得详情，不代表检索候选不存在。详情不是文件正文或目录。
    """
    def run():
        raw = get_metadata_detail(db=db, sdi=sdi, fmt=fmt, itype=itype, sessionid=sessionid)
        return metadata_detail(raw, db=db, sdi=sdi)
    try:
        return await anyio.to_thread.run_sync(run)
    except BdbeUpstreamError as exc:
        return _upstream_tool_error(exc)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(
    annotations={"title": "BDBE 数据库索引信息", "readOnlyHint": True, "destructiveHint": False,
        "idempotentHint": True, "openWorldHint": True},
    meta=_metadata("BDBE 数据库索引信息", "db_indexes", "table"),
)
async def get_bdbe_db_indexes(
    sdi: Annotated[str | None, Field(max_length=200, description="可选的数据库/SDI 标识；传入后仅查询该 SDI 对应的 Elasticsearch index，例如 ACT")] = None,
    sessionid: Annotated[str | None, Field(max_length=500, description="上游明确提供的会话标识；通常省略")] = None,
) -> Any:
    """获取 BDBE 数据库（SDI）与 Elasticsearch index 的对应信息。

    直接代理 BDBE ``/bioservice/meta/db_indexes`` 接口；可用 ``sdi`` 筛选数据库，
    ``sessionid`` 仅作为上游会话 Cookie 传递。保留上游返回结构，不根据字段名猜测数据库或 index 的映射关系。
    """
    try:
        return await anyio.to_thread.run_sync(partial(get_db_indexes, sdi=sdi, sessionid=sessionid))
    except BdbeUpstreamError as exc:
        return _upstream_tool_error(exc)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(
    annotations={"title": "BDBE GenBank 下载", "readOnlyHint": False, "destructiveHint": False,
        "idempotentHint": True, "openWorldHint": True},
    meta=_metadata("BDBE GenBank 下载", "download", "url", atomic=True,
        bind={"dataids": ["/accessions"]}, input_checks=_SOURCE,
        artifact={"path": "/resource", "kind": "file", "execution_context": True, "replay_safe": True},
        result={"kind": "file_artifact", "requires": [
            {"path": "/resource/source_ref"}, {"path": "/downloadUrl"},
            {"path": "/resource/format", "test": "equals", "value": "gbff"}],
            "unavailable_when": [{"path": "/status", "test": "equals", "value": "empty"}]}),
)
async def download_bdbe_genbank(
    ctx: Context,
    dataids: Annotated[
        Annotated[str, Field(min_length=1, max_length=10000)] |
        Annotated[list[Annotated[str, Field(min_length=1, max_length=500)]], Field(min_length=1, max_length=1000)],
        Field(description="核酸序列的 Accession；从已选记录的 accessions 绑定，也可使用用户明确提供的 Accession。保留原值及版本号；支持单个字符串、字符串列表或英文逗号分隔。不能使用元数据记录的 id、sdi、UID 或 CSTR 替代")],
    sessionid: Annotated[str | None, Field(max_length=500, description="上游明确提供的会话标识；通常省略")] = None,
) -> dict[str, Any]:
    """下载并保存 BDBE GenBank 文件，返回 MCP artifact 下载链接。

    仅用于核酸序列 GenBank 下载，不是通用元数据导出或任意数据集下载。
    dataids 使用 Accession；已有 accessions 时直接下载。所选记录缺少 accessions 时，可先用 db 与 sdi 查询详情补充。
    详情仍未提供时，说明该记录暂缺 GenBank 下载标识，请用户补充 Accession 或选择其他记录，不从其他标识推导。
    文件由服务端流式下载并保存到受保护的 artifact 存储，返回本服务生成的 downloadUrl。
    同一执行请求可复用已发布文件；不向调用方暴露 BDBE 源站的会话信息。
    """
    try:
        with _artifact_download_context():
            result = await anyio.to_thread.run_sync(partial(
                download_genbank_file,
                dataids,
                sessionid,
                execution=_execution_context(ctx),
            ))
        return _log_genbank_result(result)
    except BdbeEmptyResult as exc:
        return _log_genbank_result({
            "status": "empty",
            "name": "BDBE GenBank 下载结果",
            "format": "gbff",
            "message": "上游未返回文件内容，未生成下载链接。",
            "query": {"dataids": exc.dataids},
        })
    except BdbeUpstreamError as exc:
        return _upstream_tool_error(exc)
    except (ArtifactStorageError, OSError) as exc:
        log.warning("BDBE GenBank artifact unavailable", exc_info=True)
        return _artifact_error(exc)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
