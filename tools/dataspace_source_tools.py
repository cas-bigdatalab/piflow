"""通过进程内 MCP 客户端向 Dataset Assistant 提供只读数据源浏览能力。

对应 ``mcp_servers/dataspace_mcp.py``。该服务不挂载到对外的
``/api/piflow/v1/mcp``，只供 Dataset Assistant subagent 使用，
因此 scientific agent 的工具清单不受影响。
"""

from __future__ import annotations

import logging
from typing import Any

from fastmcp import Client
from langchain_core.tools import StructuredTool

from tools.mcp_tool_bridge import InProcessMcpClient, to_structured_tool

log = logging.getLogger("flow.dataset_assistant.dataspace_mcp")

# 顺序即提示词中工具的出现顺序
ALLOWED_TOOL_NAMES: tuple[str, ...] = (
    "list_registered_data_sources",
    "get_registered_source_detail",
    "list_registered_source_directory",
)


def _mcp_server() -> Any:
    from mcp_servers.dataspace_mcp import mcp

    return mcp


_CLIENT = InProcessMcpClient(_mcp_server, label="dataspace mcp", logger=log)


async def get_dataspace_mcp_client() -> Client:
    """获取（必要时建立）进程内数据源 MCP 客户端连接。"""
    return await _CLIENT.get()


async def close_dataspace_mcp_client() -> None:
    """关闭进程内数据源 MCP 客户端（进程退出或测试清理时调用）。"""
    await _CLIENT.close()


async def build_dataspace_tools() -> list[StructuredTool]:
    """按 MCP Server 的真实定义构建只读数据源工具列表。"""
    client = await get_dataspace_mcp_client()
    server_tools = await client.list_tools()
    available = {str(tool.name): tool for tool in server_tools}

    tools: list[StructuredTool] = []
    for name in ALLOWED_TOOL_NAMES:
        server_tool = available.get(name)
        if server_tool is None:
            log.warning("dataspace mcp tool missing name=%s", name)
            continue
        tools.append(
            to_structured_tool(
                server_tool,
                client_getter=lambda: get_dataspace_mcp_client(),
                model_prefix="DataSourceMCPArgs_",
                error_prefix="数据源工具调用失败",
                logger=log,
            )
        )

    log.info("dataspace mcp tools ready count=%s names=%s", len(tools), [t.name for t in tools])
    return tools
