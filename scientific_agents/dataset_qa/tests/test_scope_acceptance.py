"""Scope review, cumulative search acceptance and file/link delivery contracts."""
import asyncio

import pytest

from mcp_servers.corpus_mcp import mcp
from ...bdbe.profile import PROFILE as BDBE_PROFILE
from ..capabilities import OBJECT, TASK
from ..contracts import Server
from ..mcp import MCPGateway
from ..operations import Operations
from ..planning import outcome_status, ResultContract, Check
from ..search import SearchProfile, SearchRun
from ..service import DatasetQA
from .assertions import assert_completed
from .test_dataset_qa import action, collect, engine, load, remote, result_cards, session
from .test_decisions import BareDialogue, goals, payload, seed, text
from .test_independent_outcomes import native, read_backend
from .test_bdbe_files import upstream
from .test_file_pipeline import files
from .test_planning import approve
from .test_bounded_discovery import SearchBackend, page


def test_final_answer_round_can_continue_omitted_work(engine):
    async def run():
        backend = read_backend()
        backend.items = [{"id": "a", "title": "Dataset A"}]
        def review(messages, definitions):
            assert any(value["function"]["name"].endswith("_preview") for value in definitions)
            assert "ENTIRE original request" in messages[0].content
            return goals({"description": "数据集详情", "tool": "inspect", "object": "candidate:1"},
                {"description": "目录结构", "tool": "preview", "object": "candidate:1"},
                calls=[native("inspect", **{OBJECT: "candidate:1"}),
                    native("preview", **{OBJECT: "candidate:1"})])(messages, definitions)
        dialogue = BareDialogue()
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            await seed(service, dialogue, sid)
            before = len(dialogue.inputs)
            dialogue.responses = [native("inspect", complete=True, **{OBJECT: "candidate:1"}), review, text()]
            events = await collect(service, sid, "查看 reference=a 的详情和目录", "inspect")
            assert events[-1]["status"] == "COMPLETED" and "outcome" not in events[-1]
            assert [name for _, name, _ in backend.calls] == ["search", "inspect", "preview"]
            assert len(result_cards(events)) == 2 and len(dialogue.inputs) - before == 3
        finally:
            await service.close()
    asyncio.run(run())


def test_simple_direct_success_keeps_the_same_model_rounds(engine):
    async def run():
        dialogue = BareDialogue(load(), native("inspect", complete=True, reference="a"), text("详情已取得。"))
        service = DatasetQA(engine, dialogue, read_backend().gateway())
        try:
            events = await collect(service, session(service), "查看 reference=a 的详情")
            assert events[-1]["status"] == "COMPLETED" and len(dialogue.inputs) == 3
            assert "详情已取得。" in "".join(event.get("text", "") for event in events)
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("pages,wanted,met", [([range(5), range(5, 6)], 6, True),
    ([range(5), range(4, 5)], 6, False)])
def test_count_checks_use_unique_cumulative_search_records(pages, wanted, met):
    search = SearchRun.create(SearchProfile(query="q", identity=["/id"]), {"q": "alpha"}, ["alpha"])
    operations, cards = Operations(), []
    key = operations.register("Find", {"server": "source", "name": "find"})
    operations.get(key)["search"] = search.state
    for index, numbers in enumerate(pages):
        rid, data = str(index), {"items": [{"id": number} for number in numbers], "healthy": index == 0}
        # These are receipts from pages of one query, not another keyword.
        search.state.update(index=0, done=False)
        search.record(data, "/items", rid)
        operations.start(key, rid)
        operations.finish(key, rid, result_id=rid)
        cards.append({"result_id": rid, "data": data})
    search.state["done"] = True
    saved = {"spec": {"outcomes": [{"key": "found", "description": "Find", "kind": "search",
        "checks": [{"path": "/items", "test": "at_least", "value": wanted}]}],
        "steps": [{"key": "find", "tool": "find", "produces": ["found"]}]},
        "operations": {"find": key}, "contracts": {"find": {"kind": "search"}}}
    assert (outcome_status(saved, operations, cards)["found"]["state"] == "accepted") is met
    saved["spec"]["outcomes"][0]["checks"] = [{"path": "/healthy", "test": "equals", "value": True}]
    assert outcome_status(saved, operations, cards)["found"]["state"] == "incomplete"


@pytest.mark.parametrize("wanted,pages", [(6, 2), (12, 3), (12.0, 3)])
def test_explicit_quantity_controls_paging_and_acceptance(engine, wanted, pages):
    async def run():
        backend = SearchBackend(lambda query, number: page(range((number-1)*5, min(number*5, int(wanted))), int(wanted)))
        backend.catalogue[0].meta["piflow"]["qa"]["result"] = {"kind": "search", "target_paths": ["/items"]}
        spec = {"outcomes": [{"key": "found", "description": "Find records", "kind": "search",
            "targets": [{"path": "/items", "test": "at_least", "value": wanted}]}],
            "steps": [{"key": "find", "tool": "find_assets", "arguments": {"phrase": "alpha", "per_page": 5,
                TASK: {"complete_request": False, "keywords": ["alpha"], "original_keywords": ["alpha"]}},
                "produces": ["found"]}]}
        dialogue = BareDialogue(action("load_mcp_tools", server="arbitrary-source"), action("remember", plan=spec), approve, text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, f"Find {wanted} alpha datasets")
            saved = payload(service, sid, events)
            assert len(backend.calls) == pages
            assert len(saved["operations"][0]["search"]["records"]) == wanted
            assert saved["plan"]["acceptance"]["found"]["targets_met"] is True
        finally:
            await service.close()
    asyncio.run(run())


def test_direct_search_uses_declared_quantity_without_a_plan(engine):
    async def run():
        backend = SearchBackend(lambda query, number: page(range((number-1)*5, min(number*5, 12)), 12))
        dialogue = BareDialogue(action("load_mcp_tools", server="arbitrary-source"),
            remote("find_assets", phrase="alpha", per_page=5, **{TASK: {
                "complete_request": True, "keywords": ["alpha"], "original_keywords": ["alpha"], "target_count": 12}}), text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "Find 12 alpha datasets")
            saved = payload(service, sid, events)
            assert len(backend.calls) == 3 and "plan" not in saved
            search = SearchRun(saved["operations"][0]["search"])
            assert search.view()["unique_count"] == search.view()["target_count"] == 12
            assert search.view()["target_met"] is True
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("state", ["complete", "partial", "unknown", None])
def test_file_coverage_remains_required_for_actual_file_artifacts(state):
    contract = ResultContract(kind="file_artifact", coverage="/coverage", requires=[Check(path="/downloadUrl")])
    value = {"downloadUrl": "https://files.example/file", "record_count": 100,
        "coverage": {"state": state, "requested_count": 2, "matched_count": 1}}
    assert contract.assess(value) == ("accepted" if state == "complete" else "incomplete")


@pytest.mark.parametrize("planned", [False, True])
@pytest.mark.parametrize("requested", [["data-17"], ["data-17", "data-18"]])
def test_direct_and_planned_download_entries_share_acceptance(engine, files, upstream, planned, requested):
    async def run():
        if planned:
            spec = {"outcomes": [{"key": "link", "description": "GenBank download entry", "kind": "download_link"}],
                "steps": [{"key": "download", "tool": "download_bdbe_genbank", "arguments": {"dataids": requested},
                    "operation": "download", "output_format": "gbff", "produces": ["link"]}]}
            dialogue = BareDialogue(action("remember", plan=spec), approve, text("Download entry is available."))
        else:
            dialogue = BareDialogue(remote("download_bdbe_genbank", dataids=requested,
                **{TASK: {"complete_request": True, "operation": "download", "output_format": "gbff"}}),
                text("Download entry is available."))
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(mcp)}), agent_profile=BDBE_PROFILE)
        try:
            sid = session(service)
            request = "Get GenBank download links for data IDs " + ", ".join(requested)
            events = await collect(service, sid, request)
            assert_completed(service, sid, events[-1])
            saved = payload(service, sid, events)
            receipt, = saved["operations"][0]["attempts"]
            assert receipt["acceptance"] == "accepted"
            card, = result_cards(events)
            value = card["data"]["items"][0]
            assert value["query"]["dataids"] == requested
            assert value["download_url"] == value["downloadUrl"] == upstream.calls[0]["url"]
            assert not {"resource", "coverage"} & value.keys()
            assert not service.artifacts.recent("alice") and not files.writes
            assert len(upstream.calls) == 1 and upstream.closed == [True]
            answer = "".join(event.get("text", "") for event in events)
            assert answer.count(value["download_url"]) == 1
            assert await collect(service, sid, request) == events and len(upstream.calls) == 1
        finally:
            await service.close()
    asyncio.run(run())
