"""通过进程内 MCP 客户端向 Dataset Assistant 提供只读数据集能力。

本服务同时承担两个角色：
- 智能体宿主（主 Agent + subagent）；
- MCP Server（``mcp_servers/corpus_mcp.py``）。

因此这里用 fastmcp 的内存传输 ``Client(mcp)`` 直接连接同一个 ``FastMCP`` 实例：
不走 HTTP 回环，不依赖自身端口是否可达，同时工具名 / 描述 / 入参 schema 与
对外暴露的 MCP 契约完全一致（单一事实来源在 MCP Server 侧）。

只挂载数据集助手需要的只读工具，保持 subagent 的职责与权限边界。
连接管理与 Schema 适配的公共逻辑见 ``tools/mcp_tool_bridge.py``。
"""

from __future__ import annotations

import logging
from typing import Any

from fastmcp import Client
from langchain_core.tools import StructuredTool
from pydantic import BaseModel

from tools.mcp_tool_bridge import (
    PY_SCALAR_TYPES,
    InProcessMcpClient,
    build_args_model,
    python_type,
    result_to_text,
    to_structured_tool,
)

log = logging.getLogger("flow.dataset_assistant.mcp")

# 顺序即提示词中工具的出现顺序
ALLOWED_TOOL_NAMES: tuple[str, ...] = (
    "search_corpus_datasets",
    "get_corpus_dataset_directory",
    "resolve_corpus_dataset_file",
    "preview_corpus_dataset_records",
)

# 兼容历史内部名称
_PY_SCALAR_TYPES: dict[str, Any] = PY_SCALAR_TYPES


def _mcp_server() -> Any:
    from mcp_servers.corpus_mcp import mcp

    return mcp


_CLIENT = InProcessMcpClient(_mcp_server, label="corpus mcp", logger=log)


async def get_corpus_mcp_client() -> Client:
    """获取（必要时建立）进程内 MCP 客户端连接。"""
    return await _CLIENT.get()


async def close_corpus_mcp_client() -> None:
    """关闭进程内 MCP 客户端（进程退出或测试清理时调用）。"""
    await _CLIENT.close()


def _python_type(schema: dict[str, Any] | None) -> Any:
    return python_type(schema)


def _build_args_model(tool_name: str, input_schema: dict[str, Any] | None) -> type[BaseModel]:
    """把 MCP 工具的 JSON Schema 转成 LangChain 可用的 pydantic 入参模型。"""
    return build_args_model(tool_name, input_schema, prefix="CorpusMCPArgs_")


def _result_to_text(result: Any) -> str:
    return result_to_text(result)


def _to_structured_tool(server_tool: Any) -> StructuredTool:
    return to_structured_tool(
        server_tool,
        client_getter=lambda: get_corpus_mcp_client(),
        model_prefix="CorpusMCPArgs_",
        error_prefix="数据集工具调用失败",
        logger=log,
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
