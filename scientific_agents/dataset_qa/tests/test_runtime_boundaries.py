"""Request meaning, execution facts and public delivery have distinct owners."""
import asyncio
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
from types import SimpleNamespace

from fastmcp import FastMCP
import httpx
import pytest

from ..capabilities import TASK, Profile, object_identity
from mcp_servers.errors import tool_error
from ..contracts import Limits, Options, QAError, Server
from ..mcp import MCPGateway, ToolSession, retry_after, tool_failure
from ..references import matching_objects
from ..service import DatasetQA
from .test_bounded_discovery import SearchBackend, page
from .test_continuation_atomicity import relation
from .test_dataset_qa import action, collect, engine, load, remote, result_cards, session
from .test_decisions import BareDialogue, goals, payload, text
from .test_independent_outcomes import native, read_backend
from .test_planning import approve
from .test_task_binding import waiting
from .assertions import assert_completed


def quantity_plan(test, count, *, dependent=False, soft=False):
    spec = {"outcomes": [{"key": "found", "description": "Find alpha records", "kind": "search",
        "targets" if soft else "checks": [{"path": "/items", "test": test, "value": count}]}],
        "steps": [{"key": "find", "tool": "find_assets", "produces": ["found"],
            "arguments": {"phrase": "alpha", "per_page": 5, TASK: {"complete_request": False,
                "keywords": ["alpha", "beta", "gamma", "delta"], "original_keywords": ["alpha"]}}}]}
    if dependent:
        spec["outcomes"].append({"key": "detail", "description": "First record detail", "kind": "inspect"})
        spec["steps"].append({"key": "detail", "tool": "inspect", "produces": ["detail"],
            "object": {"step": "find", "path": "/items/0"}})
    return spec


@pytest.mark.parametrize("planned_maximum", [None, 5])
def test_direct_quantity_survives_reusing_the_receipt_in_a_plan(engine, planned_maximum):
    async def run():
        backend = SearchBackend(lambda query, number: page(range(5), 5))
        backend.catalogue[0].meta["piflow"]["qa"]["result"] = {"kind": "search"}
        spec = quantity_plan("at_most", planned_maximum or 2, dependent=True)
        if planned_maximum is None:
            spec["outcomes"][0].pop("checks")
        spec["steps"][0]["arguments"][TASK].update(keywords=None, original_keywords=None)
        dialogue = BareDialogue(remote("find_assets", phrase="alpha", per_page=5, **{TASK: {
            "complete_request": False, "keywords": None, "original_keywords": None,
            "target_count": 2, "count_mode": "at_most"}}), action("remember", plan=spec), approve, text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "Show at most two alpha records and inspect the first")
            assert_completed(service, sid, events[-1])
            assert [name for name, _ in backend.calls] == ["find_assets", "inspect"]
            assert backend.calls[-1][1] == {"reference": "0"}
            assert len(result_cards(events)[0]["data"]["items"]) == 2
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.parametrize("deliver_search", [False, True])
def test_plan_step_quantity_gates_consumers_even_without_an_outcome_check(engine, exact, deliver_search):
    async def run():
        backend = SearchBackend(lambda query, number: page(range(2), 2))
        backend.catalogue[0].meta["piflow"]["qa"]["result"] = {"kind": "search"}
        spec = quantity_plan("at_least", 7, dependent=True)
        spec["outcomes"][0].pop("checks")
        if not deliver_search:
            spec["outcomes"].pop(0)
            spec["steps"][0]["produces"] = []
        spec["steps"][0]["arguments"][TASK].update(target_count=7, count_mode="at_least")
        if exact:
            spec["steps"][0]["arguments"][TASK].update(keywords=None, original_keywords=None)
        dialogue = BareDialogue(action("remember", plan=spec), approve, text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "Get at least seven alpha records before inspecting the first")
            saved = payload(service, sid, events)
            assert all(name != "inspect" for name, _ in backend.calls)
            detail = next(item for item in saved["operations"] if item["capability"]["name"] == "inspect")
            assert detail["unavailable_reason"] == "requirements_unmet" and not detail["attempts"]
            if deliver_search:
                assert saved["plan"]["acceptance"]["found"]["state"] == "incomplete"
        finally:
            await service.close()
    asyncio.run(run())


def test_stalled_pagination_releases_budget_for_queued_keywords(engine):
    async def run():
        backend = SearchBackend(lambda word, number: page(range(5), 100000) if word == "alpha" else page(range(5, 10), 5))
        dialogue = BareDialogue(remote("find_assets", phrase="alpha", **{TASK: {"complete_request": True,
            "keywords": ["alpha", "beta", "gamma", "delta"], "original_keywords": ["alpha"], "target_count": 10}}), text())
        service = DatasetQA(engine, dialogue, backend.gateway(Limits(max_calls=8)))
        try:
            events = await collect(service, session(service), "Find at least ten alpha records")
            assert_completed(service, None, events[-1])
            assert [(args["phrase"], args["page_number"]) for _, args in backend.calls] == [
                ("alpha", 1), ("alpha", 2), ("alpha", 3), ("beta", 1)]
            assert len(result_cards(events)[0]["data"]["items"]) == 10
            assert not any(event["type"] == "interaction" for event in events)
        finally:
            await service.close()
    asyncio.run(run())


def test_exact_page_shortfall_is_explained_as_a_known_quantity(engine):
    async def run():
        backend = SearchBackend(lambda query, number: page(range(2), 2))
        dialogue = BareDialogue(remote("find_assets", phrase="alpha", **{TASK: {"complete_request": True,
            "keywords": None, "original_keywords": None, "target_count": 4}}), text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "Get at least four alpha records from this page only")
            assert events[-1]["outcome"] == "partial" and len(backend.calls) == 1
            answer = "".join(event.get("text", "") for event in events if event["type"] == "message")
            assert "4 条" in answer and "还差 2 条" in answer and "进一步确认" not in answer
            assert result_cards(events) and service.store.display_results("alice", sid, events[-1]["task_id"])
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("test,count,total,delivered,calls", [
    ("at_most", 5, 15, 5, 1), ("equals", 12, 15, 12, 3), ("at_least", 12, 12, 12, 3)])
def test_count_contract_controls_fetch_acceptance_and_visible_rows(engine, test, count, total, delivered, calls):
    async def run():
        backend = SearchBackend(lambda query, number: page(range((number-1)*5, min(number*5, total)), total))
        backend.catalogue[0].meta["piflow"]["qa"]["result"] = {"kind": "search", "target_paths": ["/items"]}
        spec = quantity_plan(test, count)
        dialogue = BareDialogue(action("remember", plan=spec), approve, text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, f"Find {count} alpha records")
            saved = payload(service, sid, events)
            assert len(backend.calls) == calls
            assert saved["plan"]["spec"]["outcomes"][0]["checks"] == [
                {"path": "/items", "test": test, "value": count, "optional": False}]
            assert saved["plan"]["acceptance"]["found"]["state"] == "accepted"
            card, = result_cards(events)
            assert len(card["data"]["items"]) == delivered
            assert len(service.store.display_results("alice", sid, events[-1]["task_id"])[0]["data"]) == delivered
            assert len(dialogue.inputs) == 3
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("exact,retry_safe", [(False, True), (True, True), (True, False)])
def test_lookup_and_discovery_share_unique_rows_and_dependent_ordinals(engine, exact, retry_safe):
    async def run():
        rows = [{"cstr": "A01", "revision": 1}, {"cstr": "A01", "revision": 2}, {"cstr": "B02", "revision": 1}]
        backend = SearchBackend(lambda query, number: {"items": rows, "pagination": {"total": 3}})
        backend.catalogue[0].meta["piflow"]["qa"]["result"] = {"kind": "search", "target_paths": ["/items"]}
        backend.catalogue[0].meta["piflow"]["qa"]["search"]["identity"] = ["/cstr"]
        if not retry_safe:
            backend.catalogue[0].annotations = {}
        backend.catalogue[1].meta["piflow"]["qa"]["bind"] = {"reference": ["/cstr"]}
        spec = quantity_plan("equals", 2, dependent=True)
        spec["steps"][1]["object"]["path"] = "/items/1"
        if exact:
            spec["steps"][0]["arguments"][TASK].update(keywords=None, original_keywords=None)
        dialogue = BareDialogue(action("remember", plan=spec), approve, text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "List the first two alpha records, count each CSTR once, and inspect the second")
            assert_completed(service, sid, events[-1])
            assert backend.calls[-1] == ("inspect", {"reference": "B02"})
            cards = result_cards(events)
            selected = next(card["data"]["items"] for card in cards if "cstr" in card["data"]["items"][0])
            assert [row["cstr"] for row in selected] == ["A01", "B02"]
            assert payload(service, sid, events)["plan"]["acceptance"]["found"]["state"] == "accepted"
            assert len(backend.calls) == 2 and len(dialogue.inputs) == 3
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("planned", [False, True])
@pytest.mark.parametrize("mode,total,expected", [("equals", 15, 12), ("at_most", 15, 12), ("at_most", 2, 2)])
def test_quantity_meaning_is_shared_by_direct_planned_delivery_and_answer(engine, planned, mode, total, expected):
    async def run():
        backend = SearchBackend(lambda query, number: page(range((number-1)*5, min(number*5, total)), total))
        backend.catalogue[0].meta["piflow"]["qa"]["result"] = {"kind": "search", "target_paths": ["/items"]}
        steps = [action("remember", plan=quantity_plan(mode, 12)), approve] if planned else [remote(
            "find_assets", phrase="alpha", per_page=5, **{TASK: {"complete_request": True,
                "keywords": ["alpha", "beta", "gamma", "delta"], "original_keywords": ["alpha"],
                "target_count": 12, "count_mode": mode}})]
        dialogue = BareDialogue(*steps, text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, f"Find {mode} 12 alpha records")
            assert_completed(service, sid, events[-1])
            assert len(result_cards(events)[0]["data"]["items"]) == expected
            context = json.loads(dialogue.inputs[-1][0][1].content)
            summary, = context["search_outcomes"]
            assert summary["delivery_count"] == expected
            assert summary["quantity_met"] and summary["shortfall"] == 0
            assert summary["required_minimum"] == (12 if mode == "equals" else 0)
            assert summary["maximum"] == 12
            assert "target_met" not in summary and "minimum" not in summary
            assert len(dialogue.inputs) == (3 if planned else 2)
        finally:
            await service.close()
    asyncio.run(run())


def test_exact_direct_lookup_applies_the_same_count_cap(engine):
    async def run():
        backend = SearchBackend(lambda query, number: page(range(15), 15))
        dialogue = BareDialogue(remote("find_assets", phrase="alpha", **{TASK: {"complete_request": True,
            "keywords": None, "original_keywords": None, "target_count": 12, "count_mode": "equals"}}), text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "Return exactly 12 alpha records from this lookup")
            assert_completed(service, sid, events[-1])
            assert len(backend.calls) == 1 and len(result_cards(events)[0]["data"]["items"]) == 12
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.parametrize("mode", ["at_least", "equals"])
def test_direct_shortfall_preserves_results_without_claiming_completion(engine, exact, mode):
    async def run():
        backend = SearchBackend(lambda query, number: page([1, 1, 2], 3))
        dialogue = BareDialogue(remote("find_assets", phrase="alpha", **{TASK: {"complete_request": True,
            "keywords": None if exact else ["alpha", "beta", "gamma", "delta"],
            "original_keywords": None if exact else ["alpha"], "target_count": 12, "count_mode": mode}}), text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, f"Find {mode} 12 alpha records")
            assert events[-1]["status"] == "COMPLETED" and events[-1]["outcome"] == "partial"
            assert [row["id"] for row in result_cards(events)[0]["data"]["items"]] == ["1", "2"]
            assert len(backend.calls) == (1 if exact else 4)
        finally:
            await service.close()
    asyncio.run(run())


def test_repeated_middle_page_does_not_skip_an_advertised_next_page(engine):
    async def run():
        backend = SearchBackend(lambda query, number: page(range(5) if number < 3 else range(5, 10), 15))
        dialogue = BareDialogue(remote("find_assets", phrase="alpha", **{TASK: {"complete_request": True,
            "keywords": ["alpha", "beta", "gamma", "delta"], "original_keywords": ["alpha"]}}), text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "Find alpha records")
            assert_completed(service, sid, events[-1])
            assert [(args["phrase"], args["page_number"]) for _, args in backend.calls] == [("alpha", 1), ("alpha", 2), ("alpha", 3)]
            assert len(result_cards(events)[0]["data"]["items"]) == 10
            assert not any(event["type"] == "interaction" for event in events)
        finally:
            await service.close()
    asyncio.run(run())


def test_known_rate_limit_outlives_insufficient_turn_budget_without_becoming_unknown(engine):
    async def run():
        calls = []
        server = FastMCP("rate-limited-data")
        @server.tool(annotations={"readOnlyHint": True, "idempotentHint": True},
            meta={"piflow": {"qa": {"atomic": True, "object": ""}}})
        def inspect():
            calls.append(True)
            return tool_error("upstream_unavailable", "private response", http_status=429, retry_after="6")
        dialogue = BareDialogue(remote("inspect", **{TASK: {"complete_request": True}}))
        gateway = MCPGateway({"data": Server(server)}, limits=Limits(turn_timeout=8, timeout=30))
        service = DatasetQA(engine, dialogue, gateway)
        try:
            sid = session(service)
            events = await collect(service, sid, "Read the available data")
            saved = payload(service, sid, events)
            assert calls == [True]
            assert saved["error"]["error_code"] == "upstream_unavailable"
            assert all(item["state"] != "unknown" for item in saved["operations"])
            answer = "".join(event.get("text", "") for event in events if event["type"] == "message")
            assert "暂时不可用" in answer and "先确认" not in answer and "尚未确认" not in answer
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("isolated", [False, True])
def test_parallel_call_inherits_the_remaining_deadline(isolated):
    async def run():
        calls = []
        server = FastMCP("limited-deadline")
        @server.tool(annotations={"readOnlyHint": True, "idempotentHint": True})
        def read():
            calls.append(True)
            return tool_error("upstream_unavailable", "limited", http_status=429, retry_after="6")
        async with MCPGateway({"data": Server(server)}, limits=Limits(timeout=30)).session() as tools:
            await tools.load("data")
            tools.deadline = asyncio.get_running_loop().time()+1
            call = tools.call_isolated if isolated else tools.call
            with pytest.raises(QAError) as caught:
                await call(next(iter(tools.loaded)), {})
            assert caught.value.code == "upstream_unavailable" and caught.value.status == 429
            assert calls == [True]
    asyncio.run(run())


@pytest.mark.parametrize("phase,expected,calls_count", [
    ("backoff", "upstream_unavailable", 1), ("request", "execution_unknown", 2)])
def test_timeout_preserves_a_known_failure_only_until_the_next_dispatch(monkeypatch, phase, expected, calls_count):
    async def run():
        calls = []
        server = FastMCP("interrupted-retry")
        @server.tool(annotations={"readOnlyHint": True, "idempotentHint": True})
        async def read():
            calls.append(True)
            if len(calls) == 1:
                return tool_error("upstream_unavailable", "limited", http_status=429)
            await asyncio.Event().wait()
        async def stalled_backoff(*args):
            await asyncio.Event().wait()
        gateway = MCPGateway({"data": Server(server)}, limits=Limits(timeout=1, retry_delay=0))
        async with gateway.session() as tools:
            await tools.load("data")
            if phase == "backoff":
                monkeypatch.setattr(tools, "retry", stalled_backoff)
            with pytest.raises(QAError) as caught:
                await tools.call(next(iter(tools.loaded)), {})
            assert caught.value.code == expected and len(calls) == calls_count
    asyncio.run(run())


@pytest.mark.parametrize("soft", [False, True])
def test_only_soft_shortfall_can_release_a_dependent_step(engine, soft):
    async def run():
        backend = SearchBackend(lambda query, number: page(range(2), 2))
        backend.catalogue[0].meta["piflow"]["qa"]["result"] = {"kind": "search", "target_paths": ["/items"]}
        dialogue = BareDialogue(action("remember", plan=quantity_plan("at_least", 12, dependent=True, soft=soft)), approve, text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "Find alpha records, then inspect the first when the requirement is met")
            saved = payload(service, sid, events)
            assert [name for name, _ in backend.calls].count("inspect") == int(soft)
            assert len(backend.calls) == 4 + int(soft)
            assert saved["plan"]["acceptance"]["found"]["state"] == ("accepted" if soft else "incomplete")
            assert result_cards(events)
            assert len(dialogue.inputs) == 2 + int(soft)
            if not soft:
                assert events[-1]["outcome"] == "partial"
                answer = "".join(event.get("text", "") for event in events if event["type"] == "message")
                assert "尚未达到本次要求的 12 条" in answer
                assert "已为您完成：Find alpha records" not in answer
        finally:
            await service.close()
    asyncio.run(run())


def test_composite_namespace_cannot_select_a_record():
    descriptor = Profile(collection="/items", search={"query": "q", "identity": ["/source", "/db", "/id"],
        "identity_mode": "composite"})
    card = {"result_id": "source", "object_identity": object_identity(descriptor),
        "data": {"items": [{"source": "catalogue", "db": "namespace", "id": "R-101"}]}}
    assert matching_objects(card, "namespace") == []
    assert matching_objects(card, "catalogue") == []
    assert matching_objects(card, "R-101")[0]["path"] == "/items/0"
    card["data"]["items"].append({"source": "catalogue", "db": "other", "id": "R-101"})
    assert len(matching_objects(card, "R-101")) == 2


@pytest.mark.parametrize("merged", [False, True])
def test_legacy_selection_recovers_source_contract_and_ignores_foreign_keys(engine, merged):
    service = DatasetQA(engine, BareDialogue(), read_backend().gateway())
    sid = session(service)
    task, _ = service.store.submit("alice", sid, "seed", {"message": "seed"}, None, service.owner)
    card = {"result_id": "legacy", "view_type": "table", "data": {"items": [{"cstr": "CSTR-A", "parent_id": "PARENT"}]}}
    saved = {"message": "seed", "operations": [{"attempts": [{"state": "succeeded", "result_id": "legacy",
        "tool": {"server": "piflow-corpus", "name": "search_corpus_datasets"}}]}]}
    service.store.write("alice", sid, task["id"], card=card, payload=saved)
    rid, path = "legacy", "/items/0"
    if merged:
        rid, path = "merged", "/0"
        saved["delivery_lineage"] = {rid: {"0": {"result_id": "legacy", "path": "/items/0"}}}
        service.store.write("alice", sid, task["id"], payload=saved, card={
            "result_id": rid, "view_type": "table", "data": card["data"]["items"],
            "object_identity": {"path": "", "collection": True, "fields": ["/cstr", "/id"]}})
    assert service.store.object_reference("alice", sid, "PARENT", result_id=rid) == []
    assert service.store.object_reference("alice", sid, "CSTR-A", result_id=rid) == [
        {"result_id": rid, "path": path, "kind": "object"}]


def test_unique_remaining_task_is_restored_after_explicit_completion(engine):
    async def run():
        dialogue = BareDialogue()
        service = DatasetQA(engine, dialogue, read_backend().gateway())
        try:
            sid = session(service)
            # Both tasks enter WAITING_INPUT through actual model turns.
            dialogue.responses = [load(), goals({"description": "Task A", "tool": "inspect"}),
                action("request_input", missing="record", question="Task A: which record?")]
            first = (await collect(service, sid, "Task A needs details", "A"))[-1]["task_id"]
            dialogue.responses = [relation("new", goals({"description": "Task B", "tool": "inspect"})),
                action("request_input", missing="record", question="Task B: which record?")]
            second = (await collect(service, sid, "Start independent task B", "B"))[-1]["task_id"]
            dialogue.responses = [relation("continue", native("inspect", reference="b")), text()]
            completed = [event async for event in service.stream("alice", sid, "reference=b", "reply-B", Options(),
                parent_task_id=second) if event is not None]
            assert completed[-1]["status"] == "COMPLETED"
            def continue_remaining(messages, definitions):
                pending = json.loads(messages[1].content)["pending"]
                assert pending["task_id"] == first and pending["question"] == "Task A: which record?"
                return relation("continue", native("inspect", reference="a"))(messages, definitions)
            dialogue.responses = [continue_remaining, text()]
            events = await collect(service, sid, "继续剩下的任务，reference=a", "remaining")
            assert payload(service, sid, events)["parent_task_id"] == first
            assert service.store.task("alice", sid, first)["status"] == "COMPLETED"
            assert not service.store.pending_questions("alice", sid)
        finally:
            await service.close()
    asyncio.run(run())


def test_multiple_waiting_tasks_are_candidates_not_an_implicit_parent(engine):
    async def run():
        dialogue = BareDialogue()
        service = DatasetQA(engine, dialogue, read_backend().gateway())
        try:
            sid = session(service)
            first, second = waiting(service, sid, "A"), waiting(service, sid, "B")
            def select(messages, definitions):
                context = json.loads(messages[1].content)
                assert context["pending"] is None
                assert {item["task_id"] for item in context["pending_tasks"]} == {first, second}
                choice = action("remember", continuation="continue", continuation_task_id=first)
                call = native("inspect", reference="a")(messages, definitions)
                return choice.model_copy(update={"tool_calls": [*choice.tool_calls, *call.tool_calls]})
            dialogue.responses = [load(), select, text()]
            events = await collect(service, sid, "继续 A，reference=a", "choose-A")
            assert payload(service, sid, events)["parent_task_id"] == first
            assert service.store.task("alice", sid, first)["status"] == "COMPLETED"
            assert service.store.task("alice", sid, second)["status"] == "WAITING_INPUT"
        finally:
            await service.close()
    asyncio.run(run())


def test_clarification_publishes_completed_requested_work_and_replay_is_stable(engine):
    async def run():
        backend = read_backend()
        dialogue = BareDialogue(load(), goals({"description": "详情", "tool": "inspect"},
            {"description": "目录", "tool": "preview"}), native("inspect", reference="a"),
            action("request_input", missing="导出格式", question="CSV 还是 JSONL？", options=["CSV", "JSONL"]))
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "先给 reference=a 的详情，再确认导出格式", "clarify")
            assert events[-1]["status"] == "WAITING_INPUT"
            assert len(result_cards(events)) == 1
            assert len(service.store.display_results("alice", sid, events[-1]["task_id"])) == 1
            assert sum(item["kind"] == "RESULT_CARD" for item in service.store.history("alice", sid)[0]) == 1
            interaction, = [event for event in events if event["type"] == "interaction"]
            assert interaction["question"] == "CSV 还是 JSONL？"
            assert await collect(service, sid, "先给 reference=a 的详情，再确认导出格式", "clarify") == events
            assert len(backend.calls) == 1
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("budget,expected", [(120, True), (10, False)])
def test_retry_after_waits_or_stops_within_deadline(monkeypatch, budget, expected):
    async def run():
        waits = []
        async def sleep(seconds):
            waits.append(seconds)
        monkeypatch.setattr(asyncio, "sleep", sleep)
        response = httpx.Response(503, headers={"Retry-After": "60"}, request=httpx.Request("GET", "https://example.invalid"))
        error = httpx.HTTPStatusError("unavailable", request=response.request, response=response)
        async with AsyncExitStack() as stack:
            tools = ToolSession(MCPGateway(), {}, stack)
            assert await tools.retry(error, 0, asyncio.get_running_loop().time()+budget, "s", "call") is expected
            assert waits == ([60] if expected else [])
    asyncio.run(run())


def test_retry_after_parses_dates_and_typed_failures_without_reading_error_prose():
    date = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=60), usegmt=True)
    assert 58 <= retry_after(QAError("upstream_unavailable", "private", detail={"retry_after": date})) <= 60
    assert retry_after(QAError("upstream_unavailable", "Retry-After: 60")) == 0
    for value in (True, "bad", float("nan"), -1):
        assert retry_after(QAError("upstream_unavailable", "private", detail={"retry_after": value})) == 0
    opaque = SimpleNamespace(is_error=True, content=[SimpleNamespace(type="text", text="HTTP 503 Retry-After: 60")])
    failure = tool_failure(opaque)
    assert failure.code == "tool_failed" and retry_after(failure) == 0


@pytest.mark.parametrize("safe,budget,expected_calls", [(True, 120, 2), (True, 10, 1), (False, 120, 1)])
def test_real_mcp_retry_preserves_upstream_delay_and_safety(monkeypatch, safe, budget, expected_calls):
    async def run():
        waits, calls = [], []
        server = FastMCP("retry-source")
        @server.tool(annotations={"readOnlyHint": safe, "idempotentHint": safe})
        def fetch():
            calls.append(True)
            return tool_error("upstream_unavailable", "private failure", http_status=429, retry_after=60) if len(calls) == 1 else {"ok": True}
        async def sleep(seconds):
            waits.append(seconds)
        monkeypatch.setattr(asyncio, "sleep", sleep)
        gateway = MCPGateway({"s": Server(server)}, limits=Limits(timeout=budget))
        async with gateway.session() as tools:
            await tools.load("s")
            if expected_calls == 2:
                _, output = await tools.call(next(iter(tools.loaded)), {})
                assert output.data == {"ok": True}
            else:
                with pytest.raises(QAError) as error:
                    await tools.call(next(iter(tools.loaded)), {})
                assert error.value.code == "upstream_unavailable" and error.value.status == 429
            assert len(calls) == expected_calls
            assert [value for value in waits if value] == ([60] if expected_calls == 2 else [])
    asyncio.run(run())


@pytest.mark.parametrize("selected,expected_calls,status", [("namespace", 1, "WAITING_INPUT"), ("R-101", 2, "COMPLETED")])
def test_scalar_selection_uses_record_identity_through_the_real_runtime(engine, selected, expected_calls, status):
    async def run():
        backend = SearchBackend(lambda query, number: {"items": [
            {"source": "catalogue", "db": "namespace", "id": "R-101"}], "pagination": {"total": 1}})
        backend.catalogue[0].meta["piflow"]["qa"]["search"].update(
            identity=["/source", "/db", "/id"], identity_mode="composite")
        dialogue = BareDialogue(remote("find_assets", phrase="alpha",
            **{TASK: {"complete_request": True, "keywords": None, "original_keywords": None}}), text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            seeded = await collect(service, sid, "Find alpha", "seed")
            assert seeded[-1]["status"] == "COMPLETED" and len(backend.calls) == 1
            dialogue.responses = [native("inspect", complete=True), text()] if status == "COMPLETED" else [
                native("inspect", complete=True), action("request_input", missing="记录标识", question="请选择候选记录 R-101。")]
            events = await collect(service, sid, "查看所选记录详情", "select", selected_dataset_id=selected)
            assert events[-1]["status"] == status
            assert len(backend.calls) == expected_calls
            if status == "COMPLETED":
                assert backend.calls[-1] == ("inspect", {"reference": "R-101"})
        finally:
            await service.close()
    asyncio.run(run())


def test_interrupted_delivery_applies_the_same_collection_cap(engine):
    service = DatasetQA(engine, BareDialogue(), read_backend().gateway())
    sid = session(service)
    task, _ = service.store.submit("alice", sid, "interrupted", {"message": "Find at most five"}, None, service.owner)
    data = page(range(15), 15)
    from ..operations import Operations
    from ..search import SearchProfile, SearchRun
    operations = Operations()
    oid = operations.register("Find", {"server": "s", "name": "find"})
    operation = operations.get(oid)
    search = SearchRun.create(SearchProfile(query="q", identity=["/id"]), {"q": "alpha"}, ["alpha"])
    search.record(data, "/items", "raw")
    operation["search"] = search.state
    operations.start(oid, "call", {"server": "s", "name": "find"}, True, presentation={
        "family": "s/find", "kind": "collection", "path": "/items", "identity": ["/id"]})
    operations.finish(oid, "call", result_id="raw")
    saved = {"message": "Find at most five", "operations": operations.items,
        "plan": {"spec": quantity_plan("at_most", 5), "operations": {"find": oid}}}
    service.store.write("alice", sid, task["id"], payload=saved,
        card={"result_id": "raw", "view_type": "table", "data": data})
    service.store.finish("alice", sid, task["id"], "CANCELLED")
    assert len(service.store.display_results("alice", sid, task["id"])[0]["data"]) == 5
    assert len(service.store.selected_results("alice", sid, ["raw"])[0]["data"]["items"]) == 15


@pytest.mark.parametrize("merge_path", [None, "/other"])
def test_a_selected_page_delivers_the_whole_verified_collection(engine, merge_path):
    async def run():
        backend = SearchBackend(lambda query, number: {
            **page(range((number-1)*5, min(number*5, 12)), 12), "other": []})
        backend.catalogue[0].meta["piflow"]["qa"]["result"] = {"kind": "search"}
        dialogue = BareDialogue(action("remember", plan=quantity_plan("at_least", 12)), approve, text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        deliver = service._deliver
        async def select_page(user, sid, tid, arguments, saved, execution=None, **options):
            # A model can select just one page; that must not discard the
            # other pages used to satisfy this requested logical collection.
            if execution:
                arguments = {"result_ids": [execution.operations.items[0]["search"]["result_ids"][0]], "merge_path": merge_path}
            return await deliver(user, sid, tid, arguments, saved, execution, **options)
        service._deliver = select_page
        try:
            events = await collect(service, session(service), "Find at least 12 alpha records")
            assert len(result_cards(events)[0]["data"]["items"]) == 12
            assert len(backend.calls) == 3 and len(dialogue.inputs) == 3
        finally:
            await service.close()
    asyncio.run(run())
