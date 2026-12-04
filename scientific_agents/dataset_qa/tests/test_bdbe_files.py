"""BDBE download entries require HTTP success, never file bodies or storage."""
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
    state = SimpleNamespace(calls=[], closed=[], status=200, headers={}, error=None)

    class Response:
        @property
        def status_code(self):
            return state.status

        @property
        def headers(self):
            return state.headers

        @property
        def content(self):
            pytest.fail("Download checks must not read response bodies")

        @property
        def text(self):
            pytest.fail("Download checks must not read response bodies")

        def json(self):
            pytest.fail("Download checks must not parse response bodies")

        def iter_content(self, **kwargs):
            pytest.fail("Download checks must not consume the stream")

        def close(self):
            state.closed.append(True)

    def get(url, **kwargs):
        state.calls.append({"url": url, **kwargs})
        if state.error:
            raise state.error
        return Response()

    monkeypatch.setattr(backend.requests, "get", get)
    return state


@pytest.mark.parametrize("status", [200, 204, 206])
@pytest.mark.parametrize("dataids,expected", [
    (" 00017 ", ["00017"]), (["data-A", "data-a", "data-A"], ["data-A", "data-a"]),
    (" data.2, data.3, data.2 ", ["data.2", "data.3"]),
    (["part/a?x=1&y=2#f"], ["part/a?x=1&y=2#f"]),
])
def test_success_returns_public_link_without_reading_body_or_storage(upstream, monkeypatch, status, dataids, expected):
    upstream.status = status
    monkeypatch.setattr(backend, "_headers", lambda **kw: pytest.fail("Public link checks need no metadata API credentials"))
    result = backend.get_genbank_download_link(dataids)
    assert result["download_url"] == result["downloadUrl"] == upstream.calls[0]["url"]
    target = urlsplit(result["download_url"])
    assert (target.scheme, target.netloc, target.path) == ("https", "bdbe.cn", "/bioservice/nuc/genbank")
    assert parse_qs(target.query) == {"dataids": [",".join(expected)]}
    assert not target.fragment and result["query"]["dataids"] == expected
    assert upstream.calls[0]["stream"] is True and upstream.closed == [True]
    assert not {"resource", "coverage", "record_count", "size_bytes"} & result.keys()
    links = delivery_links([{"result_id": "entry", "view_type": "url", "data": result}])
    assert len(links) == 1 and links[0]["url"] == result["download_url"]


@pytest.mark.parametrize("status", [302, 400, 401, 403, 429, 500, 503])
def test_http_failure_closes_response_without_body_validation(upstream, status):
    upstream.status, upstream.headers = status, {"Retry-After": "6"}
    with pytest.raises(backend.BdbeUpstreamError) as caught:
        backend.get_genbank_download_link("record-1")
    assert caught.value.status_code == status and caught.value.retry_after == "6"
    assert upstream.closed == [True]


@pytest.mark.parametrize("dataids", ["", [], [" "], ["a,b"], [True], ["bad id"], "x"*501])
def test_invalid_ids_do_not_reach_http(upstream, dataids):
    with pytest.raises(ValueError):
        backend.get_genbank_download_link(dataids)
    assert not upstream.calls


def test_transport_error_preserves_typed_cause(upstream):
    upstream.error = requests.ConnectTimeout("controlled timeout")
    with pytest.raises(backend.BdbeUpstreamError) as caught:
        backend.get_genbank_download_link("record-1")
    assert caught.value.__cause__ is upstream.error and not upstream.closed


def test_real_mcp_link_contract_needs_no_execution_credentials(upstream):
    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool("download_bdbe_genbank", {"dataids": ["record-1", "record-2"]})
            assert not result.is_error
        async with MCPGateway({"piflow-corpus": Server(mcp)}, agent_profile=PROFILE).session() as tools:
            tool = next(t for t in await tools.tools("piflow-corpus") if t.name == "download_bdbe_genbank")
            contract = profile(tool)
            assert contract.artifact is None and contract.result.kind == "download_link"
            assert contract.result.assess(result.data) == "accepted"
            validate_intent(tool, {"operation": "download", "output_format": "gbff"})
            with pytest.raises(QAError):
                validate_intent(tool, {"operation": "download", "output_format": "csv"})
    asyncio.run(run())
    assert len(upstream.calls) == 1 and upstream.closed == [True]


def test_worker_thread_keeps_event_loop_responsive(upstream, monkeypatch):
    import threading
    from mcp_servers import bdbe_mcp
    entered, release = threading.Event(), threading.Event()
    original = bdbe_mcp.get_genbank_download_link

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original(*args, **kwargs)

    monkeypatch.setattr(bdbe_mcp, "get_genbank_download_link", delayed)

    async def run():
        async with Client(mcp) as client:
            task = asyncio.create_task(client.call_tool("download_bdbe_genbank", {"dataids": "record-1"}))
            try:
                for _ in range(100):
                    if entered.is_set():
                        break
                    await asyncio.sleep(0.01)
                assert entered.is_set()
                assert await client.list_tools()
            finally:
                release.set()
            result = await task
            assert result.data["download_url"]
    asyncio.run(run())
