"""BDBE registration and isolation through the shared runtime and real MCP."""
import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mcp_servers import bdbe_mcp
from mcp_servers.corpus_mcp import mcp
from ..bdbe.profile import PROFILE
from ..dataset_qa.capabilities import SUPPORTING, TASK
from ..dataset_qa.contracts import QAError, Server
from ..dataset_qa.mcp import MCPGateway
from ..dataset_qa.service import DatasetQA
from ..dataset_qa.tests.assertions import assert_completed
from ..dataset_qa.tests.test_bdbe_files import GBFF, upstream
from ..dataset_qa.tests.test_dataset_qa import action, collect, engine, remote, result_cards, session
from ..dataset_qa.tests.test_decisions import BareDialogue, text
from ..dataset_qa.tests.test_file_pipeline import files
from ..dataset_qa.tests.test_local_artifacts import download_client
from ..integration import install_scientific_agents
from ..unified.schemas import PREFIX
from .test_loading import identity, resources


def test_bdbe_tools_are_exclusive_to_specialist_in_discovery_and_dispatch(monkeypatch):
    parent = MCPGateway({"piflow-corpus": Server(mcp)})
    scoped = parent.for_profile(PROFILE)
    expected = {"search_bdbe_metadata", "get_bdbe_metadata_detail", "get_bdbe_db_indexes", "download_bdbe_genbank"}

    async def no_transport(*args, **kwargs):
        pytest.fail("An out-of-scope tool reached the MCP transport")

    async def run():
        async with parent.session() as tools:
            original = await tools.tools("piflow-corpus")
        assert {"search_corpus_datasets", "query_pubchem_compounds", "export_dataset"} <= {t.name for t in original}
        assert not expected.intersection(t.name for t in original)
        specialists = []
        for _ in range(2):  # Cold discovery and the populated profile cache.
            async with scoped.session() as tools:
                await tools.load("piflow-corpus", group="bdbe")
                assert {t.name for t in tools.loaded.values()} == expected
                specialists = list(tools.loaded.values())
                for group in ("corpus", "pubchem", "data_processing"):
                    assert (await tools.load("piflow-corpus", group=group))["items"] == []
                monkeypatch.setattr(tools, "client", no_transport)
                for tool in original:
                    if tool.name in expected:
                        continue
                    assert tools.include([tool])["items"] == []
                    tools.loaded[tool.alias] = tool
                    assert all(d["function"]["name"] != tool.alias for d in tools.definitions())
                    for call in (tools.call, tools.call_isolated):
                        with pytest.raises(QAError, match="未开放"):
                            await call(tool.alias, {})
                    tools.loaded.pop(tool.alias)
        for _ in range(2):
            async with parent.session() as tools:
                assert {t.name for t in await tools.tools("piflow-corpus")} == {t.name for t in original}
                assert (await tools.load("piflow-corpus", group="bdbe"))["items"] == []
                monkeypatch.setattr(tools, "client", no_transport)
                for tool in specialists:
                    assert tools.include([tool])["items"] == []
                    tools.loaded[tool.alias] = tool
                    assert all(d["function"]["name"] != tool.alias for d in tools.definitions())
                    for call in (tools.call, tools.call_isolated):
                        with pytest.raises(QAError, match="未开放"):
                            await call(tool.alias, {})
                    tools.loaded.pop(tool.alias)
    asyncio.run(run())


@pytest.mark.parametrize("result", [{"ACT": ["index-a"]}, [{"sdi": "ACT", "index": "index-a"}], [], {}])
@pytest.mark.parametrize("sdi", [None, "ACT"])
def test_new_index_tool_uses_existing_generic_execution_and_delivery(engine, monkeypatch, result, sdi):
    calls = []
    monkeypatch.setattr(bdbe_mcp, "get_db_indexes", lambda **kwargs: calls.append(kwargs) or result)

    async def run():
        dialogue = BareDialogue(remote("get_bdbe_db_indexes", **({"sdi": sdi} if sdi else {})), action("deliver_results"), text())
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(mcp)}), agent_profile=PROFILE)
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 BDBE 数据库索引" + ("，限定 ACT" if sdi else ""))
            assert_completed(service, sid, events[-1])
            card, = result_cards(events)
            assert card["data"]["items"] == (result if isinstance(result, list) else [result])
            assert card["view_type"] == "detail"
            assert calls == [{"sdi": sdi, "sessionid": None}]
            assert len(dialogue.inputs) == 3
        finally:
            await service.close()
    asyncio.run(run())


def test_index_lookup_can_support_a_search_without_new_execution_mode(engine, monkeypatch):
    calls = []
    monkeypatch.setattr(bdbe_mcp, "get_db_indexes", lambda **kw: calls.append(("indexes", kw)) or {"ACT": "index-a"})
    monkeypatch.setattr(bdbe_mcp, "query_metadata", lambda **kw: calls.append(("search", kw)) or {
        "results": [{"db": "index-a", "SDI": "record-a", "Title": "Gene annotation"}], "total": 1})

    async def run():
        def query(messages, definitions):
            evidence = json.loads(messages[-1].content)
            assert evidence["data"]["ACT"] == "index-a"
            return remote("search_bdbe_metadata", term="annotation", db=evidence["data"]["ACT"], **{
                TASK: {"complete_request": True, "keywords": None, "original_keywords": None}})(messages, definitions)

        dialogue = BareDialogue(remote("get_bdbe_db_indexes", sdi="ACT", **{SUPPORTING: True}), query, text())
        service = DatasetQA(engine, dialogue, MCPGateway({"piflow-corpus": Server(mcp)}), agent_profile=PROFILE)
        try:
            sid = session(service)
            events = await collect(service, sid, "先查询 ACT 对应的索引，再检索 annotation 元数据")
            assert_completed(service, sid, events[-1])
            assert [name for name, _ in calls] == ["indexes", "search"]
            assert calls[1][1]["db"] == "index-a"
            card, = result_cards(events)
            assert card["data"]["items"][0]["sdi"] == "record-a"
            assert len(dialogue.inputs) == 3
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("companions", [[], ["dataset_qa", "pubchem"]], ids=["standalone", "alongside_qa_pubchem"])
def test_unified_entry_download_history_and_agent_isolation(tmp_path, monkeypatch, identity, files, upstream, download_client, companions):
    config = tmp_path / "mcp.yaml"
    config.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("DATASET_QA_MCP_CONFIG", str(config))
    monkeypatch.delenv("DATASET_QA_MCP_URL", raising=False)
    host = resources(tmp_path)

    def app_for(names):
        app = FastAPI()
        install_scientific_agents(app, resources=host, enabled_agents=names)
        return app

    app = app_for(["bdbe", *companions])
    headers = {"Authorization": "Bearer alice"}
    with TestClient(app, headers=headers) as client:
        agents = client.get(PREFIX).json()["result"]["items"]
        assert {a["agent_id"] for a in agents} == {"bdbe", *companions}
        assert next(a["name"] for a in agents if a["agent_id"] == "bdbe") == "BDBE 数据助手"
        created = client.post(PREFIX + "/sessions", json={"agent_id": "bdbe", "request_id": "same"})
        assert created.status_code == 200
        row = created.json()["result"]
        sid = row["session_id"]
        assert row["agent_id"] == "bdbe" and sid.startswith("bdbe-")
        service = app.state.scientific_agents.agent_states["bdbe"]
        service.dialogue = BareDialogue(
            remote("download_bdbe_genbank", dataids=["NC_000001"],
                **{TASK: {"complete_request": True, "operation": "download", "output_format": "gbff"}}),
            text("文件已准备好。"))
        response = client.post(PREFIX + f"/sessions/{sid}/tasks/plan/pre-bind/stream",
            json={"user_request": "下载 NC_000001 的 GenBank 文件", "request_id": "first"})
        assert response.status_code == 200
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        assert events[-1]["type"] == "done" and events[-1]["status"] == "COMPLETED"
        history = client.get(PREFIX + f"/sessions/{sid}").json()["result"]
        cards = [item for item in history["items"] if item["item_type"] == "RESULT_CARD"]
        assert len(cards) == 1
        tid = cards[0]["task_id"]
        assert tid.startswith("bdbe-task-")
        result = client.get(PREFIX + f"/tasks/{tid}/results").json()["result"]
        assert result["items"][0] == cards[0]["payload"]
        artifact = service.artifacts.recent("alice")[0]
        manifest = service.artifacts.get("alice", artifact["handle"])
        assert download_client.get(manifest["resource"]["downloadUrl"]).content == GBFF
        assert len(upstream.calls) == 1 and len(service.dialogue.inputs) == 2
        assert service.resources.store is None and not service.resources.workers
        assert client.get(PREFIX + f"/sessions/{sid}", headers={"Authorization": "Bearer bob"}).status_code == 404
        for name in companions:
            other = client.post(PREFIX + "/sessions", json={"agent_id": name, "request_id": "same"}).json()["result"]
            assert other["session_id"] != sid and other["agent_id"] == name
            assert client.get(PREFIX + f"/sessions/{other['session_id']}").json()["result"]["items"] == []
            peer = app.state.scientific_agents.agent_states[name]
            assert not peer.artifacts.recent("alice")
            with pytest.raises(QAError):
                peer.artifacts.get("alice", artifact["handle"])

    with TestClient(app_for(companions), headers=headers) as client:
        assert "bdbe" not in client.app.state.scientific_agents.agent_states
        assert client.post(PREFIX + "/sessions", json={"agent_id": "bdbe"}).status_code == 409
        assert client.get(PREFIX + f"/sessions/{sid}").status_code == 409
        assert client.get(PREFIX + f"/sessions/{sid}/tasks/{tid}/results").status_code == 409
    with TestClient(app_for(["bdbe"]), headers=headers) as client:
        restored = client.get(PREFIX + f"/sessions/{sid}").json()["result"]
        assert restored["items"] == history["items"]
        restored_service = client.app.state.scientific_agents.agent_states["bdbe"]
        assert restored_service.artifacts.get("alice", artifact["handle"])["resource"] == manifest["resource"]
        assert client.delete(PREFIX + f"/sessions/{sid}").status_code == 200
        assert client.get(PREFIX + f"/sessions/{sid}").status_code == 404
