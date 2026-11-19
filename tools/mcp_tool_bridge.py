"""进程内 MCP 客户端与 LangChain 工具适配的公共实现。

多个子 agent 专属 MCP Server（``corpus_mcp``、``dataspace_mcp``）共用同一套
连接管理、JSON Schema 转 pydantic 入参模型以及结果序列化逻辑，避免复制。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Optional

from fastmcp import Client
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field, create_model

PY_SCALAR_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "object": dict,
}


class InProcessMcpClient:
    """按事件循环绑定的进程内 MCP 客户端单例。"""

    def __init__(
        self,
        server_loader: Callable[[], Any],
        *,
        label: str,
        logger: logging.Logger,
    ) -> None:
        self._server_loader = server_loader
        self._label = label
        self._log = logger
        self._state: dict[str, Any] = {"client": None, "loop": None, "lock": None}

    async def get(self) -> Client:
        loop = asyncio.get_running_loop()
        client = self._state["client"]
        if client is not None and self._state["loop"] is loop:
            return client

        if client is not None:
            # 事件循环已切换（测试 / 多线程），旧连接不可复用，直接丢弃
            self._state.update({"client": None, "loop": None, "lock": None})

        lock = self._state["lock"]
        if lock is None:
            lock = asyncio.Lock()
            self._state["lock"] = lock

        async with lock:
            current = self._state["client"]
            if current is not None:
                return current
            current = Client(self._server_loader())
            await current.__aenter__()
            self._state["client"] = current
            self._state["loop"] = loop
            self._log.info("%s client connected (in-process)", self._label)
            return current

    async def close(self) -> None:
        client = self._state.get("client")
        self._state.update({"client": None, "loop": None, "lock": None})
        if client is None:
            return
        try:
            await client.__aexit__(None, None, None)
        except Exception:
            self._log.warning("%s client close failed", self._label, exc_info=True)


def python_type(schema: dict[str, Any] | None) -> Any:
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
        item_type = python_type(schema.get("items"))
        return list[item_type] if item_type is not Any else list

    return PY_SCALAR_TYPES.get(raw_type, Any)


def build_args_model(
    tool_name: str,
    input_schema: dict[str, Any] | None,
    *,
    prefix: str,
) -> type[BaseModel]:
    """把 MCP 工具的 JSON Schema 转成 LangChain 可用的 pydantic 入参模型。"""
    import re

    schema = input_schema if isinstance(input_schema, dict) else {}
    properties = schema.get("properties") or {}
    required = set(schema.get("required") or [])

    fields: dict[str, Any] = {}
    for key, prop in properties.items():
        prop = prop if isinstance(prop, dict) else {}
        description = str(prop.get("description") or "")
        field_type = python_type(prop)
        if key in required:
            fields[key] = (field_type, Field(..., description=description))
        else:
            fields[key] = (
                Optional[field_type],
                Field(default=prop.get("default"), description=description),
            )

    model_name = prefix + re.sub(r"[^0-9a-zA-Z_]", "_", tool_name)
    return create_model(model_name, **fields)  # type: ignore[call-overload]


def result_to_text(result: Any) -> str:
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "data", None)
    if structured is not None:
        return json.dumps(structured, ensure_ascii=False)

    contents = getattr(result, "content", None) or []
    texts = [str(getattr(item, "text", "") or "") for item in contents]
    return "\n".join(text for text in texts if text).strip()


def to_structured_tool(
    server_tool: Any,
    *,
    client_getter: Callable[[], Any],
    model_prefix: str,
    error_prefix: str,
    logger: logging.Logger,
) -> StructuredTool:
    name = str(getattr(server_tool, "name", "") or "").strip()
    description = str(getattr(server_tool, "description", "") or "").strip() or name
    input_schema = (
        getattr(server_tool, "inputSchema", None)
        or getattr(server_tool, "input_schema", None)
        or {}
    )
    args_schema = build_args_model(name, input_schema, prefix=model_prefix)

    async def _call(**kwargs: Any) -> str:
        payload = {key: value for key, value in kwargs.items() if value is not None}
        try:
            client = await client_getter()
            result = await client.call_tool(name, payload)
        except Exception as exc:  # 工具级失败不抛给 Agent，转为可读文本让其自行收尾
            logger.warning("%s name=%s error=%s", error_prefix, name, exc)
            return f"{error_prefix}（{name}）：{exc}"
        return result_to_text(result)

    return StructuredTool(
        name=name,
        description=description,
        args_schema=args_schema,
        coroutine=_call,
    )
