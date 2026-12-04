"""MCP discovery from configured servers; tool schemas are loaded on demand."""
import asyncio
from collections import Counter, OrderedDict
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import logging
import math
from pathlib import Path
import re
import time

import httpx
import yaml
from anyio import BrokenResourceError, ClosedResourceError, EndOfStream

from .context import encode, project
from .contracts import Limits, QAError, Server
from .results import ToolResult
from ..agent_profiles import DATASET_QA_PROFILE

log = logging.getLogger("flow.dataset_qa.mcp")


UPSTREAM_ERRORS = {
    "authentication_required": ("数据服务认证未通过，请检查服务端认证配置", 401),
    "permission_denied": ("当前数据服务访问权限不足", 403),
    "invalid_parameters": ("数据服务未接受请求参数，请根据工具定义修正", 422),
    "upstream_unavailable": ("数据服务暂时不可用，本次未取得结果", 503),
}


def http_status_error(error, seen=frozenset()):
    """Find a definite HTTP response, without interpreting exception prose."""
    if id(error) in seen or len(seen) >= 8:
        return None
    if isinstance(error, httpx.HTTPStatusError):
        return error
    seen = seen | {id(error)}
    if isinstance(error, BaseExceptionGroup):
        leaves = [http_status_error(child, seen) for child in error.exceptions]
        return leaves[0] if leaves and leaves[0] is not None and all(
            leaf is not None and leaf.response is leaves[0].response for leaf in leaves) else None
    cause = error.__cause__ or (error.__context__ if not error.__suppress_context__ else None)
    return http_status_error(cause, seen) if cause is not None else None


def http_failure(error):
    status = error.response.status_code
    code = {401: "authentication_required", 403: "permission_denied",
        400: "invalid_parameters", 422: "invalid_parameters"}.get(status)
    if code is None:
        code = "upstream_unavailable" if status in {429, 500, 502, 503, 504} else "mcp_unavailable"
    message = UPSTREAM_ERRORS.get(code, ("MCP服务未接受本次请求，请检查服务配置", status))[0]
    detail = {"dispatched": True}
    if delay := error.response.headers.get("Retry-After"):
        detail["retry_after"] = delay
    return QAError(code, message, status, detail=detail)


def transient(error, depth=0):
    """Recognize transport faults by type/status, never by business error text."""
    if depth>5:
        return False
    if isinstance(error, QAError):
        return error.code == "upstream_unavailable"
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in {429, 500, 502, 503, 504}
    if isinstance(error, (TimeoutError, ConnectionError, httpx.TimeoutException,
            httpx.NetworkError, httpx.RemoteProtocolError, BrokenResourceError, ClosedResourceError, EndOfStream)):
        return True
    if isinstance(error, BaseExceptionGroup):
        return bool(error.exceptions) and all(transient(child, depth+1) for child in error.exceptions)
    cause = error.__cause__ or error.__context__
    return cause is not None and transient(cause, depth+1)


def retry_after(error, depth=0):
    """Honor an upstream delay only when supplied as typed metadata or a header."""
    if depth > 5:
        return 0.0
    value = None
    if isinstance(error, QAError) and isinstance(error.detail, dict):
        value = error.detail.get("retry_after")
    elif isinstance(error, httpx.HTTPStatusError):
        value = error.response.headers.get("Retry-After")
    if value is not None and not isinstance(value, bool):
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            try:
                stamp = parsedate_to_datetime(value)
                seconds = (stamp.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds() if stamp.tzinfo else 0
            except (TypeError, ValueError, OverflowError):
                seconds = 0
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    if isinstance(error, BaseExceptionGroup):
        return max((retry_after(child, depth+1) for child in error.exceptions), default=0.0)
    cause = error.__cause__ or error.__context__
    return retry_after(cause, depth+1) if cause is not None else 0.0


def tool_failure(result):
    """Read optional adapter-owned classifications, with a legacy fallback."""
    if not getattr(result, "is_error", getattr(result, "isError", False)):
        return None
    detail, _ = project([b.text for b in getattr(result, "content", []) if getattr(b, "type", None)=="text"], 2000)
    log.debug("MCP tool diagnostic: %s", detail)
    meta = getattr(result, "meta", None)
    outcome = meta.get("piflow") if isinstance(meta, dict) else None
    if not isinstance(outcome, dict):
        outcome = {}
    code = outcome.get("error_code")
    if code == "artifact_unavailable":
        phase = outcome.get("phase")
        return QAError(code, "结果文件尚未准备好", 503, detail={"dispatched": True,
            "phase": phase if phase in {"configuration", "prepare", "read", "publish", "storage"} else "storage"})
    if isinstance(code, str) and code in UPSTREAM_ERRORS:
        message, status = UPSTREAM_ERRORS[code]
        detail = {"dispatched": True}
        if type(outcome.get("http_status")) is int and 400 <= outcome["http_status"] < 600:
            status = outcome["http_status"]
        if isinstance(outcome.get("retry_after"), (int, float, str)):
            detail["retry_after"] = outcome["retry_after"]
        validation = outcome.get("validation")
        if code == "invalid_parameters" and isinstance(validation, dict):
            path, reason = validation.get("path"), validation.get("message")
            if (isinstance(path, list) and len(path) <= 16 and all(
                    type(part) is int and part >= 0 or isinstance(part, str) and len(part) <= 100 for part in path)
                    and isinstance(reason, str) and 0 < len(reason) <= 500):
                detail["validation"] = {"path": path, "message": reason}
                message = reason
        return QAError(code, message, status, detail=detail)
    return QAError("tool_failed", "MCP工具返回错误", 502, detail={"dispatched": True})


def terms(text):
    # Keep ASCII identifiers intact even when adjacent to non-ASCII text.
    words = re.findall(r"[a-z0-9_]+|[^\W\d_a-z]+", str(text).casefold())
    result = set(words)
    for word in words:
        if any(ord(c)>127 for c in word):
            result.update(word[i:i+2] for i in range(len(word)-1))
    return result


def ranked(items, query, describe):
    query = terms(query)
    if not query:
        return list(items)
    # Generic lexical retrieval, with stable browsing fallback when metadata
    # cannot match a query. No domain names, tool names or intent rules.
    return sorted(items, key=lambda value: -len(query & terms(describe(value))))


@dataclass(frozen=True)
class Tool:
    server: str
    name: str
    description: str
    schema: dict
    annotations: dict
    meta: dict
    _definition: dict | None = field(default=None, repr=False, compare=False)
    _validator: object = field(default=None, repr=False, compare=False)
    _schema_json: str | None = field(default=None, repr=False, compare=False)

    @property
    def alias(self):
        key = sha256((self.server+"\0"+self.name).encode()).hexdigest()[:12]
        return "mcp_"+key+"_"+re.sub(r"[^a-zA-Z0-9_]", "_", self.name)[-40:]

    @property
    def title(self):
        return str(self.annotations.get("title") or self.name)[:200]

    @property
    def plan_signature(self):
        """Stable schema and adapter identity for saved plan restoration."""
        from .capabilities import profile
        # Lookup hints govern user-input interpretation and discovery, not the
        # MCP schema or source bindings of an already accepted plan.
        descriptor = profile(self).model_dump(exclude={"label", "name_paths", "identifier_lookup", "selection_paths"})
        if descriptor.get("result") and descriptor["result"].get("format_path") is None:
            # An unused optional declaration leaves existing contracts intact.
            descriptor["result"].pop("format_path", None)
        if descriptor.get("artifact") and descriptor["artifact"].get("kind") == "record_resource":
            # The original resource kind was implicit. An additive file kind
            # must not invalidate saved plans for unchanged record tools.
            descriptor["artifact"].pop("kind")
        value = {"schema": self.schema,
            "annotations": {key: self.annotations.get(key) for key in
                ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")},
            "qa": descriptor}
        return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
            separators=(",", ":"), allow_nan=False).encode()).hexdigest()

    def definition(self):
        if self._definition is not None:
            return deepcopy(self._definition)
        from .capabilities import definition
        return definition(self)


def check_refs(value):
    """Inspect a schema node, not arbitrary example/default instance data."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"$ref", "$dynamicRef"} and (not isinstance(child, str) or not child.startswith("#")):
                raise QAError("invalid_schema", "工具schema仅支持本地引用", 502)


def check_schema(schema):
    """Resolve local references without retrieving any external resource."""
    from jsonschema import Draft202012Validator, SchemaError
    from referencing import Registry, Resource
    from referencing.exceptions import Unresolvable
    from referencing.jsonschema import DRAFT202012

    try:
        Draft202012Validator.check_schema(schema)
        resource = Resource(schema, DRAFT202012)
        resolver = Registry().with_resource("", resource).crawl().resolver()

        def visit(current, scope):
            check_refs(current.contents)
            scope = scope.in_subresource(current)
            if isinstance(current.contents, dict):
                for key in ("$ref", "$dynamicRef"):
                    if key in current.contents:
                        scope.lookup(current.contents[key])
            for child in current.subresources():
                visit(child, scope)

        visit(resource, resolver)
    except SchemaError as exc:
        raise QAError("invalid_schema", "MCP工具schema无效", 502) from exc
    except Unresolvable as exc:
        raise QAError("invalid_schema", "MCP工具schema的本地引用目标不存在", 502) from exc


def checked_tool(tool):
    """Compile a detached definition before it can enter the callable catalogue."""
    from jsonschema import Draft202012Validator
    from referencing import Registry
    from .capabilities import definition, profile

    tool = deepcopy(tool)
    if not isinstance(tool.name, str) or not tool.name or any(not isinstance(value, dict)
            for value in (tool.schema, tool.annotations, tool.meta)):
        raise QAError("invalid_schema", "MCP工具定义格式无效", 502)
    try:
        check_schema(tool.schema)
        descriptor = profile(tool)  # Also validate tools that need no facade.
        paths = [descriptor.collection, descriptor.object,
            *(path for sources in descriptor.bind.values() for path in sources)]
        if any(path is not None and ((path and not path.startswith("/")) or re.search(r"~(?![01])", path)) for path in paths):
            raise QAError("invalid_schema", "服务的对象来源路径须为有效JSON Pointer", 502)
        compiled = definition(tool)
        check_schema(compiled["function"]["parameters"])
        encode({"definition": compiled, "annotations": tool.annotations, "meta": tool.meta})
    except (TypeError, ValueError) as exc:
        raise QAError("invalid_schema", "MCP工具定义须为有效JSON数据", 502) from exc
    return replace(tool, _definition=compiled, _schema_json=encode(tool.schema),
        _validator=Draft202012Validator(tool.schema, registry=Registry()))


class MCPGateway:
    def __init__(self, servers=None, config_path=None, client_factory=None, limits=None, *, agent_profile=DATASET_QA_PROFILE):
        self.servers = dict(servers or {})
        self.agent_profile = agent_profile
        self.config_path = Path(config_path) if config_path else None
        self.client_factory, self.limits = client_factory, limits or Limits()
        self.cache = {}
        self.identities, self.refresh_versions, self.refresh_sequence = {}, {}, 0

    def for_profile(self, agent_profile):
        """A separate view/cache; never mutate a gateway used by another agent."""
        return MCPGateway(self.servers, self.config_path, self.client_factory, self.limits,
            agent_profile=agent_profile)

    def identity(self, spec):
        value = repr(spec)
        if self.agent_profile.tool_scope is not None:
            value += repr((self.agent_profile.agent_id, self.agent_profile.tool_scope))
        if self.agent_profile.excluded_tool_scope:
            value += repr(self.agent_profile.excluded_tool_scope)
        return sha256(value.encode()).hexdigest()

    def allows(self, tool):
        if self.agent_profile.tool_scope is None and not self.agent_profile.excluded_tool_scope:
            return True
        from .capabilities import PROFILES
        metadata = tool.meta.get("piflow", {}) if isinstance(tool.meta, dict) else {}
        descriptor = metadata.get("qa", PROFILES.get((tool.server, tool.name), {})) if isinstance(metadata, dict) else {}
        routing = descriptor.get("routing", {}) if isinstance(descriptor, dict) else {}
        group = routing.get("group") if isinstance(routing, dict) else None
        return self.agent_profile.allows_tool(tool.server, tool.name, group)

    def configured_servers(self):
        servers = {name: spec for name, spec in self.servers.items() if self.agent_profile.allows_server(name)}
        if self.config_path:
            try:
                raw = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
                if raw is None:
                    raw = {}
                if not isinstance(raw, dict):
                    raise ValueError("Expected a configuration object")
                entries = raw.get("mcpServers", raw.get("servers", {}))
                if isinstance(entries, list):
                    named = {}
                    for entry in entries:
                        if not isinstance(entry, dict) or not entry.get("name") or entry["name"] in named:
                            raise ValueError("Invalid or duplicate server name")
                        named[entry["name"]] = entry
                    entries = named
                if not isinstance(entries, dict):
                    raise ValueError("Expected a server map")
                for name, entry in entries.items():
                    if not isinstance(name, str) or not name or not isinstance(entry, dict):
                        raise ValueError("Invalid server entry")
                    if not self.agent_profile.allows_server(name):
                        continue
                    if not entry.get("enabled", True):
                        servers.pop(name, None)
                        continue
                    options = {k: v for k, v in entry.items() if k not in {"name", "enabled", "description", "timeout"}}
                    if not (options.get("url") or options.get("command")):
                        raise ValueError("Missing transport target")
                    if entry.get("timeout") is not None and (not isinstance(entry["timeout"], (int, float)) or entry["timeout"]<=0):
                        raise ValueError("Invalid timeout")
                    target = options["url"] if set(options)=={"url"} else {"mcpServers": {name: options}}
                    servers[name] = Server(target, str(entry.get("description", "")), entry.get("timeout"))
            except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
                raise QAError("invalid_mcp_config", "MCP配置无法读取或格式不正确", 503) from exc
        return servers

    @asynccontextmanager
    async def session(self):
        servers = self.configured_servers()
        self.identities = {name: self.identity(spec) for name, spec in servers.items()}
        for name in list(self.cache):
            if (self.identities.get(name)!=self.cache[name][0]
                    or time.monotonic()-self.cache[name][1]>=self.limits.cache_seconds):
                self.cache.pop(name, None)
        for name in self.refresh_versions.keys()-servers.keys():
            self.refresh_versions.pop(name, None)
        async with AsyncExitStack() as stack:
            yield ToolSession(self, servers, stack)


class ToolSession:
    def __init__(self, gateway, servers, stack):
        self.gateway, self.servers, self.stack = gateway, servers, stack
        self.clients, self.connections, self.loaded = {}, {}, OrderedDict()
        self.plan_pins = {}
        self.connection_errors, self.discovery_errors = {}, {}
        self.connection_locks, self.discovery_locks = {}, {}
        self.definition_errors = {}
        self.limits = gateway.limits
        self.deadline = None
        self.request_query = ""
        self.request_resources = ()
        self.disclosed = {}

    async def retry(self, error, attempt, deadline, server, phase):
        deadline = min(deadline, self.deadline) if self.deadline is not None else deadline
        delay = max(self.limits.retry_delay * (2 ** attempt), retry_after(error))
        if (attempt>=self.limits.transport_retries or not transient(error)
                or asyncio.get_running_loop().time()+delay>=deadline):
            return False
        log.info("MCP transport retry: server=%s phase=%s attempt=%s error=%s",
            server, phase, attempt+1, type(error).__name__)
        await asyncio.sleep(delay)
        return True

    async def disconnect(self, server, *, error=None):
        async with self.connection_locks.setdefault(server, asyncio.Lock()):
            await self._disconnect(server, error=error)

    async def _disconnect(self, server, *, error=None):
        self.clients.pop(server, None)
        connection = self.connections.pop(server, None)
        if connection:
            try:
                await connection.aclose()
            except Exception as exc:
                # HTTP transports may re-raise the same failed request when
                # joining their reader task. It has already been accounted for.
                repeated = http_status_error(exc)
                if error is None or repeated is None or repeated.response is not error.response:
                    raise

    def list_servers(self, query="", offset=0, limit=8):
        from .capabilities import profile
        names = ranked(self.servers, query, lambda n: n+" "+self.servers[n].description)
        page = names[offset:offset+limit]
        result = {"items": [{"name": n, "description": self.servers[n].description[:300]} for n in page]}
        for row in result["items"]:
            groups = {}
            catalogue = self.cached_tools(row["name"])
            row["discovered"] = catalogue is not None
            for tool in catalogue or []:
                routing = profile(tool).routing
                if routing:
                    group = groups.setdefault(routing.group, routing.model_dump())
                    for field in ("operations", "inputs", "outputs"):
                        group[field] = list(dict.fromkeys([*group[field], *getattr(routing, field)]))
            if groups:
                row["groups"] = list(groups.values())
        if offset+len(page)<len(names):
            result["next_offset"] = offset+len(page)
        return result

    def relevant_servers(self, query=None):
        """Rank configured authority descriptions independently of cache warmth.

        With no lexical evidence, expose the directory rather than pretending
        that whatever happened to be cached covers the current request.
        """
        wanted = terms(self.request_query if query is None else query)
        scores = {name: len(wanted & terms(name+" "+spec.description))
            for name, spec in self.servers.items()}
        matching = [name for name in self.servers if scores[name] > 0]
        return sorted(matching or self.servers, key=lambda name: -scores[name])

    def discovery_status(self, *, limit=None):
        """Coverage is disclosed relevant definitions, not a nonempty cache.

        This is a conservative navigation aid. It cannot establish that a tool
        actually meets the user's intent, which remains a model decision.
        """
        from .routing import relevance, select_tools

        checked, pending, unavailable = [], [], []
        for server in self.relevant_servers():
            if server in self.discovery_errors:
                unavailable.append(server)
                continue
            cached = self.cached_tools(server)
            if cached is None:
                pending.append({"server": server})
                continue
            # Offsets share load()'s full ordering, including rejected entries.
            # Otherwise a rejected definition before a valid one can send the
            # next discovery request back to the same page indefinitely.
            catalogue = select_tools([*cached, *self.definition_errors.get(server, [])],
                self.request_query, resources=self.request_resources)
            valid = [tool for tool in catalogue if isinstance(tool, Tool)]
            relevant = [tool for tool in valid if relevance(tool, self.request_query)] or valid
            missing = [tool for tool in relevant if self.disclosed.get(tool.alias) != tool]
            if missing:
                pending.append({"server": server, "next_offset": catalogue.index(missing[0])})
            elif self.definition_errors.get(server):
                unavailable.append(server)
            else:
                checked.append(server)
        result = {"checked_servers": checked, "pending": pending,
            "unavailable_servers": unavailable, "complete": not pending and not unavailable}
        if limit is not None:
            # Compute coverage before bounding the model-facing directory. Keep
            # identifiers whole; omitted rows remain available via navigation.
            result.update(checked_total=len(checked), pending_total=len(pending),
                unavailable_total=len(unavailable), details_tool="list_mcp_servers")
            for key in ("checked_servers", "pending", "unavailable_servers"):
                result[key] = result[key][:max(0, limit)]
        return result

    async def client(self, server):
        if server not in self.servers:
            raise QAError("server_not_found", "MCP服务未配置或未启用", 404)
        async with self.connection_locks.setdefault(server, asyncio.Lock()):
            return await self._client(server)

    async def _client(self, server):
        if server in self.connection_errors:
            raise self.connection_errors[server]
        if server not in self.clients:
            spec = self.servers[server]
            factory = self.gateway.client_factory
            if factory is None:
                from fastmcp import Client
                factory = Client
            deadline = asyncio.get_running_loop().time()+self.limits.connect_timeout
            for attempt in range(self.limits.transport_retries+1):
                connection = AsyncExitStack()
                try:
                    async with asyncio.timeout_at(deadline):
                        target = spec.target() if callable(spec.target) else spec.target
                        client = await connection.enter_async_context(factory(target, timeout=spec.timeout or self.limits.timeout))
                    self.connections[server] = await self.stack.enter_async_context(connection)
                    self.clients[server] = client
                    break
                except asyncio.CancelledError:
                    await connection.aclose()
                    raise
                except Exception as exc:
                    await connection.aclose()
                    if not await self.retry(exc, attempt, deadline, server, "connect"):
                        error = QAError("mcp_unavailable", "无法连接所选MCP服务，当前操作未执行", 503,
                            detail={"dispatched": False, "retry_exhausted": True})
                        self.connection_errors[server] = error
                        log.warning("MCP connection failed: server=%s error=%s", server, type(exc).__name__, exc_info=True)
                        raise error from exc
        return self.clients[server]

    def cached_tools(self, server):
        spec = self.servers[server]
        # Configuration identity is part of the cache key, so changed targets
        # and credentials never reuse another server's cached schemas.
        identity = self.gateway.identity(spec)
        cached = self.gateway.cache.get(server)
        if cached and cached[0]==identity and time.monotonic()-cached[1]<self.limits.cache_seconds:
            self.definition_errors[server] = deepcopy(cached[3])
            return [tool for tool in deepcopy(cached[2]) if self.gateway.allows(tool)]
        return None

    async def tools(self, server):
        if server not in self.servers:
            raise QAError("server_not_found", "MCP服务未配置或未启用", 404)
        # Per-session single flight: concurrent discovery shares one connection
        # and catalogue. Independent sessions retain their freshness generations.
        async with self.discovery_locks.setdefault(server, asyncio.Lock()):
            return await self._tools(server)

    async def _tools(self, server):
        cached = self.cached_tools(server)
        if cached is not None:
            if not cached and self.definition_errors.get(server):
                error = QAError("invalid_schema", "所选服务暂无有效工具定义", 502,
                    detail={"tools": self.definition_errors[server][:3]})
                self.discovery_errors[server] = error
                raise error
            return cached
        if server in self.discovery_errors:
            raise self.discovery_errors[server]
        started = time.monotonic()
        self.gateway.refresh_sequence += 1
        sequence = self.gateway.refresh_sequence
        self.gateway.refresh_versions[server] = sequence
        try:
            deadline = asyncio.get_running_loop().time()+self.limits.connect_timeout
            async with asyncio.timeout_at(deadline):
                client = await self.client(server)
                for attempt in range(self.limits.transport_retries+1):
                    try:
                        values = await client.list_tools()
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        if not await self.retry(exc, attempt, deadline, server, "discovery"):
                            raise
                        await self.disconnect(server)
                        client = await self.client(server)
        except asyncio.CancelledError:
            raise
        except QAError as exc:
            self.discovery_errors[server] = exc
            raise
        except Exception as exc:
            error = QAError("mcp_unavailable", "无法读取所选MCP服务的工具目录", 503,
                detail={"dispatched": False, "retry_exhausted": True})
            self.discovery_errors[server] = error
            log.warning("MCP discovery failed: server=%s elapsed=%.3fs error=%s",
                server, time.monotonic()-started, type(exc).__name__, exc_info=True)
            raise error from exc
        tools, errors = [], []
        duplicates = {name for name, count in Counter(getattr(value, "name", None)
            for value in values if isinstance(getattr(value, "name", None), str)).items() if count>1}
        for value in values:
            name = getattr(value, "name", None)
            try:
                annotations = getattr(value, "annotations", None)
                if hasattr(annotations, "model_dump"):
                    annotations = annotations.model_dump(exclude_none=True)
                schema = getattr(value, "inputSchema", None)
                if schema is None:
                    schema = getattr(value, "input_schema", {})
                candidate = Tool(server, name, str(getattr(value, "description", "") or ""),
                    schema, annotations if annotations is not None else {},
                    getattr(value, "meta", None) or getattr(value, "_meta", None) or {})
                if not self.gateway.allows(candidate):
                    continue
                if isinstance(name, str) and name in duplicates:
                    raise QAError("invalid_schema", "同一服务存在重名工具，无法确定调用目标", 502)
                tools.append(checked_tool(candidate))
            except QAError as exc:
                error = {"name": str(name or "<unnamed>")[:200], "error": exc.code, "message": str(exc)[:240]}
                if error not in errors:
                    errors.append(error)
                    log.warning("MCP definition rejected: server=%s tool=%s code=%s message=%s",
                        server, error["name"], exc.code, error["message"])
        identity = self.gateway.identity(self.servers[server])
        if self.gateway.identities.get(server)==identity and self.gateway.refresh_versions.get(server)==sequence:
            self.gateway.cache[server] = (identity, time.monotonic(), deepcopy(tools), deepcopy(errors))
        self.definition_errors[server] = errors
        log.info("MCP discovery: server=%s tools=%s elapsed=%.3fs", server, len(tools), time.monotonic()-started)
        if not tools and errors:
            error = QAError("invalid_schema", "所选服务暂无有效工具定义", 502, detail={"tools": errors[:3]})
            self.discovery_errors[server] = error
            raise error
        return tools

    def _plan_budget(self, tools):
        tools = list(tools)
        reason = ("tool_budget" if len(tools)>self.limits.max_tools else
            "schema_budget" if len(encode([tool.definition() for tool in tools]))>self.limits.schema_chars else None)
        if reason:
            raise QAError("invalid_parameters", "计划所需能力超过当前加载预算，尚未执行", detail={
                "reason": reason, "phase": "plan_validation", "dispatched": False,
                "guidance": "Keep the accepted plan intact and reduce the capabilities required by the proposed revision."})

    def protect_plan(self, names):
        """Commit a bounded working set only after a plan has passed validation."""
        from .capabilities import resolve_tool

        selected = {}
        for name in names:
            tool = resolve_tool(name, self.loaded)
            tool = self.plan_pins.get(tool.alias, tool)
            if tool.server not in self.servers or not self.gateway.allows(tool):
                raise QAError("tool_not_available", "当前助手未开放此工具", 403)
            selected[tool.alias] = tool if tool._definition is not None else checked_tool(tool)
        self._plan_budget(selected.values())
        manifest = [{"server": tool.server, "name": tool.name, "signature": tool.plan_signature}
            for tool in selected.values()]
        pins = deepcopy(selected)
        # Separate snapshots keep incidental schema mutation from changing an
        # accepted plan. No server-wide cache or another task's pins are changed.
        self.loaded.update(deepcopy(pins))
        self.plan_pins = pins
        return manifest

    async def restore_plan(self, saved):
        """Restore a saved working set without replaying any execution receipt."""
        from .capabilities import resolve_tool

        if not saved:
            self.plan_pins = {}
            return
        names = [step["tool"] for step in saved["spec"]["steps"]]
        manifest = saved.get("tool_definitions")
        if manifest is None:
            # Old receipts retain their existing loaded-tool requirement.
            self.protect_plan(names)
            return
        current = [{"server": tool.server, "name": tool.name, "signature": tool.plan_signature}
            for tool in self.plan_pins.values()]
        if current == manifest and all(alias in self.loaded for alias in self.plan_pins):
            return
        catalogues, selected = {}, {}
        for entry in manifest:
            server = entry["server"]
            if server not in catalogues:
                catalogues[server] = await self.tools(server)
            tool = next((tool for tool in catalogues[server] if tool.name == entry["name"]), None)
            if tool is None or tool.plan_signature != entry["signature"]:
                raise QAError("invalid_parameters", "计划所需能力已变化，请重新核对计划，尚未执行", detail={
                    "server": server, "tool": entry["name"], "phase": "plan_restore", "dispatched": False,
                    "guidance": "Review the changed capability before continuing; preserve completed receipts and do not replay successful steps."})
            selected[tool.alias] = tool
        if {resolve_tool(name, selected).alias for name in names} != set(selected):
            raise QAError("invalid_parameters", "计划能力清单与步骤不一致，尚未执行")
        self._plan_budget(selected.values())
        # Validate the complete restored set before changing either the visible
        # catalogue or its protection. Unrelated older entries may be evicted.
        proposed = OrderedDict((alias, tool) for alias, tool in self.loaded.items() if alias not in selected)
        proposed.update(deepcopy(selected))
        while (len(proposed)>self.limits.max_tools
                or len(encode([tool.definition() for tool in proposed.values()]))>self.limits.schema_chars):
            proposed.pop(next(alias for alias in proposed if alias not in selected))
        self.loaded.clear()
        self.loaded.update(proposed)
        self.plan_pins = deepcopy(selected)

    def include(self, page):
        loaded = []
        evictions, admitted = {}, set()
        for tool in page:
            if tool.server not in self.servers or not self.gateway.allows(tool):
                continue
            if tool.alias in self.plan_pins:
                tool = deepcopy(self.plan_pins[tool.alias])
            if tool._definition is None:
                try:
                    tool = checked_tool(tool)
                except QAError as exc:
                    loaded.append({"name": tool.name, "error": exc.code, "message": str(exc)[:240]})
                    continue
            definition = tool.definition()
            if len(encode([definition]))>self.limits.schema_chars:
                loaded.append({"name": tool.name, "error": "schema_too_large"})
                continue
            if self.limits.max_tools<1:
                loaded.append({"name": tool.name, "error": "tool_budget"})
                continue
            self.loaded.pop(tool.alias, None)
            self.loaded[tool.alias] = tool
            while len(self.loaded)>self.limits.max_tools or len(encode(self.definitions()))>self.limits.schema_chars:
                reason = "tool_budget" if len(self.loaded)>self.limits.max_tools else "schema_budget"
                # Ranked pages arrive best first. Preserve earlier admissions
                # from this page; LRU eviction applies only to older pages.
                alias = next((value for value in self.loaded
                    if value not in admitted and value not in self.plan_pins), None)
                if alias is None:
                    alias = next((value for value in reversed(self.loaded) if value not in self.plan_pins), None)
                if alias is None:
                    raise QAError("invalid_parameters", "当前计划所需能力超过加载预算，已保留其定义", detail={
                        "reason": reason, "phase": "plan_validation", "dispatched": False,
                        "guidance": "Restore the accepted plan's loading budget before continuing; its definitions cannot be evicted."})
                self.loaded.pop(alias)
                evictions[alias] = reason
            if tool.alias in self.loaded:
                admitted.add(tool.alias)
            loaded.append({"name": tool.alias, "tool": tool.name, "title": tool.title})
        result = {"items": [item for item in loaded if item.get("error") or item["name"] in self.loaded]}
        omitted = [{**item, "error": evictions[item["name"]]} for item in loaded
            if not item.get("error") and item["name"] not in self.loaded]
        if omitted:
            result["not_loaded"] = omitted
            result["hint"] = "部分能力超过加载预算；请缩小query或limit后重新加载所需能力。"
            if self.plan_pins:
                result["protected_tools"] = list(self.plan_pins)
                result["hint"] = "当前计划所需能力已保留；其余能力超过加载预算，请缩小加载范围或修订计划。"
        for item in result["items"]:
            if not item.get("error") and item["name"] in self.loaded:
                tool = self.loaded[item["name"]]
                self.disclosed[tool.alias] = tool
        return result

    def prime(self, query, references=(), *, resources=()):
        # Reuse descriptions and schemas, never another turn's execution results.
        candidates = [tool for server in self.servers for tool in self.cached_tools(server) or []]
        recent = {(ref.get("server"), ref.get("name")) for ref in references if isinstance(ref, dict)}
        from .routing import select_tools
        from .capabilities import profile
        candidates = select_tools(candidates, query, recent=recent, resources=resources, source_scope=True)
        catalogue = {(tool.server, tool.name): tool for tool in candidates}
        selected = {}
        limit = min(4, self.limits.max_tools)
        for tool in candidates:
            if len(selected) >= limit:
                break
            if tool.alias in selected:
                continue
            group = {tool.alias: tool}
            for name in profile(tool).identifier_lookup.values():
                lookup = catalogue.get((tool.server, name))
                if lookup is not None and profile(lookup).search:
                    group[lookup.alias] = lookup
            proposed = {**selected, **group}
            # Every recalled consumer needs its lookup, not only the first
            # lexical match. Admit the pair within both budgets so neither
            # truncation nor include() can silently evict its prerequisite.
            if (len(proposed) > limit
                    or len(encode([item.definition() for item in proposed.values()])) > self.limits.schema_chars):
                continue
            selected = proposed
        return self.include(selected.values())

    async def prepare(self, query, references=(), *, resources=()):
        """Use cached schemas, or discover one unambiguous configured service.

        Multiple services retain on-demand routing, except a uniquely matching
        advertised service can be prepared without an additional model turn.
        A warm unrelated service must not prevent that lookup. No fan-out or
        business execution is performed here.
        """
        self.request_query = query
        self.request_resources = tuple(resources)
        related = self.relevant_servers(query)
        if len(related) == 1 and self.cached_tools(related[0]) is None:
            try:
                await self.tools(related[0])  # Discover once; prime chooses the initial definitions.
            except QAError:
                pass  # Keep isolated discovery feedback and other services usable.
        self.prime(query, references, resources=resources)
        if not self.loaded and len(self.servers)==1:
            try:
                await self.load(next(iter(self.servers)), query=query)
            except QAError:
                pass  # The existing discovery recovery retains precise feedback.

    async def load(self, server, query="", offset=0, limit=4, group=None):
        from .routing import select_tools
        query = query or self.request_query
        catalogue = select_tools([*await self.tools(server), *self.definition_errors.get(server, [])], query,
            group=group, resources=self.request_resources, source_query=self.request_query or query)
        page = catalogue[offset:offset+limit]
        result = self.include(item for item in page if isinstance(item, Tool))
        result["items"].extend(deepcopy(item) for item in page if isinstance(item, dict))
        if offset+len(page)<len(catalogue):
            result["next_offset"] = offset+len(page)
        return result

    def definitions(self):
        return [tool.definition() for tool in self.loaded.values()
            if tool.server in self.servers and self.gateway.allows(tool)]

    def validate(self, alias, arguments, *, deferred=()):
        """Validate known plan inputs early; dispatch always validates the full schema.

        Deferred names are runtime bindings, never fabricated placeholder values.
        Cross-field conditions wait only when they reference deferred inputs;
        known fields, unknown keys and other required inputs are checked now.
        """
        tool = self.loaded.get(alias)
        if tool is None:
            raise QAError("tool_not_loaded", "工具未加载，请先发现并加载相应定义")
        if tool.server not in self.servers or not self.gateway.allows(tool):
            raise QAError("tool_not_available", "当前助手未开放此工具", 403)
        if alias in self.plan_pins:
            tool = deepcopy(self.plan_pins[alias])
            self.loaded[alias] = tool
        from jsonschema import ValidationError

        try:
            if not isinstance(arguments, dict):
                raise TypeError("MCP arguments must be an object")
            size = len(encode(arguments))
        except (TypeError, ValueError, RecursionError) as exc:
            raise QAError("invalid_parameters", "工具参数须为有效JSON对象，数值必须有限") from exc
        if size>self.limits.context_chars:
            raise QAError("invalid_parameters", "工具参数超过运行预算")
        # Discovery validates and compiles once. Model-facing definitions and
        # gateway caches are detached snapshots. Detect internal mutation before
        # reusing a validator; its registry cannot retrieve remote resources.
        try:
            schema_json = encode(tool.schema)
        except (TypeError, ValueError, RecursionError) as exc:
            raise QAError("invalid_schema", "MCP工具定义须为有效JSON数据", 502) from exc
        if tool._validator is None or tool._schema_json!=schema_json:
            tool = checked_tool(tool)
            self.loaded[alias] = tool
        try:
            validator = tool._validator
            if deferred:
                from .arguments import static_constraints
                known = {key: tool.schema[key] for key in (
                    "type", "properties", "patternProperties", "additionalProperties", "propertyNames", "maxProperties")
                    if key in tool.schema}
                known["required"] = [key for key in tool.schema.get("required", []) if key not in deferred]
                known.update(static_constraints(tool.schema, set(deferred)))
                # Evolving the compiled validator retains the ORIGINAL local
                # reference resolver ($defs, anchors and recursive schemas).
                validator = validator.evolve(schema=known)
            try:
                validator.validate(arguments)
            except ValidationError:
                from .arguments import normalize_arguments
                normalized = normalize_arguments(arguments, validator.schema)
                if normalized == arguments:
                    raise
                # Commit only after the full contract accepts the candidate.
                # Preflight, dispatch and execution receipts share these values.
                validator.validate(normalized)
                if len(encode(normalized)) > self.limits.context_chars:
                    raise QAError("invalid_parameters", "工具参数超过运行预算")
                arguments.clear()
                arguments.update(normalized)
        except ValidationError as exc:
            actual_type = next((name for name in ("null", "boolean", "integer", "number", "string", "array", "object")
                if validator.TYPE_CHECKER.is_type(exc.instance, name)), "unknown")
            detail = {"path": list(exc.absolute_path), "constraint": exc.validator, "actual_type": actual_type}
            detail["expected"], _ = project(exc.validator_value, 300)
            if exc.validator == "required" and isinstance(exc.instance, dict):
                detail["missing"] = [name for name in exc.validator_value if name not in exc.instance]
            detail["guidance"] = ("Repair these arguments from the user's request and saved evidence. "
                "Ask only for information actually missing; do not ask the user to change a valid object.")
            raise QAError("invalid_parameters", "参数不符合当前工具schema", detail=detail) from exc
        return tool

    async def call_isolated(self, alias, arguments, *, metadata=None):
        """Execute on an independent connection using this session's catalogue.

        Parallel readers must not share a connection that another reader can
        close during transport recovery. No discovery or global cache mutation
        is needed; cancellation closes only this call's connection stack.
        """
        tool = self.validate(alias, arguments)
        self.loaded.move_to_end(alias)
        async with AsyncExitStack() as stack:
            isolated = ToolSession(self.gateway, self.servers, stack)
            isolated.limits = self.limits
            isolated.deadline = self.deadline
            isolated.loaded[alias] = deepcopy(tool)
            return await isolated.call(alias, arguments, **({"metadata": metadata} if metadata else {}))

    async def call(self, alias, arguments, *, metadata=None):
        tool = self.validate(alias, arguments)
        from .capabilities import inputs, profile
        descriptor = profile(tool)
        artifact = descriptor.artifact
        replay_safe = bool(metadata and artifact and artifact.execution_context and artifact.replay_safe)
        self.loaded.move_to_end(alias)
        timeout = self.servers[tool.server].timeout or self.limits.timeout
        deadline = asyncio.get_running_loop().time()+timeout
        if self.deadline is not None:
            deadline = min(deadline, self.deadline)
        dispatched = False
        in_flight = False
        failure = None
        try:
            async with asyncio.timeout_at(deadline):
                client = await self.client(tool.server)
                for attempt in range(self.limits.transport_retries+1):
                    try:
                        dispatched = True
                        in_flight, failure = True, None
                        result = await client.call_tool(tool.name, arguments,
                            timeout=max(0.001, deadline-asyncio.get_running_loop().time()), raise_on_error=False,
                            **({"meta": metadata} if metadata else {}))
                        in_flight = False
                        failure = tool_failure(result)
                        if (failure and failure.code == "upstream_unavailable"
                                and (replay_safe or (tool.annotations.get("readOnlyHint") is True
                                    and tool.annotations.get("idempotentHint") is True))
                                and await self.retry(failure, attempt, deadline, tool.server, "call")):
                            continue
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        response_error = http_status_error(exc)
                        if response_error is not None:
                            in_flight, failure = False, http_failure(response_error)
                            await self.disconnect(tool.server, error=response_error)
                        if not ((replay_safe or (tool.annotations.get("readOnlyHint") is True
                                and tool.annotations.get("idempotentHint") is True))
                                and await self.retry(failure or exc, attempt, deadline, tool.server, "call")):
                            if failure is not None:
                                break
                            raise
                        if response_error is None:
                            await self.disconnect(tool.server)
                        client = await self.client(tool.server)
        except asyncio.CancelledError:
            raise
        except QAError as exc:
            if failure is not None and not in_flight:
                raise failure
            if not dispatched:
                raise
            raise QAError("execution_unknown", "MCP调用中断，无法确认执行结果；未继续重试", 502) from exc
        except Exception as exc:
            if failure is not None and not in_flight:
                raise failure
            if not dispatched:
                raise QAError("mcp_unavailable", "无法连接所选MCP服务，当前操作未执行", 503,
                    detail={"dispatched": False}) from exc
            raise QAError("execution_unknown", "MCP调用中断，无法确认执行结果；未继续重试", 502) from exc
        if failure:
            raise failure
        output = ToolResult.from_mcp(result, self.limits.result_bytes)
        # Interpret only explicitly declared adapter contracts. Do not infer
        # business status from envelopes, tool names or error-message wording.
        if descriptor.result:
            descriptor.result.validate_arguments(output.data, inputs(tool, arguments))
        return tool, output
