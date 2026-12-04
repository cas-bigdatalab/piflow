"""Shared QA runtime integration: source-backed follow-ups, no custom planner."""
import asyncio
from types import SimpleNamespace

import pytest

from mcp_servers import bdbe_mcp
from mcp_servers.corpus_mcp import mcp
from services import bdbe_service as backend

from ...bdbe.profile import PROFILE as BDBE_PROFILE
from ..capabilities import TASK
from ..contracts import Server
from ..mcp import MCPGateway
from ..service import DatasetQA
from .assertions import assert_completed
from .test_bdbe_contracts import row
from .test_bdbe_files import upstream, GBFF
from .test_dataset_qa import action, collect, engine, remote, result_cards, session
from .test_decisions import BareDialogue, payload, text
from .test_file_pipeline import files
from .test_local_artifacts import download_client
from .test_planning import approve


@pytest.mark.parametrize("extra", [{"UID": 44}, {"UID": 44, "Accession": "NC_000001"}])
def test_search_detail_download_followups_with_real_mcp(engine, files, upstream, download_client, monkeypatch, extra):
    calls = []
    def search(**kw):
        calls.append(("search", kw))
        return {"results": [row(**extra)], "total": 1}
    def detail(**kw):
        calls.append(("detail", kw))
        return row(**extra)
    monkeypatch.setattr(bdbe_mcp, "query_metadata", search)
    monkeypatch.setattr(bdbe_mcp, "get_metadata_detail", detail)
    async def run():
        dialogue = BareDialogue(
            remote("search_bdbe_metadata", db="BIE", term="ngs", **{TASK: {"complete_request": True,
                "keywords": ["ngs", "genome sequencing", "next generation sequencing", "sequencing metadata"],
                "original_keywords": ["ngs"]}}), text("找到一个候选。"),
            remote("get_bdbe_metadata_detail", **{TASK: {"complete_request": True}}), text("已取得详情。"),
            remote("download_bdbe_genbank", **{TASK: {"complete_request": True,
                "operation": "download", "output_format": "gbff"}}), text("文件已准备好。"))
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(mcp)}), agent_profile=BDBE_PROFILE)
        try:
            sid = session(service)
            first = await collect(service, sid, "在 BDBE 的 BIE 数据库找 ngs 相关的数据", "search")
            cards = result_cards(first)
            assert len(cards) == 1
            assert cards[0]["data"]["items"][0]["source"] == "BDBE"
            second = await collect(service, sid, "查看这个记录的详情", "detail", result_id=cards[0]["result_id"])
            details = result_cards(second)
            assert details
            third = await collect(service, sid, "下载这个记录的 GenBank 文件", "download", result_id=details[0]["result_id"])
            assert_completed(service, sid, third[-1])
            assert result_cards(third)
            stored = service.artifacts.recent("alice")
            assert len(stored) == 1 and stored[0]["kind"] == "file"
            manifest = service.artifacts.get("alice", stored[0]["handle"])
            assert download_client.get(manifest["resource"]["downloadUrl"]).content == GBFF
            assert len(dialogue.inputs) == 6
            assert [kind for kind, _ in calls] == ["search"]*4+["detail"]
            assert calls[-1][1]["db"] == "BIE" and calls[-1][1]["sdi"] == "BIE-1"
            assert len(upstream.calls) == 1
            assert upstream.calls[0]["dataids"] == details[0]["data"]["items"][0]["item"]["id"] == "BIE-1"
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("include_detail", [False, True])
def test_plan_binds_download_from_record_id_without_accession(
        engine, files, upstream, download_client, monkeypatch, include_detail):
    calls = []
    monkeypatch.setattr(bdbe_mcp, "query_metadata", lambda **kw:
        calls.append(("search", kw)) or {"results": [row(UID=44)], "total": 1})
    monkeypatch.setattr(bdbe_mcp, "get_metadata_detail", lambda **kw:
        calls.append(("detail", kw)) or row(UID=44))

    async def run():
        steps = [{"key": "find", "tool": "search_bdbe_metadata", "arguments": {"db": "BIE"}}]
        source = {"step": "find", "path": "/items/0"}
        if include_detail:
            steps.append({"key": "detail", "tool": "get_bdbe_metadata_detail", "object": source})
            source = {"step": "detail", "path": "/item"}
        steps.append({"key": "download", "tool": "download_bdbe_genbank", "object": source,
            "operation": "download", "output_format": "gbff", "produces": ["file"]})
        plan = {"outcomes": [{"key": "file", "description": "First record's GenBank file", "kind": "file_artifact"}],
            "steps": steps}
        dialogue = BareDialogue(action("remember", plan=plan), approve, text())
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(mcp)}), agent_profile=BDBE_PROFILE)
        try:
            sid = session(service)
            events = await collect(service, sid, "查询 BDBE 的 BIE 数据库，下载第一条记录的 GenBank 文件")
            assert_completed(service, sid, events[-1])
            assert [name for name, _ in calls] == (["search", "detail"] if include_detail else ["search"])
            if include_detail:
                assert calls[-1][1]["db"] == "BIE" and calls[-1][1]["sdi"] == "BIE-1"
            assert len(upstream.calls) == 1 and upstream.calls[0]["dataids"] == "BIE-1"
            artifact, = service.artifacts.recent("alice")
            manifest = service.artifacts.get("alice", artifact["handle"])
            assert download_client.get(manifest["resource"]["downloadUrl"]).content == GBFF
            saved = payload(service, sid, events)
            assert saved["plan"]["acceptance"]["file"]["state"] == "accepted"
        finally:
            await service.close()
    asyncio.run(run())


def test_explicit_data_id_batch_uses_one_download_call(engine, files, upstream, download_client):
    upstream.body = GBFF + GBFF.replace(b"NC_000001", b"NC_000002")
    async def run():
        dialogue = BareDialogue(
            remote("download_bdbe_genbank", dataids=["BIE-1", "BIE-2"],
                **{TASK: {"complete_request": True, "operation": "download", "output_format": "gbff"}}))
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(mcp)}), agent_profile=BDBE_PROFILE)
        try:
            values = await collect(service, session(service), "从 BDBE 下载数据 ID BIE-1、BIE-2 的 GenBank 文件")
            cards = result_cards(values)
            assert len(cards) == 1
            assert len(upstream.calls) == 1
            assert upstream.calls[0]["dataids"] == "BIE-1,BIE-2"
            assert values[-1]["outcome"] == "partial"
            saved = service.artifacts.recent("alice")
            assert len(saved) == 1
            result = service.artifacts.get("alice", saved[0]["handle"])
            assert download_client.get(result["resource"]["downloadUrl"]).content == upstream.body
            assert len(dialogue.inputs) == 1
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("planned", [False, True])
def test_database_browse_uses_existing_direct_and_planned_execution(engine, monkeypatch, planned):
    calls = []
    response = SimpleNamespace(ok=True, json=lambda: {"results": [row()], "total": 100}, close=lambda: None)
    monkeypatch.setattr(backend, "_headers", lambda **kwargs: {})
    monkeypatch.setattr(backend.requests, "get", lambda url, **kwargs: calls.append(kwargs["params"]) or response)

    async def run():
        arguments = {"db": "BIE", TASK: {"complete_request": not planned,
            "keywords": None, "original_keywords": None}}
        if planned:
            spec = {"outcomes": [{"key": "records", "description": "数据库当前页记录", "kind": "metadata_candidates"}],
                "steps": [{"key": "browse", "tool": "search_bdbe_metadata", "arguments": arguments, "produces": ["records"]}]}
            dialogue = BareDialogue(action("remember", plan=spec), approve, text())
        else:
            dialogue = BareDialogue(remote("search_bdbe_metadata", **arguments), text())
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(mcp)}), agent_profile=BDBE_PROFILE)
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 BDBE 的 BIE 数据库当前页有哪些数据，不限定关键词")
            assert_completed(service, sid, events[-1])
            card, = result_cards(events)
            assert card["view_type"] == "detail" and card["data"]["items"][0]["sdi"] == "BIE-1"
            assert calls == [{"db": "BIE", "page": 1, "pagesize": 5, "language": "ch", "userid": "1"}]
            saved = payload(service, sid, events)
            assert all(not item.get("search") for item in saved["operations"])
            assert len(dialogue.inputs) == (3 if planned else 2)
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("status,expected,word,count", [
    (401, "authentication_required", "认证", 1), (403, "permission_denied", "权限", 1),
    (500, "upstream_unavailable", "暂时不可用", 2),
])
def test_classified_failure_has_actionable_feedback_without_model_retry(engine, monkeypatch, status, expected, word, count):
    from services.bdbe_service import BdbeUpstreamError

    calls = []
    def fail(**arguments):
        calls.append(arguments)
        raise BdbeUpstreamError("private test diagnostic", status_code=status)
    monkeypatch.setattr(bdbe_mcp, "query_metadata", fail)

    async def run():
        dialogue = BareDialogue(remote("search_bdbe_metadata", db="BIE", term="化工", **{TASK: {
            "complete_request": True, "keywords": ["化工"], "original_keywords": ["化工"]}}))
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(mcp)}), agent_profile=BDBE_PROFILE)
        try:
            sid = session(service)
            events = await collect(service, sid, "在 BDBE 的 BIE 数据库找化工数据")
            assert len(calls) == count and len(dialogue.inputs) == 1
            assert payload(service, sid, events)["error"]["error_code"] == expected
            answer = "".join(event.get("text", "") for event in events if event["type"] == "message")
            assert word in answer and "private test diagnostic" not in answer
            assert "选择其他数据集" not in answer and not result_cards(events)
        finally:
            await service.close()
    asyncio.run(run())
