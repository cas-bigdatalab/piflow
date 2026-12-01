"""Recovery remains bounded and independent of provider names and model choices."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

from fastmcp import FastMCP
import pytest

from mcp_servers.errors import http_error
from ..capabilities import SUPPORTING
from ..contracts import QAError, Server
from ..execution import Execution
from ..mcp import MCPGateway
from ..operations import Operations
from ..service import DatasetQA
from .assertions import assert_completed
from .test_dataset_qa import action, collect, engine, load, remote, result_cards, session
from .test_decisions import BareDialogue, configured, goals, payload, text
from .test_independent_outcomes import native, read_backend
from .test_runtime import RawDialogue


@pytest.mark.parametrize("status,code,safe,count", [
    (401, "authentication_required", True, 1), (403, "permission_denied", True, 1),
    (422, "invalid_parameters", True, 1), (500, "upstream_unavailable", True, 2),
    (429, "upstream_unavailable", True, 2), (503, "upstream_unavailable", False, 1),
    (404, "tool_failed", True, 1),
])
def test_typed_http_failures_survive_real_mcp_and_share_existing_retry_budget(status, code, safe, count):
    async def run():
        server, calls = FastMCP("arbitrary-data-service"), []

        @server.tool(annotations={"readOnlyHint": safe, "idempotentHint": safe})
        def fetch():
            calls.append(True)
            return http_error(status, "private upstream diagnostic")

        gateway = MCPGateway({"arbitrary": Server(server)})
        gateway.limits = replace(gateway.limits, retry_delay=0)
        async with gateway.session() as tools:
            await tools.load("arbitrary")
            with pytest.raises(QAError) as caught:
                await tools.call(next(iter(tools.loaded)), {})
            assert caught.value.code == code
            assert len(calls) == count
            assert not Operations.retryable({"retry_safe": safe, "error": {"code": code}}) or code in {
                "invalid_parameters", "tool_failed"}
    asyncio.run(run())


def test_transient_tool_failure_recovers_without_a_model_round():
    async def run():
        server, calls = FastMCP("recovering-source"), []

        @server.tool(annotations={"readOnlyHint": True, "idempotentHint": True})
        def fetch():
            calls.append(True)
            return http_error(503, "temporary") if len(calls) == 1 else {"rows": [1]}

        gateway = MCPGateway({"arbitrary": Server(server)})
        gateway.limits = replace(gateway.limits, retry_delay=0)
        async with gateway.session() as tools:
            await tools.load("arbitrary")
            _, result = await tools.call(next(iter(tools.loaded)), {})
            assert result.data == {"rows": [1]} and len(calls) == 2
    asyncio.run(run())


def test_success_resets_only_its_own_correction_scope():
    execution = Execution()
    first = execution.operations.register("first", {"server": "s", "name": "read"})
    second = execution.operations.register("second", {"server": "s", "name": "other_read"})
    first_scope = execution.correction_scope(operation_id=first)
    second_scope = execution.correction_scope(operation_id=second)
    error = QAError("invalid_parameters", "missing input")
    for scope in (first_scope, second_scope):
        assert execution.correct(error, 1, scope=scope) is None
    execution.corrected(operation_id=first)
    assert execution.correct(error, 1, scope=first_scope) is None
    execution.operations.start(first, "done")
    execution.operations.finish(first, "done", result_id="first-result")
    assert execution.correct(error, 1, scope=second_scope) is error


def test_three_independent_corrections_all_execute_without_extra_success_calls(engine):
    async def run():
        backend = configured()
        for tool in backend.catalog["data"][1:]:
            tool.meta["piflow"]["qa"]["atomic"] = True
        dialogue = BareDialogue(load(), goals(
            {"description": "详情", "tool": "inspect"}, {"description": "目录", "tool": "preview"},
            {"description": "样例", "tool": "sample"}),
            native("inspect", reference="a", unexpected=1), native("inspect", reference="a"),
            native("preview", reference="a", unexpected=2), native("preview", reference="a"),
            native("sample", reference="a", count=0), native("sample", reference="a", count=5),
            text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 reference=a 的详情、目录和五条样例")
            assert_completed(service, sid, events[-1])
            assert [name for _, name, _ in backend.calls] == ["inspect", "preview", "sample"]
            assert len(result_cards(events)) == 3 and len(dialogue.inputs) == 9
        finally:
            await service.close()
    asyncio.run(run())


def test_recoverable_failure_can_use_auxiliary_evidence_before_retry(engine):
    async def run():
        backend = read_backend()
        backend.catalog["data"][2].inputSchema["properties"]["section"] = {"type": "string"}
        original = backend.client
        failures = []

        def client(*args, **kwargs):
            connection = original(*args, **kwargs)
            dispatch = connection.call_tool

            async def call(name, arguments, **options):
                result = await dispatch(name, arguments, **options)
                if name == "preview" and not failures:
                    failures.append(True)
                    return SimpleNamespace(is_error=True, content=[])
                return result
            connection.call_tool = call
            return connection

        backend.client = client
        dialogue = BareDialogue(load(), native("preview", complete=True, reference="a"),
            remote("search", query="resource", **{SUPPORTING: True}),
            native("preview", complete=True, reference="a", section="top"), text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 reference=a 的目录")
            assert_completed(service, sid, events[-1])
            assert [name for _, name, _ in backend.calls] == ["preview", "search", "preview"]
            assert len(result_cards(events)) == 1 and len(dialogue.inputs) == 5
            assert "error" not in payload(service, sid, events)
        finally:
            await service.close()
    asyncio.run(run())


def test_exhausted_local_correction_does_not_cancel_an_independent_goal(engine):
    async def run():
        backend = read_backend()
        dialogue = BareDialogue(load(), goals({"description": "详情", "tool": "inspect"},
            {"description": "目录", "tool": "preview"}),
            *[native("inspect", reference="a", unexpected=i) for i in range(3)],
            native("preview", reference="a"))
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 reference=a 的详情和目录")
            assert [name for _, name, _ in backend.calls] == ["preview"]
            assert len(dialogue.inputs) == 6 and len(result_cards(events)) == 1
            assert events[-1]["outcome"] == "partial"
            assert payload(service, sid, events)["error"]["error_code"] == "invalid_parameters"
        finally:
            await service.close()
    asyncio.run(run())


def test_inventing_tool_names_does_not_allocate_new_correction_budgets(engine):
    async def run():
        backend = configured()
        dialogue = RawDialogue(*[action("unknown_"+str(i)) for i in range(3)])
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            events = await collect(service, session(service), "查看记录")
            assert len(dialogue.inputs) == 3 and not backend.calls
            assert events[-1]["outcome"] == "unavailable"
        finally:
            await service.close()
    asyncio.run(run())
