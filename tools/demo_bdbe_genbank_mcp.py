"""Call the BDBE GenBank MCP tool with three data IDs.

Usage:
    PYTHONPATH=. python3 tools/demo_bdbe_genbank_mcp.py

Override the MCP endpoint when the service is deployed elsewhere:
    MCP_ENDPOINT=https://example.com/api/piflow/v1/mcp/ \
        PYTHONPATH=. python3 tools/demo_bdbe_genbank_mcp.py
"""

from __future__ import annotations

import asyncio
import json
import os
from uuid import uuid4
from typing import Any

from fastmcp import Client
from scientific_agents.dataset_qa.artifacts import execution_metadata


MCP_ENDPOINT = os.getenv(
    "MCP_ENDPOINT",
    "http://172.31.3.81:8086/api/piflow/v1/mcp/",
)
DATA_IDS = ["LG294917", "LG295383", "ET044815"]


def render_result(result: Any) -> Any:
    """Convert FastMCP result objects into JSON-friendly output when possible."""
    if hasattr(result, "model_dump"):
        return result.model_dump(mode="json")
    if isinstance(result, (dict, list, str, int, float, bool)) or result is None:
        return result
    return str(result)


async def main() -> None:
    signing_key = os.getenv("DATASET_QA_ARTIFACT_SIGNING_KEY", "").strip()
    if not signing_key:
        raise RuntimeError(
            "调用下载类 MCP 工具需要执行凭据。请设置与 MCP 服务端一致的 "
            "DATASET_QA_ARTIFACT_SIGNING_KEY，不要把密钥写入代码或命令历史。"
        )

    arguments = {"dataids": DATA_IDS}
    execution_meta = execution_metadata(
        os.getenv("MCP_USER", "mcp-demo-user"),
        os.getenv("MCP_REQUEST_ID", "bdbe-genbank-" + uuid4().hex),
        arguments,
        300,
        secret=signing_key,
    )

    async with Client(MCP_ENDPOINT) as client:
        available = await client.list_tools()
        tool_names = {tool.name for tool in available}
        if "download_bdbe_genbank" not in tool_names:
            raise RuntimeError(
                "MCP tool download_bdbe_genbank is not available; "
                f"available tools: {sorted(tool_names)}"
            )

        result = await client.call_tool(
            "download_bdbe_genbank",
            arguments,
            meta=execution_meta,
        )

    print(json.dumps(render_result(result), ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())
