"""通过进程内 MCP 客户端向 Dataset Assistant 提供只读数据集能力。

本服务同时承担两个角色：
- 智能体宿主（主 Agent + subagent）；
- MCP Server（``mcp_servers/corpus_mcp.py``）。

因此这里用 fastmcp 的内存传输 ``Client(mcp)`` 直接连接同一个 ``FastMCP`` 实例：
不走 HTTP 回环，不依赖自身端口是否可达，同时工具名 / 描述 / 入参 schema 与
对外暴露的 MCP 契约完全一致（单一事实来源在 MCP Server 侧）。

只挂载数据集助手需要的只读工具，保持 subagent 的职责与权限边界。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional

from fastmcp import Client
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field, create_model

log = logging.getLogger("flow.dataset_assistant.mcp")

# 顺序即提示词中工具的出现顺序
ALLOWED_TOOL_NAMES: tuple[str, ...] = (
    "search_corpus_datasets",
    "resolve_corpus_dataset_file",
    "preview_corpus_dataset_records",
)

_PY_SCALAR_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "object": dict,
}

# 进程内单例；状态按事件循环绑定，切换循环时重建
_STATE: dict[str, Any] = {"client": None, "loop": None, "lock": None}


def _mcp_server() -> Any:
    from mcp_servers.corpus_mcp import mcp

    return mcp


async def get_corpus_mcp_client() -> Client:
    """获取（必要时建立）进程内 MCP 客户端连接。"""
    loop = asyncio.get_running_loop()
    client = _STATE["client"]
    if client is not None and _STATE["loop"] is loop:
        return client

    if client is not None:
        # 事件循环已切换（测试 / 多线程），旧连接不可复用，直接丢弃
        _STATE["client"] = None
        _STATE["lock"] = None

    lock = _STATE["lock"]
    if lock is None:
        lock = asyncio.Lock()
        _STATE["lock"] = lock

    async with lock:
        current = _STATE["client"]
        if current is not None:
            return current
        current = Client(_mcp_server())
        await current.__aenter__()
        _STATE["client"] = current
        _STATE["loop"] = loop
        log.info("corpus mcp client connected (in-process)")
        return current


async def close_corpus_mcp_client() -> None:
    """关闭进程内 MCP 客户端（进程退出或测试清理时调用）。"""
    client = _STATE.get("client")
    _STATE.update({"client": None, "loop": None, "lock": None})
    if client is None:
        return
    try:
        await client.__aexit__(None, None, None)
    except Exception:
        log.warning("corpus mcp client close failed", exc_info=True)


def _python_type(schema: dict[str, Any] | None) -> Any:
    if not isinstance(schema, dict):
        return Any

    raw_type = schema.get("type")
    if isinstance(raw_type, list):
        raw_type = next((item for item in raw_type if item != "null"), None)
    if raw_type is None and isinstance(schema.get("anyOf"), list):
        branches = [item for item in schema["anyOf"] if isinstance(item, dict)]
        branch = next(
            (item for item in branches if item.get("type") not in (None, "null")),
            branches[0] if branches else {},
        )
        raw_type = branch.get("type")

    if raw_type == "array":
        item_type = _python_type(schema.get("items"))
        return list[item_type] if item_type is not Any else list

    return _PY_SCALAR_TYPES.get(raw_type, Any)


def _build_args_model(tool_name: str, input_schema: dict[str, Any] | None) -> type[BaseModel]:
    """把 MCP 工具的 JSON Schema 转成 LangChain 可用的 pydantic 入参模型。"""
    schema = input_schema if isinstance(input_schema, dict) else {}
    properties = schema.get("properties") or {}
    required = set(schema.get("required") or [])

    fields: dict[str, Any] = {}
    for key, prop in properties.items():
        prop = prop if isinstance(prop, dict) else {}
        description = str(prop.get("description") or "")
        field_type = _python_type(prop)
        if key in required:
            fields[key] = (field_type, Field(..., description=description))
        else:
            fields[key] = (
                Optional[field_type],
                Field(default=prop.get("default"), description=description),
            )

    model_name = "CorpusMCPArgs_" + re.sub(r"[^0-9a-zA-Z_]", "_", tool_name)
    return create_model(model_name, **fields)  # type: ignore[call-overload]


def _result_to_text(result: Any) -> str:
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "data", None)
    if structured is not None:
        return json.dumps(structured, ensure_ascii=False)

    contents = getattr(result, "content", None) or []
    texts = [str(getattr(item, "text", "") or "") for item in contents]
    return "\n".join(text for text in texts if text).strip()


def _to_structured_tool(server_tool: Any) -> StructuredTool:
    name = str(getattr(server_tool, "name", "") or "").strip()
    description = str(getattr(server_tool, "description", "") or "").strip() or name
    input_schema = (
        getattr(server_tool, "inputSchema", None)
        or getattr(server_tool, "input_schema", None)
        or {}
    )
    args_schema = _build_args_model(name, input_schema)

    async def _call(**kwargs: Any) -> str:
        payload = {key: value for key, value in kwargs.items() if value is not None}
        try:
            client = await get_corpus_mcp_client()
            result = await client.call_tool(name, payload)
        except Exception as exc:  # 工具级失败不抛给 Agent，转为可读文本让其自行收尾
            log.warning("corpus mcp tool failed name=%s error=%s", name, exc)
            return f"数据集工具调用失败（{name}）：{exc}"
        return _result_to_text(result)

    return StructuredTool(
        name=name,
        description=description,
        args_schema=args_schema,
        coroutine=_call,
    )


async def build_corpus_dataset_tools() -> list[StructuredTool]:
    """按 MCP Server 的真实定义构建只读数据集工具列表。"""
    client = await get_corpus_mcp_client()
    server_tools = await client.list_tools()
    available = {str(tool.name): tool for tool in server_tools}

    tools: list[StructuredTool] = []
    for name in ALLOWED_TOOL_NAMES:
        server_tool = available.get(name)
        if server_tool is None:
            log.warning("corpus mcp tool missing name=%s", name)
            continue
        tools.append(_to_structured_tool(server_tool))

    log.info("corpus mcp tools ready count=%s names=%s", len(tools), [t.name for t in tools])
    return tools
