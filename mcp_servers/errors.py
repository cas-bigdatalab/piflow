"""Optional typed failures shared by owned MCP adapters; ordinary tools still work."""
from functools import wraps

import httpx
import requests
from fastmcp.tools.tool import ToolResult
from mcp.types import CallToolResult, TextContent

UPSTREAM_ERRORS = (requests.RequestException, httpx.HTTPError)


class ToolFailure(ToolResult):
    """Keep isError and metadata through FastMCP's result conversion."""

    def to_mcp_result(self):
        return CallToolResult(isError=True, content=self.content, _meta=self.meta)


def tool_error(code, message, **details):
    return ToolFailure(content=[TextContent(type="text", text=message)],
        meta={"piflow": {"error_code": code, **details}})


def http_error(status, message, *, retry_after=None):
    """Classify an actual HTTP failure, never an error-message substring."""
    code = {401: "authentication_required", 403: "permission_denied",
            400: "invalid_parameters", 422: "invalid_parameters"}.get(status, "tool_failed")
    if status in {429, 500, 502, 503, 504}:
        code = "upstream_unavailable"
    details = {"http_status": status}
    if retry_after is not None:
        details["retry_after"] = retry_after
    return tool_error(code, message, **details)


def upstream_cause(error):
    """Find a typed transport failure without interpreting wrapper messages."""
    seen = set()
    while error is not None and id(error) not in seen and len(seen) < 8:
        seen.add(id(error))
        if isinstance(error, UPSTREAM_ERRORS):
            return error
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return None


def upstream_error(error, message="数据服务本次未能完成请求"):
    """Preserve status/type without interpreting provider prose."""
    error = upstream_cause(error)
    if isinstance(error, (requests.HTTPError, httpx.HTTPStatusError)) and error.response is not None:
        return http_error(error.response.status_code, message,
            retry_after=error.response.headers.get("Retry-After"))
    if isinstance(error, (requests.Timeout, requests.ConnectionError, httpx.TimeoutException, httpx.NetworkError)):
        return tool_error("upstream_unavailable", message)
    return tool_error("tool_failed", message)


def typed_errors(fn):
    @wraps(fn)
    async def call(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:
            if upstream_cause(exc) is None:
                raise
            return upstream_error(exc)
    return call
