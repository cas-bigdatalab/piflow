"""Call the BDBE GenBank MCP tool with three data IDs.

Usage:
    python3 tools/demo_bdbe_genbank_mcp.py

Override the MCP endpoint when the service is deployed elsewhere:
    MCP_ENDPOINT=https://example.com/api/piflow/v1/mcp/ \
        python3 tools/demo_bdbe_genbank_mcp.py
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from fastmcp import Client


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
            {"dataids": DATA_IDS},
        )

    print(json.dumps(render_result(result), ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())
