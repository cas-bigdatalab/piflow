"""Conditional inputs and failure recovery use public, source-independent contracts."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
import httpx
import pytest
import requests
from sqlalchemy import update

from mcp_servers import corpus_mcp
from services import corpus_connector_service as connector
from mcp_servers.errors import typed_errors, upstream_cause, upstream_error
from ..capabilities import TASK
from ..contracts import Limits, Options, QAError, Server
from ..mcp import MCPGateway
from ..service import DatasetQA
from .assertions import assert_completed
from .test_dataset_qa import action, collect, engine, load, remote, session
from .test_decisions import BareDialogue, payload, text
from .test_independent_outcomes import native, read_backend
from .test_friendly_responses import DIAGNOSTIC, with_fault, assert_no_diagnostics


def http_gateway(status, *, retry_after="60", recover=False, safe=True, timeout=2):
    """Real MCP HTTP transport; only the remote HTTP server is controlled."""
    calls = []
    def respond(request):
        if request.method != "POST":
            return httpx.Response(405)
        message = json.loads(request.content)
        method = message["method"]
        if method == "initialize":
            result = {"protocolVersion": message["params"]["protocolVersion"], "capabilities": {"tools": {}},
                "serverInfo": {"name": "http-source", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": [{"name": "read", "inputSchema": {"type": "object", "properties": {}},
                "annotations": {"readOnlyHint": safe, "idempotentHint": safe},
                "_meta": {"piflow": {"qa": {"atomic": True, "object": ""}}}}]}
        elif method == "tools/call":
            calls.append(asyncio.get_running_loop().time())
            if not recover or len(calls) == 1:
                return httpx.Response(status, headers={"Retry-After": retry_after}, text=DIAGNOSTIC)
            result = {"content": [], "structuredContent": {"id": "saved", "value": 1}}
        else:
            return httpx.Response(202)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})
    def target():
        return StreamableHttpTransport("https://example.invalid/mcp", httpx_client_factory=lambda **kw:
            httpx.AsyncClient(transport=httpx.MockTransport(respond), **kw))
    return MCPGateway({"http-source": Server(target)}, limits=Limits(timeout=timeout, retry_delay=0)), calls


@pytest.mark.parametrize("status,code", [(403, "permission_denied"), (429, "upstream_unavailable")])
def test_http_mcp_failure_is_preserved_through_task_and_connection_cleanup(engine, status, code):
    async def run():
        gateway, calls = http_gateway(status)
        service = DatasetQA(engine, BareDialogue(remote("read", **{TASK: {"complete_request": True}})), gateway)
        try:
            sid = session(service)
            events = await collect(service, sid, "Read the current data")
            saved = payload(service, sid, events)
            assert saved["error"]["error_code"] == code and saved["error"]["code"] == status
            assert saved["operations"][0]["state"] == "failed" and len(calls) == 1
            attempt = saved["operations"][0]["attempts"][0]
            assert attempt["error"]["status"] == status
            if status == 429:
                assert attempt["error"]["detail"]["retry_after"] == "60"
            answer = "".join(event.get("text", "") for event in events if event["type"] == "message")
            assert "先确认" not in answer and "可能已经执行" not in answer
            assert DIAGNOSTIC not in answer
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("safe", [False, True])
def test_http_mcp_retry_obeys_header_and_safety_without_cleanup_rethrow(safe):
    async def run():
        gateway, calls = http_gateway(429, retry_after="1", recover=True, safe=safe, timeout=5)
        async with gateway.session() as tools:
            await tools.load("http-source")
            if safe:
                _, output = await tools.call(next(iter(tools.loaded)), {})
                assert output.data["id"] == "saved" and len(calls) == 2
                assert calls[1] - calls[0] >= 1
            else:
                with pytest.raises(QAError) as caught:
                    await tools.call(next(iter(tools.loaded)), {})
                assert caught.value.code == "upstream_unavailable" and len(calls) == 1
    asyncio.run(run())
from .test_file_pipeline import files
from .test_planning import approve
from .test_task_binding import waiting


def test_conditional_inputs_share_preflight_and_execution_validation():
    async def run():
        gateway = MCPGateway({"data": Server(corpus_mcp.mcp)})
        async with gateway.session() as tools:
            await tools.load("data", query="PubChem")
            tool = next(tool for tool in tools.loaded.values() if tool.name == "query_pubchem_compounds")
            for deferred in ((), ("limit",)):
                with pytest.raises(QAError) as error:
                    tools.validate(tool.alias, {"search_type": "property"}, deferred=deferred)
                assert error.value.code == "invalid_parameters" and error.value.detail["missing"] == ["filters"]
            tools.validate(tool.alias, {"search_type": "property"}, deferred=("filters",))
            tools.validate(tool.alias, {"search_type": "property", "filters": [{"field": "MolecularWeight", "minimum": 100}]})
            tools.validate(tool.alias, {"smiles": "CCO"})
            tools.validate(tool.alias, {"search_type": "substructure", "smarts": "[#6]"})
    asyncio.run(run())


@pytest.mark.parametrize("rule", [
    {"field": "MolecularWeight"},
    {"field": "MolecularWeight", "minimum": None},
    {"field": "MolecularWeight", "minimum": None, "maximum": None},
])
def test_range_without_a_bound_fails_preflight_and_gives_native_input_guidance(rule):
    async def run():
        gateway = MCPGateway({"data": Server(corpus_mcp.mcp)})
        async with gateway.session() as tools:
            await tools.load("data", query="PubChem")
            tool = next(tool for tool in tools.loaded.values() if tool.name == "query_pubchem_compounds")
            with pytest.raises(QAError) as caught:
                tools.validate(tool.alias, {"search_type": "property", "filters": [rule]})
            assert caught.value.code == "invalid_parameters"
            assert caught.value.detail["path"][0] == "filters"
        async with Client(corpus_mcp.mcp) as client:
            result = await client.call_tool("query_pubchem_compounds",
                {"search_type": "property", "filters": [rule]}, raise_on_error=False)
        assert result.is_error
        assert result.meta["piflow"]["error_code"] == "invalid_parameters"
        assert result.meta["piflow"]["validation"]["path"] == ["filters", 0]
        assert "minimum" in result.meta["piflow"]["validation"]["message"]
    asyncio.run(run())


@pytest.mark.parametrize("rules,path,reason", [
    ([{"field": "XLogP", "minimum": 5, "maximum": -1}], ["filters", 0], "不能大于"),
    ([{"field": "Charge", "minimum": 0.5}], ["filters", 0, "minimum"], "整数"),
    ([{"field": "TPSA", "minimum": 100}, {"field": "TPSA", "maximum": 80}], ["filters", 1], "没有交集"),
])
def test_semantic_input_errors_share_business_validation_before_storage_or_requests(monkeypatch, rules, path, reason):
    def unexpected(*args, **kwargs):
        pytest.fail("Invalid input must not initialize storage or call the upstream")
    monkeypatch.setattr(connector, "_ResultFiles", unexpected)
    monkeypatch.setattr(connector.requests, "get", unexpected)
    monkeypatch.setattr(connector.requests, "post", unexpected)
    with pytest.raises(connector.CompoundQueryError) as error:
        connector.prepare_compound_query("property", None, None, 80, rules, None, None)
    assert error.value.path == path and reason in str(error.value)
    async def run():
        async with MCPGateway({"data": Server(corpus_mcp.mcp)}).session() as tools:
            await tools.load("data", query="PubChem")
            tool = next(tool for tool in tools.loaded.values() if tool.name == "query_pubchem_compounds")
            with pytest.raises(QAError) as caught:
                await tools.call(tool.alias, {"search_type": "property", "filters": rules})
            assert caught.value.code == "invalid_parameters"
            assert caught.value.detail["validation"] == {"path": path, "message": str(error.value)}
            assert reason in str(caught.value)
    asyncio.run(run())


@pytest.mark.parametrize("rule", [
    {"field": "MolecularWeight", "minimum": 0},
    {"field": "XLogP", "minimum": None, "maximum": 0},
    {"field": "Charge", "minimum": -1.0, "maximum": 1.0},
    {"field": "TPSA", "minimum": 0, "maximum": 0},
])
def test_existing_valid_ranges_remain_accepted_by_both_gates(rule):
    async def run():
        async with MCPGateway({"data": Server(corpus_mcp.mcp)}).session() as tools:
            await tools.load("data", query="PubChem")
            tool = next(tool for tool in tools.loaded.values() if tool.name == "query_pubchem_compounds")
            tools.validate(tool.alias, {"search_type": "property", "filters": [rule]})
        prepared = connector.prepare_compound_query("property", None, None, 80, [rule], None, None)
        assert prepared[0] == [rule]
    asyncio.run(run())


def test_range_correction_reuses_the_request_without_asking_for_a_different_object(engine, files, monkeypatch):
    monkeypatch.setattr(connector, "_entrez_request", lambda *args: {
        "esearchresult": {"count": "4", "idlist": ["1", "2", "3", "4"]}})
    async def run():
        spec = {"steps": [{"key": "query", "tool": "query_pubchem_compounds", "arguments": {
            "search_type": "property", "filters": [{"field": "MolecularWeight", "minimum": 500, "maximum": 100}]}}]}
        fixed = deepcopy(spec)
        fixed["steps"][0]["arguments"]["filters"] = [{"field": "MolecularWeight", "minimum": 100, "maximum": 500}]
        def repair(messages, definitions):
            assert not files.requests and not files.writes
            evidence = json.dumps([message.model_dump(mode="json") for message in messages], ensure_ascii=False)
            assert "不能大于" in evidence and "filters" in evidence
            return action("remember", plan=fixed)
        dialogue = BareDialogue(action("load_mcp_tools", server="piflow-corpus", query="PubChem"),
            action("remember", plan=spec), approve, repair, approve, text())
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(corpus_mcp.mcp)}))
        try:
            sid = session(service)
            events = await collect(service, sid, "PubChem 按属性查找分子量100到500的化合物")
            assert not any(event["type"] == "interaction" for event in events)
            assert_completed(service, sid, events[-1])
            assert files.requests and files.writes
            assert payload(service, sid, events)["plan"]["spec"]["steps"][0]["arguments"]["filters"] == fixed["steps"][0]["arguments"]["filters"]
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("status,header,budget,recover,expected_calls,expected_wait", [
    (403, None, 120, False, 1, []),
    (429, "60", 120, True, 2, [60]),
    (503, "60", 120, True, 2, [60]),
    (503, "60", 10, False, 1, []),
    (503, None, 120, False, 2, []),
])
def test_http_connector_mcp_and_gateway_preserve_status_wait_and_retry_budget(
        monkeypatch, status, header, budget, recover, expected_calls, expected_wait):
    calls, waits = [], []
    monkeypatch.setattr(connector, "get_settings", lambda: SimpleNamespace(
        corpus_route=SimpleNamespace(base_url="https://corpus.example.invalid")))
    def request(url, **kwargs):
        calls.append((url, kwargs))
        if recover and len(calls) > 1 and header:
            assert waits == [60], "The second HTTP request must follow Retry-After"
        response = requests.Response()
        response.url = url
        response.status_code = 200 if recover and len(calls) > 1 else status
        response._content = json.dumps({"code": 200, "data": [{"name": "folder", "isFile": False}]}).encode()
        if header is not None:
            response.headers["Retry-After"] = header
        return response
    monkeypatch.setattr(connector.requests, "get", request)
    async def sleep(seconds):
        waits.append(seconds)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    async def run():
        gateway = MCPGateway({"data": Server(corpus_mcp.mcp)}, limits=replace(Limits(timeout=budget), retry_delay=0))
        async with gateway.session() as tools:
            await tools.load("data", query="directory")
            tool = next(tool for tool in tools.loaded.values() if tool.name == "get_corpus_dataset_directory")
            assert tool.meta["piflow"]["view_type"] == "directory"
            if recover:
                _, result = await tools.call(tool.alias, {"cstr": "record-a", "file_id": "folder-a"})
                assert result.data["data"][0]["name"] == "folder"
            else:
                with pytest.raises(QAError) as caught:
                    await tools.call(tool.alias, {"cstr": "record-a", "file_id": "folder-a"})
                assert caught.value.status == status
                assert caught.value.code == ("permission_denied" if status == 403 else "upstream_unavailable")
            assert len(calls) == expected_calls
            assert [wait for wait in waits if wait] == expected_wait
            assert all(kwargs["params"] == {"cstr": "record-a", "fileId": "folder-a"} for _, kwargs in calls)
    asyncio.run(run())


@pytest.mark.parametrize("client", ["requests", "httpx"])
def test_wrapped_http_failure_preserves_date_header_without_exposing_diagnostics(client):
    header = "Wed, 21 Oct 2037 07:28:00 GMT"
    if client == "requests":
        response = requests.Response()
        response.status_code = 429
        response.headers["Retry-After"] = header
        original = requests.HTTPError(DIAGNOSTIC, response=response)
    else:
        response = httpx.Response(429, headers={"Retry-After": header}, request=httpx.Request("GET", "https://example.invalid"))
        original = httpx.HTTPStatusError(DIAGNOSTIC, request=response.request, response=response)
    wrapped = RuntimeError(DIAGNOSTIC)
    wrapped.__cause__ = original
    result = upstream_error(wrapped).to_mcp_result()
    assert result.meta["piflow"] == {"error_code": "upstream_unavailable", "http_status": 429, "retry_after": header}
    assert DIAGNOSTIC not in result.model_dump_json()


def test_unclassified_or_suppressed_errors_are_not_inferred_from_prose():
    original = RuntimeError("HTTP 503 Retry-After: 60")
    original.__context__ = requests.Timeout("private")
    original.__suppress_context__ = True
    assert upstream_cause(original) is None
    original.__cause__ = original
    assert upstream_cause(original) is None
    @typed_errors
    async def invoke():
        raise original
    with pytest.raises(RuntimeError) as caught:
        asyncio.run(invoke())
    assert caught.value is original


def test_model_omission_is_repaired_from_request_before_query(engine, files, monkeypatch):
    monkeypatch.setattr(connector, "_entrez_request", lambda *args: {
        "esearchresult": {"count": "4", "idlist": ["1", "2", "3", "4"]}})
    async def run():
        spec = {"steps": [{"key": "query", "tool": "query_pubchem_compounds",
            "arguments": {"search_type": "property", "limit": 5}}]}
        fixed = deepcopy(spec)
        fixed["steps"][0]["arguments"]["filters"] = [
            {"field": "MolecularWeight", "minimum": 100, "maximum": 500},
            {"field": "XLogP", "minimum": -1, "maximum": 5}]
        def repair(messages, definitions):
            assert not files.requests
            assert "filters" in messages[-1].content and "invalid_parameters" in messages[-1].content
            return action("remember", plan=fixed)
        dialogue = BareDialogue(action("load_mcp_tools", server="piflow-corpus", query="PubChem"),
            action("remember", plan=spec), repair, approve, text())
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(corpus_mcp.mcp)}))
        try:
            sid = session(service)
            events = await collect(service, sid, "PubChem 按属性找5条化合物，分子量100到500，XLogP在-1到5")
            assert not any(event["type"] == "interaction" for event in events)
            assert payload(service, sid, events)["plan"]["spec"]["steps"][0]["arguments"]["filters"] == fixed["steps"][0]["arguments"]["filters"]
            assert files.requests
            assert "选择其他数据集" not in "".join(event.get("text", "") for event in events)
        finally:
            await service.close()
    asyncio.run(run())


def test_owned_http_status_preserves_terminal_permission_failure(engine, monkeypatch):
    calls = []
    monkeypatch.setattr(connector, "get_settings", lambda: SimpleNamespace(
        corpus_route=SimpleNamespace(base_url="https://corpus.example.invalid")))
    def denied(url, **kwargs):
        calls.append((kwargs["params"]["cstr"], kwargs["params"].get("fileId")))
        response = requests.Response()
        response.status_code, response.url, response._content = 403, url, b"Forbidden"
        return response
    monkeypatch.setattr(connector.requests, "get", denied)
    async def run():
        dialogue = BareDialogue(*[remote("get_corpus_dataset_directory", cstr="record-a",
            **{TASK: {"complete_request": True}}) for _ in range(3)])
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(corpus_mcp.mcp)}))
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 CSTR=record-a 的目录")
            assert calls == [("record-a", None)]
            assert payload(service, sid, events)["error"]["error_code"] == "permission_denied"
            answer = "".join(event.get("text", "") for event in events if event["type"] == "message")
            assert "权限" in answer and "选择其他数据集" not in answer
        finally:
            await service.close()
    asyncio.run(run())


def test_unclassified_failure_does_not_repeat_unchanged_invocation(engine):
    async def run():
        backend = read_backend()
        dialogue = BareDialogue(load(), *[native("preview", complete=True, reference="a") for _ in range(3)])
        service = DatasetQA(engine, dialogue, with_fault(backend, lambda name, args: name == "preview"))
        try:
            events = await collect(service, session(service), "查看 reference=a 的目录")
            assert backend.calls == [("data", "preview", {"reference": "a"})]
            assert events[-1]["status"] == "COMPLETED" and events[-1]["outcome"] == "unavailable"
        finally:
            await service.close()
    asyncio.run(run())


def test_specific_format_question_survives_upstream_failure(engine):
    async def run():
        backend = read_backend()
        def ask(messages, definitions):
            assert_no_diagnostics([message.model_dump(mode="json") for message in messages])
            return action("request_input", missing="导出格式", question="需要 CSV 还是 JSONL？", options=["CSV", "JSONL"])
        dialogue = BareDialogue(load(), native("preview", reference="a"), ask)
        service = DatasetQA(engine, dialogue, with_fault(backend, lambda name, args: name == "preview"))
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 reference=a 的目录并导出")
            interaction, = [event for event in events if event["type"] == "interaction"]
            assert interaction["question"] == "需要 CSV 还是 JSONL？" and interaction["options"] == ["CSV", "JSONL"]
            assert_no_diagnostics(await service.get_session("alice", sid))
        finally:
            await service.close()
    asyncio.run(run())


def test_legacy_tainted_continuation_keeps_its_private_response_guard(engine):
    async def run():
        dialogue = BareDialogue(load(), action("remember", continuation="continue"),
            action("request_input", missing="对象", question=DIAGNOSTIC, options=[DIAGNOSTIC]))
        service = DatasetQA(engine, dialogue, read_backend().gateway())
        try:
            sid = session(service)
            parent = waiting(service, sid, "Old task")
            saved = json.loads(service.store.task("alice", sid, parent)["payload"])
            saved.update(diagnostics_exposed=True, private_diagnostics=True, response_labels={})
            with service.store.transaction() as conn:
                conn.execute(update(service.store.tasks).where(service.store.tasks.c.id == parent)
                    .values(payload=json.dumps(saved)))
            events = [event async for event in service.stream("alice", sid, "继续", "legacy-reply",
                Options(), parent_task_id=parent) if event is not None]
            assert events[-1]["status"] == "WAITING_INPUT"
            assert_no_diagnostics(events)
            assert_no_diagnostics(await service.get_session("alice", sid))
        finally:
            await service.close()
    asyncio.run(run())
