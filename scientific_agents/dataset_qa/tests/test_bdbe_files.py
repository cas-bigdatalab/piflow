"""BDBE streaming, file publication and MCP contracts with controlled upstream."""
import asyncio
import hashlib
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from fastmcp import Client
import pytest
import requests

from mcp_servers.corpus_mcp import mcp
from services import bdbe_service as backend
from ..artifacts import execution_metadata
from ..capabilities import profile, validate_intent
from ..contracts import QAError, Server
from ..mcp import MCPGateway, tool_failure
from ..responses import delivery_links
from ...bdbe.profile import PROFILE
from .test_file_pipeline import SECRET, files
from .test_local_artifacts import download_client


GBFF = b"LOCUS       EXAMPLE                   4 bp    DNA\nACCESSION   record-1\nORIGIN\n        1 acgt\n//\n"


@pytest.fixture
def upstream(files, monkeypatch):
    config = SimpleNamespace(base_url="http://bdbe-proxy.invalid:8003", host_header="bdbe.cn",
        access_key="test-only-upstream-key", access_key_env="", timeout_seconds=7,
        download_timeout_seconds=19, max_download_ids=100)
    monkeypatch.setattr(backend, "get_settings", lambda: SimpleNamespace(bdbe=config))
    state = SimpleNamespace(calls=[], closed=0, status=200, body=GBFF, chunks=None,
        headers={"Content-Type": "application/octet-stream"}, failure=None, config=config)

    def request(session, method, url, **kwargs):
        state.calls.append({"url": url, **kwargs})
        assert method.lower() == "get"
        if state.failure:
            raise state.failure
        def chunks(chunk_size):
            values = state.chunks if state.chunks is not None else (
                state.body[i:i+chunk_size] for i in range(0, len(state.body), chunk_size))
            for chunk in values:
                if isinstance(chunk, Exception):
                    raise chunk
                yield chunk
        def close():
            state.closed += 1
        return SimpleNamespace(status_code=state.status, headers=state.headers,
            iter_content=chunks, close=close)

    monkeypatch.setattr(requests.sessions.Session, "request", request)
    return state


def run_download(dataids="record-1", *, sessionid=None, request="download-1"):
    arguments = {"dataids": dataids, "sessionid": sessionid}
    meta = execution_metadata("alice", request, arguments, 120, secret=SECRET)
    return backend.download_genbank_file(**arguments, execution=meta["piflow_execution"])


@pytest.mark.parametrize("dataids,expected", [
    ("record-1", ["record-1"]),
    (" 00017 ", ["00017"]), (["data-A", "data-a", "data-A"], ["data-A", "data-a"]),
    (" data.2, data.3, data.2 ", ["data.2", "data.3"]),
    (["part/a?x=1&y=2#f"], ["part/a?x=1&y=2#f"]),
])
def test_streamed_file_has_requested_ids_and_downloadable_bytes(files, upstream, download_client, dataids, expected):
    result = run_download(dataids)
    call, = upstream.calls
    target = urlsplit(call["url"])
    assert (target.scheme, target.netloc, target.path) == ("http", "bdbe-proxy.invalid:8003", "/bioservice/nuc/genbank")
    assert parse_qs(target.query) == {"dataids": [",".join(expected)]}
    assert not target.fragment and result["query"]["dataids"] == expected
    assert call["timeout"] == (7, 19) and call["stream"] is True
    assert backend._timeout() == 7 and upstream.closed == 1
    assert result["status"] == "ready" and result["resource"]["format"] == "gbff"
    assert result["resource"]["sha256"] == hashlib.sha256(GBFF).hexdigest()
    assert result["resource"]["size_bytes"] == len(GBFF)
    assert "coverage" not in result and "record_count" not in result["resource"]
    response = download_client.get(result["downloadUrl"])
    assert response.status_code == 200 and response.content == GBFF
    assert result["downloadUrl"] == result["resource"]["downloadUrl"]
    links = delivery_links([{"result_id": "entry", "view_type": "url", "data": result}])
    assert len(links) == 1 and links[0]["url"] == result["downloadUrl"]
    assert run_download(dataids)["resource"]["source_ref"] == result["resource"]["source_ref"]
    assert len(upstream.calls) == 1 and len(files.writes) == 2


@pytest.mark.parametrize("dataids", ["", [], [" "], ["a,b"], [True], ["bad id"], "x"*501])
def test_invalid_ids_do_not_reach_http(upstream, dataids):
    with pytest.raises(ValueError):
        run_download(dataids)
    assert not upstream.calls


@pytest.mark.parametrize("sessionid", [None, "private-test-session"])
def test_real_mcp_file_contract_and_signed_execution(upstream, sessionid):
    async def run():
        async with Client(mcp) as client:
            definition = next(t for t in await client.list_tools() if t.name == "download_bdbe_genbank")
            assert set(definition.inputSchema["properties"]) == {"dataids", "sessionid"}
            assert definition.meta["piflow"]["view_type"] == "url"
            args = {"dataids": ["record-1", "record-2"], "sessionid": sessionid}
            result = await client.call_tool("download_bdbe_genbank", args,
                meta=execution_metadata("alice", "mcp-download", args, 120, secret=SECRET))
            assert not result.is_error
            assert result.data["downloadUrl"].startswith("https://testserver/api/piflow/v1/mcp/artifacts/")
            if sessionid:
                assert sessionid not in str(result.data)
        async with MCPGateway({"piflow-corpus": Server(mcp)}, agent_profile=PROFILE).session() as tools:
            tool = next(t for t in await tools.tools("piflow-corpus") if t.name == "download_bdbe_genbank")
            contract = profile(tool)
            assert contract.artifact.kind == "file" and contract.result.kind == "file_artifact"
            assert contract.result.assess(result.data) == "accepted"
            validate_intent(tool, {"operation": "download", "output_format": "gbff"})
            with pytest.raises(QAError):
                validate_intent(tool, {"operation": "download", "output_format": "csv"})
    asyncio.run(run())
    call, = upstream.calls
    assert call["cookies"] == ({"sessionid": sessionid} if sessionid else None)
    assert call["headers"]["X-AK"] == upstream.config.access_key
    assert call["headers"]["Host"] == upstream.config.host_header and upstream.closed == 1


@pytest.mark.parametrize("body", [b'{"code":401,"message":"not logged in"}', b'[{"error":"unavailable"}]',
    b'\xef\xbb\xbf \r\n<html><body>Sign in</body></html>', b'<!DOCTYPE HTML><html>Error</html>'])
def test_error_documents_are_not_published_even_with_file_mime(files, upstream, body):
    upstream.chunks = [body[i:i+2] for i in range(0, len(body), 2)]
    with pytest.raises(backend.BdbeUpstreamError, match="JSON or HTML"):
        run_download()
    assert upstream.closed == 1 and not files.writes
    assert not list(files.root.glob(".pending-file-*"))
    assert not list(files.root.glob("*/*/data.gbff"))


@pytest.mark.parametrize("mime", ["application/json", "text/html"])
def test_file_bytes_are_accepted_despite_inaccurate_mime(upstream, mime):
    upstream.headers["Content-Type"] = mime
    assert run_download()["status"] == "ready"


@pytest.mark.parametrize("status,code,header", [
    (401, "authentication_required", None), (403, "permission_denied", None),
    (429, "upstream_unavailable", "6"), (503, "upstream_unavailable", None),
])
def test_download_http_failures_preserve_category_without_publishing(files, upstream, status, code, header):
    upstream.status = status
    if header:
        upstream.headers["Retry-After"] = header
    async def run():
        args = {"dataids": "record-1", "sessionid": None}
        async with Client(mcp) as client:
            result = await client.call_tool("download_bdbe_genbank", args, raise_on_error=False,
                meta=execution_metadata("alice", "failure", args, 120, secret=SECRET))
        error = tool_failure(result)
        assert result.is_error and error.code == code and error.status == status
        assert error.detail.get("retry_after") == header
    asyncio.run(run())
    assert upstream.closed == 1 and not files.writes


@pytest.mark.parametrize("phase", ["connect", "stream"])
def test_transport_failure_leaves_no_published_or_partial_file(files, upstream, phase):
    if phase == "connect":
        upstream.failure = requests.ConnectTimeout("controlled timeout")
    else:
        upstream.chunks = [GBFF[:12], requests.exceptions.ChunkedEncodingError("interrupted")]
    with pytest.raises(backend.BdbeUpstreamError) as failure:
        run_download()
    assert isinstance(failure.value.__cause__, requests.RequestException)
    assert not files.writes and not list(files.root.glob(".pending-file-*"))
    assert upstream.closed == int(phase == "stream")


@pytest.mark.parametrize("field", ["timeout_seconds", "download_timeout_seconds"])
def test_invalid_timeout_configuration_fails_before_network(files, upstream, field):
    setattr(upstream.config, field, 0)
    with pytest.raises(ValueError, match="timeout"):
        run_download()
    assert not upstream.calls and not files.writes
