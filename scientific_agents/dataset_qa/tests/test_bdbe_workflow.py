"""Shared QA runtime integration: source-backed follow-ups, no custom planner."""
import asyncio
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from mcp_servers import bdbe_mcp
from mcp_servers.corpus_mcp import mcp
from services import bdbe_service as backend

from ...bdbe.profile import PROFILE as BDBE_PROFILE
from ..capabilities import TASK
from ..contracts import Server
from ..mcp import MCPGateway
from ..responses import delivery_links
from ..service import DatasetQA
from .assertions import assert_completed
from .test_artifact_download_origin import http_mcp
from .test_bdbe_contracts import row
from .test_bdbe_files import upstream
from .test_dataset_qa import action, collect, engine, remote, result_cards, session
from .test_decisions import BareDialogue, payload, text
from .test_file_pipeline import files
from .test_planning import approve


@pytest.mark.parametrize("accession", ["NC_000001.11", ["NC_000001.11", "AB123456.1"]])
def test_search_detail_download_followups_with_real_mcp(engine, files, upstream, monkeypatch, accession):
    calls = []
    expected = [accession] if isinstance(accession, str) else accession
    def search(**kw):
        calls.append(("search", kw))
        return {"results": [row(UID=44)], "total": 1}
    def detail(**kw):
        calls.append(("detail", kw))
        return row(UID=44, Accession=accession)
    monkeypatch.setattr(bdbe_mcp, "query_metadata", search)
    monkeypatch.setattr(bdbe_mcp, "get_metadata_detail", detail)
    async def run():
        dialogue = BareDialogue(
            remote("search_bdbe_metadata", db="BIE", term="ngs", **{TASK: {"complete_request": True,
                "keywords": ["ngs", "genome sequencing", "next generation sequencing", "sequencing metadata"],
                "original_keywords": ["ngs"]}}), text("找到一个候选。"),
            remote("get_bdbe_metadata_detail", **{TASK: {"complete_request": True}}), text("已取得详情。"),
            remote("download_bdbe_genbank", **{TASK: {"complete_request": True,
                "operation": "download", "output_format": "gbff"}}), text("已提供下载入口。"))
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
            link = result_cards(third)[0]["data"]["items"][0]
            assert link["downloadUrl"].startswith("https://testserver/api/piflow/v1/mcp/artifacts/")
            assert link["resource"]["kind"] == "file"
            assert len(service.artifacts.recent("alice")) == 1 and len(files.writes) == 2
            assert len(dialogue.inputs) == 6
            assert [kind for kind, _ in calls] == ["search"]*4+["detail"]
            assert calls[-1][1]["db"] == "BIE" and calls[-1][1]["sdi"] == "BIE-1"
            call, = upstream.calls
            assert parse_qs(urlsplit(call["url"]).query) == {"dataids": [",".join(expected)]}
            assert link["query"]["dataids"] == expected
            assert details[0]["data"]["items"][0]["item"]["id"] == "BIE-1"
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("include_detail", [False, True])
def test_plan_binds_download_from_search_or_detail_accessions(
        engine, files, upstream, monkeypatch, include_detail):
    calls = []
    accessions = ["NC_000001.11", "AB123456.1"]
    monkeypatch.setattr(bdbe_mcp, "query_metadata", lambda **kw:
        calls.append(("search", kw)) or {"results": [row(UID=44, **({} if include_detail else {"Accession": accessions}))], "total": 1})
    monkeypatch.setattr(bdbe_mcp, "get_metadata_detail", lambda **kw:
        calls.append(("detail", kw)) or row(UID=44, Accession=accessions))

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
            value = result_cards(events)[0]["data"]["items"][0]
            assert value["downloadUrl"].startswith("https://testserver/api/piflow/v1/mcp/artifacts/")
            call, = upstream.calls
            assert parse_qs(urlsplit(call["url"]).query) == {"dataids": [",".join(accessions)]}
            assert value["query"]["dataids"] == accessions
            assert len(service.artifacts.recent("alice")) == 1 and len(files.writes) == 2
            saved = payload(service, sid, events)
            assert saved["plan"]["acceptance"]["file"]["state"] == "accepted"
        finally:
            await service.close()
    asyncio.run(run())


def test_explicit_accession_batch_uses_one_download_call(engine, files, upstream):
    async def run():
        dialogue = BareDialogue(
            remote("download_bdbe_genbank", dataids=["NC_000001.11", "AB123456.1"],
                **{TASK: {"complete_request": True, "operation": "download", "output_format": "gbff"}}),
            text("已提供下载入口。"))
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(mcp)}), agent_profile=BDBE_PROFILE)
        try:
            values = await collect(service, session(service), "从 BDBE 下载 Accession 为 NC_000001.11、AB123456.1 的 GenBank 文件")
            cards = result_cards(values)
            assert len(cards) == 1
            call, = upstream.calls
            assert parse_qs(urlsplit(call["url"]).query) == {"dataids": ["NC_000001.11,AB123456.1"]}
            assert cards[0]["data"]["items"][0]["downloadUrl"].startswith("https://testserver/api/piflow/v1/mcp/artifacts/")
            assert_completed(service, None, values[-1])
            assert len(service.artifacts.recent("alice")) == 1 and len(files.writes) == 2
            assert len(dialogue.inputs) == 2
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("planned", [False, True])
@pytest.mark.parametrize("empty", [False, True])
def test_http_mcp_download_and_empty_result_use_shared_qa(engine, files, upstream, monkeypatch, planned, empty):
    monkeypatch.delenv("DATASET_QA_ARTIFACT_BASE_URL")
    monkeypatch.setattr(bdbe_mcp, "query_metadata", lambda **kw:
        {"results": [row(UID=44, Accession="AB123456.1")], "total": 1})
    if empty:
        upstream.body = b""
    async def run():
        async with http_mcp("/api/piflow/v1/mcp") as base:
            args = {"dataids": "AB123456.1"}
            if planned:
                spec = {"outcomes": [{"key": "file", "description": "GenBank file", "kind": "file_artifact"}],
                    "steps": [{"key": "find", "tool": "search_bdbe_metadata", "arguments": {"db": "BIE"}},
                        {"key": "download", "tool": "download_bdbe_genbank", "object": {"step": "find", "path": "/items/0"},
                        "operation": "download", "output_format": "gbff", "produces": ["file"]}]}
                dialogue = BareDialogue(action("remember", plan=spec), approve, text())
            else:
                dialogue = BareDialogue(remote("download_bdbe_genbank", **args,
                    **{TASK: {"complete_request": True, "operation": "download", "output_format": "gbff"}}), text())
            service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(base+"/")}), agent_profile=BDBE_PROFILE)
            try:
                sid = session(service)
                message = ("查询 BDBE 的 BIE 数据库，下载第一条记录的 GenBank 文件" if planned else
                    "从 BDBE 下载 Accession 为 AB123456.1 的 GenBank 文件")
                events = await collect(service, sid, message)
                saved = payload(service, sid, events)
                assert "error" not in saved
                receipt, = saved["operations"][-1]["attempts"]
                assert receipt["acceptance"] == ("unavailable" if empty else "accepted")
                if planned:
                    assert saved["plan"]["acceptance"]["file"]["state"] == receipt["acceptance"]
                links = delivery_links(result_cards(events))
                assert len(upstream.calls) == 1 and upstream.closed == 1
                assert parse_qs(urlsplit(upstream.calls[0]["url"]).query) == {"dataids": ["AB123456.1"]}
                if empty:
                    assert not links and not files.writes and not service.artifacts.recent("alice")
                else:
                    assert_completed(service, sid, events[-1])
                    link, = links
                    assert link["url"].startswith(base+"/artifacts/")
                    async with httpx.AsyncClient() as client:
                        response = await client.get(link["url"])
                    assert response.status_code == 200 and response.content == upstream.body
                    assert len(service.artifacts.recent("alice")) == 1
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
            assert card["view_type"] == "table" and card["data"]["items"][0]["sdi"] == "BIE-1"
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
