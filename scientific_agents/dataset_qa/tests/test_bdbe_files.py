"""BDBE download entries are generated locally without network or storage."""
import asyncio
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from fastmcp import Client
import pytest
import requests

from mcp_servers.corpus_mcp import mcp
from services import bdbe_service as backend
from ..capabilities import profile, validate_intent
from ..contracts import QAError, Server
from ..mcp import MCPGateway
from ..responses import delivery_links
from ...bdbe.profile import PROFILE


@pytest.fixture
def upstream(monkeypatch):
    state = SimpleNamespace(calls=[])

    def unexpected_request(*args, **kwargs):
        state.calls.append(True)
        pytest.fail("Download link generation must not contact the upstream")

    def unexpected_credentials(*args, **kwargs):
        pytest.fail("Download link generation must not require upstream credentials or timeouts")

    monkeypatch.setattr(requests.sessions.Session, "request", unexpected_request)
    for name in ("_headers", "_cookies", "_timeout"):
        monkeypatch.setattr(backend, name, unexpected_credentials)
    return state


@pytest.mark.parametrize("dataids,expected", [
    ("GEW92424", ["GEW92424"]),
    (" 00017 ", ["00017"]), (["data-A", "data-a", "data-A"], ["data-A", "data-a"]),
    (" data.2, data.3, data.2 ", ["data.2", "data.3"]),
    (["part/a?x=1&y=2#f"], ["part/a?x=1&y=2#f"]),
])
def test_success_returns_public_link_without_network_or_storage(upstream, dataids, expected):
    result = backend.get_genbank_download_link(dataids)
    assert result["download_url"] == result["downloadUrl"]
    target = urlsplit(result["download_url"])
    assert (target.scheme, target.netloc, target.path) == ("https", "bdbe.cn", "/bioservice/nuc/genbank")
    assert parse_qs(target.query) == {"dataids": [",".join(expected)]}
    assert not target.fragment and result["query"]["dataids"] == expected
    assert result["status"] == "ready" and result["format"] == "gbff" and not upstream.calls
    assert not {"resource", "coverage", "record_count", "size_bytes"} & result.keys()
    links = delivery_links([{"result_id": "entry", "view_type": "url", "data": result}])
    assert len(links) == 1 and links[0]["url"] == result["download_url"]


@pytest.mark.parametrize("dataids", ["", [], [" "], ["a,b"], [True], ["bad id"], "x"*501])
def test_invalid_ids_do_not_reach_http(upstream, dataids):
    with pytest.raises(ValueError):
        backend.get_genbank_download_link(dataids)
    assert not upstream.calls


@pytest.mark.parametrize("sessionid", [None, "private-test-session"])
def test_real_mcp_link_contract_needs_no_network_or_execution_credentials(upstream, sessionid):
    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool("download_bdbe_genbank", {
                "dataids": ["record-1", "record-2"], "sessionid": sessionid})
            assert not result.is_error
            assert result.data["download_url"] == "https://bdbe.cn/bioservice/nuc/genbank?dataids=record-1%2Crecord-2"
            if sessionid:
                assert sessionid not in str(result.data)
        async with MCPGateway({"piflow-corpus": Server(mcp)}, agent_profile=PROFILE).session() as tools:
            tool = next(t for t in await tools.tools("piflow-corpus") if t.name == "download_bdbe_genbank")
            contract = profile(tool)
            assert contract.artifact is None and contract.result.kind == "download_link"
            assert contract.result.assess(result.data) == "accepted"
            validate_intent(tool, {"operation": "download", "output_format": "gbff"})
            with pytest.raises(QAError):
                validate_intent(tool, {"operation": "download", "output_format": "csv"})
    asyncio.run(run())
    assert not upstream.calls
