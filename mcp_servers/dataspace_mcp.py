"""只读数据源浏览 MCP 服务（Dataset Assistant 专属）。

职责边界：
- ``corpus_mcp`` 负责数据集（CSTR）与语料内容；
- 本服务只负责已登记数据源（S3 / MySQL / Dataspace）的清单、配置概要与目录/表清单。

不读取文件内容，不创建/修改/删除任何数据源配置，也不返回任何凭证。
"""

from __future__ import annotations

from functools import partial
from typing import Annotated, Any, Literal

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from services.data_connections.providers.dataspace_source import DataspaceSource
from services.data_connections.providers.mysql_source import MysqlSource
from services.data_connections.providers.s3_source import S3Source
from services.data_connections.registry import default_registry

SMALL_ENTRY_LIMIT = 200
MAX_ENTRY_LIMIT = 1000

_SOURCE_TYPES = ("s3", "mysql", "dataspace")
_LISTERS = (
    ("s3", default_registry.get("s3").list_sources),
    ("mysql", default_registry.get("mysql").list_sources),
    ("dataspace", default_registry.get("dataspace").list_sources),
)


mcp = FastMCP(
    "piflow-dataspace",
    version="1.0.0",
    instructions=(
        "只读浏览当前用户可访问的已登记数据源（S3 / MySQL / Dataspace）："
        "先用 list_registered_data_sources 获取 source_id，再查看详情或目录。"
        "不返回凭证，不读取文件内容。数据集（CSTR）请使用 piflow-corpus 服务。"
    ),
)


async def _call(function: Any, *args: Any, **kwargs: Any) -> Any:
    """在线程池中执行同步数据源服务调用，避免阻塞事件循环。"""
    try:
        return await anyio.to_thread.run_sync(partial(function, *args, **kwargs))
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(f"数据源服务调用失败: {exc}") from exc


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


def _join_root(*parts: str) -> str:
    return "/".join(part.strip("/") for part in parts if str(part or "").strip())


def _safe_size(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_str(value: Any) -> str:
    return str(value or "").strip()


def _find_source(source_id: str) -> tuple[str, Any]:
    normalized = _safe_str(source_id)
    if not normalized:
        raise ToolError("source_id 不能为空")
    for type_code, lister in _LISTERS:
        for source in lister():
            if _safe_str(source.source_id) == normalized:
                return type_code, source
    raise ToolError(
        f"未找到数据源: {normalized}。"
        "请先调用 list_registered_data_sources 获取有效的 source_id，禁止编造。"
    )


def _summarize(type_code: str, source: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "source_id": source.source_id,
        "name": source.name,
        "type_code": type_code,
        "type": type_code,
    }
    if isinstance(source, S3Source):
        item.update(
            {
                "bucket": source.bucket,
                "base_prefix": source.base_prefix,
                "endpoint": source.endpoint,
                "secure": bool(source.secure),
            }
        )
    elif isinstance(source, MysqlSource):
        item.update(
            {
                "host": source.host,
                "port": source.port,
                "database_name": source.database_name,
                "address": source.address,
                "charset": source.charset,
                "ssl_enabled": bool(source.ssl_enabled),
            }
        )
    elif isinstance(source, DataspaceSource):
        item.update(
            {
                "base_url": source.base_url,
                "space_name": source.space_name,
                "space_id": source.space_id,
                "root_path": source.root_path,
            }
        )
    item["created_at"] = _iso(getattr(source, "created_at", None))
    item["updated_at"] = _iso(getattr(source, "updated_at", None))
    return item


def _detail(type_code: str, source: Any) -> dict[str, Any]:
    item = _summarize(type_code, source)
    if isinstance(source, S3Source):
        item["root"] = _join_root(source.bucket, source.base_prefix)
        item["credential_configured"] = bool(source.access_key and source.secret_key)
    elif isinstance(source, MysqlSource):
        item["root"] = f"{source.host}:{source.port}/{source.database_name}"
        item["credential_configured"] = bool(source.username and source.password)
        item["username"] = source.username
    elif isinstance(source, DataspaceSource):
        item["root"] = source.root_path
        item["credential_configured"] = bool(source.ftp_user and source.ftp_password)
    return item


def _normalize_dataspace_entries(
    raw_entries: list[dict[str, Any]],
    current_path: str,
) -> list[dict[str, Any]]:
    base = _safe_str(current_path).strip("/")
    entries: list[dict[str, Any]] = []
    for raw in raw_entries:
        if not isinstance(raw, dict):
            continue
        name = _safe_str(raw.get("name"))
        if not name:
            continue
        raw_type = _safe_str(raw.get("type")).lower()
        if raw_type in {"dir", "directory"}:
            entry_type = "directory"
        elif raw_type == "file":
            entry_type = "file"
        else:
            entry_type = "unknown"
        entries.append(
            {
                "name": name,
                "path": f"{base}/{name}" if base else name,
                "type": entry_type,
                "size": None if entry_type == "directory" else _safe_size(raw.get("size")),
                "last_modified": raw.get("modify"),
            }
        )
    entries.sort(key=lambda item: (item["type"] != "directory", item["name"]))
    return entries


def _mysql_entries(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries = [
        {
            "name": _safe_str(table.get("table_name")),
            "path": _safe_str(table.get("table_name")),
            "type": "table",
            "size": None,
            "last_modified": None,
            "table_type": _safe_str(table.get("table_type")),
        }
        for table in tables
        if _safe_str(table.get("table_name"))
    ]
    entries.sort(key=lambda item: item["name"])
    return entries


def _limit_entries(
    entries: list[dict[str, Any]],
    limit: int,
) -> tuple[list[dict[str, Any]], bool]:
    normalized_limit = max(1, min(int(limit), MAX_ENTRY_LIMIT))
    return entries[:normalized_limit], len(entries) > normalized_limit


@mcp.tool(
    annotations={
        "title": "数据源列表",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    meta={
        "piflow": {
            "displayName": "数据源列表",
            "category": "数据源发现",
            "icon": "database",
            "view_type": "list",
            "riskLevel": "low",
            "version": "1.0.0",
            "tags": ["datasource", "s3", "mysql", "dataspace"],
        }
    },
)
async def list_registered_data_sources(
    source_type: Annotated[
        Literal["s3", "mysql", "dataspace"] | None,
        Field(description="按数据源类型过滤；不传表示返回全部类型"),
    ] = None,
) -> dict[str, Any]:
    """列出当前用户可访问的已登记数据源（S3 / MySQL / Dataspace）。

    返回每个数据源的 ``source_id``、名称、类型和根位置概要，**不包含任何凭证**。
    用户询问"我都有哪些数据源"时先调用本工具；后续详情与目录查询都必须使用
    这里返回的 ``source_id``，禁止编造。
    数据集（CSTR）不在本工具范围内，请使用数据集服务。
    """
    normalized_type = _safe_str(source_type).lower() or None
    if normalized_type is not None and normalized_type not in _SOURCE_TYPES:
        raise ToolError(
            f"不支持的 source_type: {normalized_type}，可选值: {', '.join(_SOURCE_TYPES)}"
        )

    items: list[dict[str, Any]] = []
    for type_code, lister in _LISTERS:
        if normalized_type is not None and type_code != normalized_type:
            continue
        sources = await _call(lister)
        items.extend(_summarize(type_code, source) for source in sources)

    return {"items": items, "total": len(items)}


@mcp.tool(
    annotations={
        "title": "数据源详情",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    meta={
        "piflow": {
            "displayName": "数据源详情",
            "category": "数据源发现",
            "icon": "database-settings",
            "view_type": "detail",
            "riskLevel": "low",
            "version": "1.0.0",
            "tags": ["datasource", "detail"],
        }
    },
)
async def get_registered_source_detail(
    source_id: Annotated[
        str,
        Field(description="数据源 ID，必须来自 list_registered_data_sources 的返回结果"),
    ],
) -> dict[str, Any]:
    """查看单个数据源的配置概要与根位置。

    S3 返回 bucket / base_prefix，MySQL 返回 host / port / database_name，
    Dataspace 返回 space_name / root_path。凭证只以 ``credential_configured``
    布尔值表示，不返回 access_key、secret_key、password 等敏感信息。
    """
    type_code, source = await _call(_find_source, source_id)
    return _detail(type_code, source)


@mcp.tool(
    annotations={
        "title": "数据源目录",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    meta={
        "piflow": {
            "displayName": "数据源目录",
            "category": "数据源访问",
            "icon": "folder-tree",
            "view_type": "directory",
            "riskLevel": "low",
            "version": "1.0.0",
            "tags": ["datasource", "directory", "list"],
        }
    },
)
async def list_registered_source_directory(
    source_id: Annotated[
        str,
        Field(description="数据源 ID，必须来自 list_registered_data_sources 的返回结果"),
    ],
    path: Annotated[
        str,
        Field(description="相对数据源根目录的路径；空串表示根目录。MySQL 下作为表名关键字过滤"),
    ] = "",
    limit: Annotated[
        int,
        Field(description="最多返回的条目数，默认 200，范围 1~1000", ge=1, le=MAX_ENTRY_LIMIT),
    ] = SMALL_ENTRY_LIMIT,
) -> dict[str, Any]:
    """列出数据源某一层的目录、文件或表（只读，不读取文件内容）。

    - S3：返回指定前缀下的目录与文件，``path`` 相对数据源根目录；
    - Dataspace：返回 FTP 目录下的条目，``path`` 相对数据源根目录；
    - MySQL：返回库内表清单，``path`` 作为表名关键字过滤。

    返回的 ``entries`` 统一为 ``name / path / type / size / last_modified``，
    其中 ``type`` 取值 ``directory``、``file``、``table`` 或 ``unknown``。
    结果被截断时 ``truncated=true``，可缩小 ``path`` 范围或继续分页式浏览。
    需要后续处理文件时，必须原样使用返回的 ``source_id`` 与 ``path``。
    """
    normalized_path = _safe_str(path).strip("/")
    type_code, source = await _call(_find_source, source_id)

    if type_code == "s3":
        result = await _call(
            default_registry.get("s3").list_resources,
            {},
            resource=normalized_path,
            source_id=source_id,
        )
        entries = [{"name": item.name, "path": item.resource, "type": item.kind, **dict(item.metadata)} for item in result.items]
        root = _join_root(source.bucket, source.base_prefix)
        name = source.name
        current_path = normalized_path
    elif type_code == "dataspace":
        result = await _call(
            default_registry.get("dataspace").list_resources,
            {},
            resource=normalized_path,
            source_id=source_id,
        )
        entries = _normalize_dataspace_entries(
            [{"name": item.name, "path": item.resource, "type": item.kind, **dict(item.metadata)} for item in result.items],
            normalized_path,
        )
        root = source.root_path
        name = source.name
        current_path = normalized_path
    else:
        result = await _call(default_registry.get("mysql").list_resources, {}, keyword=normalized_path, source_id=source_id)
        entries = _mysql_entries([dict(item.metadata, table_name=item.name) for item in result.items])
        root = source.database_name
        name = source.name
        current_path = ""

    limited_entries, truncated = _limit_entries(entries, limit)
    return {
        "source_id": _safe_str(source_id),
        "source_type": type_code,
        "name": name,
        "root": root,
        "path": current_path,
        "entries": limited_entries,
        "total": len(entries),
        "truncated": truncated,
    }
