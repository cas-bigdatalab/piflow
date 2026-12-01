"""Declared identity lookups reuse discovery, object binding and the QA loop."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from mcp_servers import corpus_mcp
from ..capabilities import OBJECT, SUPPORTING, TASK, inputs, profile, request_identifiers
from ..context import encode
from ..contracts import Limits, QAError, Server
from ..mcp import MCPGateway, Tool
from ..service import DatasetQA
from .assertions import assert_completed
from .test_dataset_qa import Backend, action, collect, definition, engine, remote, result_cards, session
from .test_decisions import BareDialogue, goals, payload, text


@pytest.mark.parametrize("field", ["asset_key", "reference"])
@pytest.mark.parametrize("template,accepted", [
    ("查看 {value} 的目录", False),
    ("先介绍 {field}，再查看 {value}", False),
    ("{field}={value}", True),
    ("{field}:{value}", True),
    ('{{"{field}":"{value}"}}', True),
    ("{field}：{value}", True),
    ("{field} 是 {value}", True),
    ("{field}的值为“{value}”", True),
    ("按 {field} 查询 {value} 的目录", True),
    ("{field} {value}", True),
    ("{field} IS {value}.", True),
    ("not_{field}={value}", False),
    ("{field}={value}-other，另外还有 {value}", False),
])
def test_declared_policy_is_generic_and_accepts_natural_field_labels(field, template, accepted):
    value = "team/records-v2"
    tool = Tool("unfamiliar", "inspect", "Inspect an object", {
        "type": "object", "properties": {field: {"type": "string"}}, "required": [field]}, {},
        {"piflow": {"qa": {"bind": {field: ["/key"]}, "identifier_lookup": {field: "locate"}}}})
    message = template.format(field=field, value=value)
    assert request_identifiers(tool, {field: value}, message) == ({field: value} if accepted else {})
    assert inputs(tool, {}, {"key": value}) == {field: value}
    unrestricted = replace(tool, meta={"piflow": {"qa": {"bind": {field: ["/key"]}}}})
    assert request_identifiers(unrestricted, {field: value}, "查看 " + value) == {field: value}
    assert unrestricted.plan_signature == tool.plan_signature


@pytest.mark.parametrize("lookup", [{"unknown": "search"}, {"reference": ""}])
def test_lookup_configuration_requires_a_bound_field_and_tool(lookup):
    tool = Tool("data", "inspect", "", {"type": "object", "properties": {"reference": {"type": "string"}}}, {},
        {"piflow": {"qa": {"bind": {"reference": ["/id"]}, "identifier_lookup": lookup}}})
    with pytest.raises(QAError, match="标识检索"):
        profile(tool)


def test_lookup_preparation_is_bounded_and_stays_on_the_declaring_server():
    backend = Backend()
    backend.catalog["data"][0].meta = {"piflow": {"qa": {"collection": "/items", "search": {
        "query": "query", "identity": ["/id"]}}}}
    backend.catalog["data"][1].meta = {"piflow": {"qa": {"bind": {"reference": ["/id"]},
        "identifier_lookup": {"reference": "search"}}}}
    backend.catalog["compute"].append(deepcopy(backend.catalog["data"][0]))

    async def run():
        gateway = backend.gateway(limits=Limits(max_tools=2))
        async with gateway.session() as tools:
            await tools.tools("data")
            await tools.tools("compute")
            tools.prime("inspect")
            assert [(t.server, t.name) for t in tools.loaded.values()] == [("data", "inspect"), ("data", "search")]
            assert len(encode(tools.definitions())) <= tools.limits.schema_chars
            assert backend.calls == []
        async with gateway.session() as tools:
            tools.prime("inspect")
            assert {t.name for t in tools.loaded.values()} == {"inspect", "search"}
        assert backend.lists == ["data", "compute"]
    asyncio.run(run())


@pytest.mark.parametrize("rank", [1, 2, 3])
@pytest.mark.parametrize("budget", ["tools", "schema"])
def test_each_recalled_operation_keeps_its_lookup_within_the_loading_budget(rank, budget):
    backend = Backend()
    leaders = [definition(f"context_{i}", {"value": {"type": "string"}}) for i in range(rank)]
    dependent = definition("inspect", {"reference": {"type": "string"}}, ["reference"])
    dependent.meta = {"piflow": {"qa": {"bind": {"reference": ["/id"]},
        "identifier_lookup": {"reference": "locate"}}}}
    locate = definition("locate", {"query": {"type": "string"}})
    locate.meta = {"piflow": {"qa": {"collection": "/items", "search": {"query": "query"}}}}
    backend.catalog = {"data": [*leaders, dependent, locate]}

    async def run():
        gateway = backend.gateway(limits=Limits(max_tools=4))
        async with gateway.session() as tools:
            await tools.tools("data")
            if budget == "schema":
                candidates = tools.cached_tools("data")
                # Enough room for the leading tools and the consumer, but not
                # its prerequisite. Never expose that broken pair as executable.
                gateway.limits = replace(gateway.limits,
                    schema_chars=len(encode([tool.definition() for tool in candidates[:-1]])))
                tools.limits = gateway.limits
            tools.prime("")  # Stable equal scores put the dependent at each rank.
            names = [tool.name for tool in tools.loaded.values()]
            assert names[0] == "context_0"
            assert "inspect" not in names or "locate" in names
            assert len(names) <= 4 and len(encode(tools.definitions())) <= tools.limits.schema_chars
            if budget == "tools" and rank < 3:
                assert {"inspect", "locate"} <= set(names)
            assert backend.calls == []
    asyncio.run(run())


def test_full_directory_request_recalls_the_declared_lookup_on_cold_and_warm_catalogues():
    async def run():
        gateway = MCPGateway({"piflow-corpus": Server(corpus_mcp.mcp)})
        for _ in range(2):
            async with gateway.session() as tools:
                await tools.prepare("我想看一下共和县光伏观测站campbell仪器观测数据这个数据集的目录结构")
                names = {tool.name for tool in tools.loaded.values()}
                assert {"get_corpus_dataset_directory", "search_corpus_datasets"} <= names
                assert len(names) <= 4
                assert len(encode(tools.definitions())) <= tools.limits.schema_chars
    asyncio.run(run())


@pytest.fixture
def corpus(monkeypatch):
    state = SimpleNamespace(calls=[], items=[{"cstr": "real-001", "title": "Dataset"}])

    def search(**kwargs):
        state.calls.append(("search", kwargs["filters"]["keywords"]))
        return {"items": deepcopy(state.items), "pagination": {"total": len(state.items)}}

    def fetch(kind, cstr):
        state.calls.append((kind, cstr))
        assert cstr in {row["cstr"] for row in state.items}
        if kind == "detail":
            return deepcopy(next(row for row in state.items if row["cstr"] == cstr))
        if kind == "directory":
            return {"code": 200, "data": [{"name": "README.md", "fileId": "readme", "isFile": True}]}
        return {"code": 200, "data": {"downloadUrl": "https://example.invalid/sample.jsonl"}}

    monkeypatch.setattr(corpus_mcp, "list_dataset_details", search)
    monkeypatch.setattr(corpus_mcp, "get_dataset_detail_by_cstr", lambda cstr: fetch("detail", cstr))
    monkeypatch.setattr(corpus_mcp, "get_dataset_directory", lambda cstr, **kwargs: fetch("directory", cstr))
    monkeypatch.setattr(corpus_mcp, "get_dataset_sampler", lambda cstr, **kwargs: fetch("sample", cstr))
    return state


def lookup(keyword):
    return remote("search_corpus_datasets", query=keyword, **{SUPPORTING: True,
        TASK: {"complete_request": False, "keywords": None, "original_keywords": None}})


def operate(name, **arguments):
    return remote(name, **arguments, **{TASK: {"complete_request": True, "operation": name}})


def qa(engine, dialogue):
    return DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(corpus_mcp.mcp)}))


@pytest.mark.parametrize("keyword", ["Murphyyyy/RIGen-Xonotic-Dataset", "Archive/Temperature", "SA-CORPUS-B031", "共和县光伏观测站campbell仪器观测数据"])
@pytest.mark.parametrize("tool,kind,message", [
    ("get_corpus_dataset_directory", "directory", "我想看{keyword}的目录结构"),
    ("get_corpus_dataset_detail", "detail", "我想看{keyword}的来源和作者详情"),
    ("sample_corpus_dataset", "sample", "请从{keyword}随机采样五条数据"),
])
def test_keywords_are_looked_up_and_returned_objects_supply_ids(engine, corpus, keyword, tool, kind, message):
    corpus.items[0]["title"] = keyword

    async def run():
        dialogue = BareDialogue(lookup(keyword), operate(tool, **{OBJECT: "object:1"}), text("已取得结果。"))
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            events = await collect(service, sid, message.format(keyword=keyword))
            assert_completed(service, sid, events[-1])
            assert corpus.calls == [("search", keyword), (kind, "real-001")]
            assert len(dialogue.inputs) == 3
            assert not payload(service, sid, events).get("error")
            for name in (tool, "search_corpus_datasets"):
                assert any(d["function"]["name"].endswith("_" + name) for d in dialogue.inputs[0][1])
        finally:
            await service.close()
    asyncio.run(run())


def test_full_user_wording_can_search_then_deliver_directory_without_tool_discovery(engine, corpus):
    keyword = "共和县光伏观测站campbell仪器观测数据"
    corpus.items[0]["title"] = keyword + "集"

    async def run():
        def first(messages, definitions):
            names = {item["function"]["name"].split("_", 2)[-1] for item in definitions}
            assert {"search_corpus_datasets", "get_corpus_dataset_directory"} <= names
            return lookup(keyword)(messages, definitions)

        dialogue = BareDialogue(first, operate("get_corpus_dataset_directory", **{OBJECT: "object:1"}), text())
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            events = await collect(service, sid, f"我想看一下{keyword}这个数据集的目录结构")
            assert_completed(service, sid, events[-1])
            assert corpus.calls == [("search", keyword), ("directory", "real-001")]
            assert len(result_cards(events)) == 1 and len(dialogue.inputs) == 3
            assert not payload(service, sid, events).get("error")
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("field,keyword", [("生命科学", None), ("地球科学", None), ("生命科学", "基因")])
def test_declared_field_filters_reach_http_and_remain_fixed_during_keyword_paging(engine, monkeypatch, field, keyword):
    from services import corpus_connector_service as upstream

    calls = []
    rows = [{"id": str(i), "cstr": f"record-{i}", "title": f"Sample {i}", "field": field} for i in range(6)]

    def post(url, *, params, json, timeout):
        assert url.endswith("/dataset.page")
        calls.append((deepcopy(params), deepcopy(json)))
        start = (params["pageNum"] - 1) * params["pageSize"]
        body = {"code": 200, "data": {"content": rows[start:start + params["pageSize"]], "totalElements": len(rows)}}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: deepcopy(body))

    monkeypatch.setattr(upstream, "_fetch_all_connector_details", lambda: {})
    monkeypatch.setattr(upstream.requests, "post", post)

    async def run():
        arguments = {"field": field, "sources": ["source-a"]}
        directive = {"complete_request": True, "keywords": None, "original_keywords": None}
        if keyword:
            arguments["query"] = keyword
            directive.update(keywords=[keyword], original_keywords=[keyword], target_count=6)
        dialogue = BareDialogue(remote("search_corpus_datasets", **arguments, **{TASK: directive}), text())
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            events = await collect(service, sid, f"找{field}领域的数据集" + (f"，与{keyword}有关，至少6条" if keyword else ""))
            assert_completed(service, sid, events[-1])
            expected_filters = {"field": field, "sources": ["source-a"]}
            if keyword:
                expected_filters["keywords"] = keyword
            assert calls == [({"pageNum": page, "pageSize": 5}, expected_filters)
                for page in ([1, 2] if keyword else [1])]
            card, = result_cards(events)
            assert [row["cstr"] for row in card["data"]["items"]] == [row["cstr"] for row in rows[:6 if keyword else 5]]
            assert len(dialogue.inputs) == 2
            assert not payload(service, sid, events).get("error")
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("keyword,message", [
    ("Collection/Readings", "查看 {keyword} 的目录结构"),
    ("共和县光伏观测站campbell仪器观测数据", "我想看一下{keyword}这个数据集的目录结构"),
])
def test_unlabelled_argument_is_corrected_before_dispatch_without_committing_a_failed_goal(engine, corpus, keyword, message):
    async def run():
        def correct(messages, definitions):
            feedback = json.loads(messages[-1].content)
            assert feedback["detail"]["dispatched"] is False
            assert feedback["detail"]["lookup_tools"] == [{"field": "cstr", "server": "piflow-corpus", "tool": "search_corpus_datasets"}]
            lookup_alias = next(item["function"]["name"] for item in definitions
                if item["function"]["name"].endswith("_search_corpus_datasets"))
            assert lookup_alias in feedback["available_actions"]
            assert corpus.calls == []
            return lookup(keyword)(messages, definitions)

        dialogue = BareDialogue(operate("get_corpus_dataset_directory", cstr=keyword), correct,
            operate("get_corpus_dataset_directory", **{OBJECT: "object:1"}), text("已取得目录。"))
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            events = await collect(service, sid, message.format(keyword=keyword))
            assert_completed(service, sid, events[-1])
            assert corpus.calls == [("search", keyword), ("directory", "real-001")]
            state = payload(service, sid, events)
            assert not state.get("error")
            assert all(op["state"] == "succeeded" for op in state["operations"])
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("supporting,complete", [("false", True), (" FALSE ", "true"), (False, "TRUE")])
def test_unambiguous_control_spelling_keeps_named_lookup_and_directory_on_the_normal_path(engine, corpus, supporting, complete):
    keyword = "Observatory/Instrument readings"
    corpus.items[0]["title"] = keyword

    async def run():
        dialogue = BareDialogue(lookup(keyword), remote("get_corpus_dataset_directory", **{
            OBJECT: "object:1", SUPPORTING: supporting, TASK: {"complete_request": complete}}), text())
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 " + keyword + " 的目录结构")
            assert_completed(service, sid, events[-1])
            assert corpus.calls == [("search", keyword), ("directory", "real-001")]
            assert len(dialogue.inputs) == 3
            assert not payload(service, sid, events).get("error")
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("field,value,actual_type", [
    (OBJECT, {"title": "Observatory/Instrument readings"}, "object"),
    (OBJECT, ["Observatory/Instrument readings"], "array"),
    (SUPPORTING, "maybe", "string"),
])
def test_invalid_controls_identify_the_field_and_recover_via_the_declared_lookup(engine, corpus, field, value, actual_type):
    keyword = "Observatory/Instrument readings"
    corpus.items[0]["title"] = keyword

    async def run():
        def correct(messages, definitions):
            feedback = json.loads(messages[-1].content)
            detail = feedback["detail"]
            assert detail["path"] == [field] and detail["actual_type"] == actual_type
            assert detail["dispatched"] is False and corpus.calls == []
            if field == OBJECT:
                assert detail["available_objects"] == []
                assert detail["lookup_tools"] == [{"field": "cstr", "server": "piflow-corpus", "tool": "search_corpus_datasets"}]
            return lookup(keyword)(messages, definitions)

        dialogue = BareDialogue(operate("get_corpus_dataset_detail", **{field: value}), correct,
            operate("get_corpus_dataset_directory", **{OBJECT: "object:1"}), text())
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 " + keyword + " 的目录结构")
            assert_completed(service, sid, events[-1])
            assert corpus.calls == [("search", keyword), ("directory", "real-001")]
            assert not payload(service, sid, events).get("error")
        finally:
            await service.close()
    asyncio.run(run())


def test_unrepaired_control_error_explains_no_dispatch_without_an_outage_claim(engine, corpus):
    async def run():
        wrong = operate("get_corpus_dataset_directory", **{OBJECT: {"title": "Observatory"}})
        service = qa(engine, BareDialogue(wrong, wrong))
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 Observatory 的目录结构")
            saved = payload(service, sid, events)
            assert saved["error"]["error_code"] == "invalid_parameters"
            assert saved["error"]["detail"]["dispatched"] is False
            assert corpus.calls == []
            answer = "".join(event.get("text", "") for event in events if event["type"] == "message")
            assert "未发出" in answer and "稍后" not in answer and "换" not in answer
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("declaration", ["CSTR 是 real-001", "cstr=real-001", "cstr:real-001", "按 CSTR 查询 real-001"])
def test_explicit_ids_and_followup_objects_need_no_search(engine, corpus, declaration):
    async def run():
        dialogue = BareDialogue(operate("get_corpus_dataset_detail", cstr="real-001"), text("已取得详情。"),
            operate("get_corpus_dataset_directory"), text("已取得目录。"))
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            first = await collect(service, sid, declaration + "，查看数据集详情", "detail")
            assert_completed(service, sid, first[-1])
            second = await collect(service, sid, "查看这个数据集的目录结构", "directory")
            assert_completed(service, sid, second[-1])
            assert corpus.calls == [("detail", "real-001"), ("directory", "real-001")]
        finally:
            await service.close()
    asyncio.run(run())


def test_no_match_cannot_turn_search_keywords_into_a_directory_identifier(engine, corpus):
    corpus.items = []
    keyword = "Archive/Unknown"

    async def run():
        wrong = operate("get_corpus_dataset_directory", cstr=keyword)
        dialogue = BareDialogue(lookup(keyword), wrong, wrong, text("当前检索未定位到该数据集。"))
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 " + keyword + " 的目录结构")
            assert corpus.calls == [("search", keyword)]
            state = payload(service, sid, events)
            assert all(op["capability"]["name"] == "search_corpus_datasets" for op in state["operations"])
        finally:
            await service.close()
    asyncio.run(run())


def test_ambiguous_lookup_can_request_a_choice_without_fetching_a_directory(engine, corpus):
    corpus.items.append({"cstr": "real-002", "title": "Dataset"})

    async def run():
        dialogue = BareDialogue(lookup("Dataset"),
            goals({"description": "查看选定数据集的目录", "tool": "get_corpus_dataset_directory"}),
            action("request_input", missing="存在多个匹配的数据集，需要选择目标", question="要查看哪个数据集？", options=["第一个", "第二个"]))
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 Dataset 的目录结构")
            assert events[-1]["status"] == "WAITING_INPUT"
            assert corpus.calls == [("search", "Dataset")]
        finally:
            await service.close()
    asyncio.run(run())
