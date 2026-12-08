"""BDBE adapter contracts, without assuming a live upstream or model."""
import asyncio
import hashlib
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
import requests
from fastmcp import Client

from mcp_servers import bdbe_mcp
from mcp_servers.corpus_mcp import mcp
from services import bdbe_service as backend
from ...agent_profiles import AgentProfile
from ...bdbe.profile import PROFILE as BDBE_PROFILE
from ...pubchem.profile import PROFILE as PUBCHEM
from ..artifacts import execution_metadata
from ..capabilities import inputs, profile, request_identifiers, same_object_identity
from ..contracts import Limits, QAError, Server
from ..mcp import MCPGateway, tool_failure
from ..routing import select_tools
from ..search import SearchRun
from .test_file_pipeline import files, SECRET


BDBE_HTTP_CALLS = [
    ("search_bdbe_metadata", {"db": "BIE", "term": "ngs"}),
    ("get_bdbe_metadata_detail", {"db": "BIE", "sdi": "BIE-1"}),
    ("get_bdbe_db_indexes", {}),
]


def row(db="BIE", sdi="BIE-1", **values):
    return {"db": db, "SDI": sdi, "Title": "Genome <high-light>study</high-light>",
        "Description": "Sequencing metadata", **values}


@pytest.mark.parametrize("envelope", [lambda rows: {"results": rows}, lambda rows: {"data": {"results": rows}}, lambda rows: rows])
def test_page_preserves_names_namespaces_and_raw_evidence(envelope):
    rows = [row(), row("OtherDB", "BIE-1", UID=44, Accession="NC_000001.11")]
    result = backend.metadata_page(envelope(deepcopy(rows)), pagesize=5)
    assert result["pagination"] == {"page": 1, "page_size": 5, "total": None}
    assert result["items"][0]["title"] == "Genome study"
    assert result["items"][0]["raw"] == rows[0]
    assert "accessions" not in result["items"][0]
    assert result["items"][1]["accessions"] == ["NC_000001.11"]


def test_aggregate_search_retains_each_records_real_database():
    result = backend.metadata_page({"results": [row(), row("OtherDB")]}, db="Aggregate")
    assert [item["db"] for item in result["items"]] == ["BIE", "OtherDB"]
    detail = backend.metadata_detail({"Title": "Metadata only", "UID": 44}, db="BIE", sdi="BIE-1")
    assert detail["item"]["db"] == "BIE" and detail["item"]["sdi"] == "BIE-1"
    assert detail["item"]["raw"] == {"Title": "Metadata only", "UID": 44}


def test_optional_display_fields_and_unknown_totals_keep_usable_records():
    rows = [{"SDI": "record-1", "extension": {"value": [1, 2]}}, {"Title": "Metadata without an identifier"}]
    result = backend.metadata_page({"data": {"results": rows, "total": "unknown", "extension": True}})
    assert [item["raw"] for item in result["items"]] == rows
    assert result["items"][0]["title"] is None and result["items"][1]["sdi"] is None
    assert result["pagination"]["total"] is None and result["metadata"]["extension"] is True


@pytest.mark.parametrize("payload", [{"message": "try later"}, {"results": {}}, {"results": [None]},
    {"results": [{"message": "try later"}]}, {"results": [{"error": "denied"}]},
    {"code": 500, "results": []}, {"success": False, "results": []}, {"error": "denied", "results": []}])
def test_malformed_or_business_error_is_not_an_empty_success(payload):
    with pytest.raises(backend.BdbeUpstreamError):
        backend.metadata_page(payload)


def test_empty_results_unknown_totals_and_detail_binding():
    assert backend.metadata_page({"results": []})["items"] == []
    assert backend.metadata_page({"results": [], "count": 0})["pagination"]["total"] is None
    assert backend.metadata_page({"results": [], "total": "0"})["pagination"]["total"] == 0
    result = backend.metadata_detail({"data": row()}, db="BIE", sdi="BIE-1")
    assert result["item"]["sdi"] == "BIE-1"
    assert backend.metadata_detail([], db="BIE", sdi="BIE-1")["item"] is None
    for payload in [row("OtherDB"), row(sdi="other"), {"message": "unavailable"}, [row(), row()],
            {"data": {"message": "try later"}}, {"data": {"error": "denied"}}]:
        with pytest.raises(backend.BdbeUpstreamError):
            backend.metadata_detail(payload, db="BIE", sdi="BIE-1")


def test_upstream_transport_closes_responses_and_never_places_key_in_query(monkeypatch):
    response = SimpleNamespace(ok=True, headers={}, json=lambda: {"results": []}, text="Not authenticated", close=lambda: calls.append("closed"))
    calls = []
    def get(url, **kwargs):
        calls.append((url, kwargs))
        return response
    monkeypatch.setattr(backend.requests, "get", get)
    monkeypatch.setattr(backend, "_headers", lambda **kwargs: {"X-AK": "private-test-key"})
    backend.query_metadata(term="ngs", db="BIE", page=2, pagesize=3, genome_next="opaque", sessionid="upstream")
    assert calls[-1] == "closed"
    assert calls[0][1]["params"] == {"term": "ngs", "db": "BIE", "page": 2, "pagesize": 3,
        "genomeNext": "opaque", "language": "ch", "userid": "1"}
    assert "private-test-key" not in str(calls[0][1]["params"])
    response.ok, response.status_code = False, 401
    with pytest.raises(backend.BdbeUpstreamError) as caught:
        backend.query_metadata(db="BIE", term="ngs")
    assert caught.value.status_code == 401 and calls[-1] == "closed"


@pytest.mark.parametrize("db", ["BIE", "AnotherDatabase"])
def test_request_contract_keeps_host_auth_defaults_and_explicit_database(monkeypatch, db):
    calls = []
    config = SimpleNamespace(base_url="http://upstream.example:8003", host_header="bdbe.cn",
        access_key="private-test-key", timeout_seconds=30)
    monkeypatch.setattr(backend, "get_settings", lambda: SimpleNamespace(bdbe=config))
    response = SimpleNamespace(ok=True, json=lambda: {"results": []}, close=lambda: None)
    monkeypatch.setattr(backend.requests, "get", lambda url, **kwargs: calls.append((url, kwargs)) or response)
    backend.query_metadata(term="ngs", db=db)
    url, request = calls[0]
    assert url == "http://upstream.example:8003/bioservice/meta/query"
    assert request["headers"] == {"Accept": "application/json", "Host": "bdbe.cn", "X-AK": "private-test-key"}
    expected = {"term": "ngs", "page": 1, "pagesize": 5, "language": "ch", "userid": "1"}
    assert request["params"] == {**expected, "db": db}
    assert request["cookies"] is None and request["timeout"] == 30


def test_upstream_http_failure_keeps_status_and_logs_safe_request_context(monkeypatch, caplog):
    closed = []
    response = SimpleNamespace(ok=False, status_code=500, headers={}, text="Internal Server Error",
        json=lambda: json.loads("Internal Server Error"), close=lambda: closed.append(True))
    monkeypatch.setattr(backend.requests, "get", lambda *args, **kwargs: response)
    monkeypatch.setattr(backend, "_headers", lambda **kwargs: {"X-AK": "private-test-key"})
    with pytest.raises(backend.BdbeUpstreamError, match="status 500: Internal Server Error") as caught:
        backend.query_metadata(term="private-query", db="BIE", page=2, pagesize=3,
            userid="private-user", genome_next="private-cursor", sessionid="private-session")
    assert caught.value.status_code == 500 and closed == [True]
    assert "status=500" in caplog.text and "'db': 'BIE'" in caplog.text and "'pagesize': '3'" in caplog.text
    assert "session_present=True" in caplog.text
    assert not any(value in caplog.text for value in ("private-query", "private-test-key", "private-user",
        "private-cursor", "private-session"))


def test_real_mcp_schema_alias_and_normalized_result(monkeypatch):
    calls = []
    monkeypatch.setattr(bdbe_mcp, "query_metadata", lambda **kw: calls.append(kw) or {"results": [row()], "total": 1})
    async def run():
        async with Client(mcp) as client:
            value = await client.call_tool("search_bdbe_metadata", {"db": "BIE", "term": "ngs", "genomeNext": "token"})
            assert value.data["items"][0]["sdi"] == "BIE-1"
    asyncio.run(run())
    assert calls[0]["genome_next"] == "token" and calls[0]["pagesize"] == 5
    assert calls[0]["language"] == "ch" and calls[0]["userid"] == "1"


@pytest.mark.parametrize("arguments,filters", [
    ({"db": "BIE"}, {"db": "BIE"}),
    ({"db": "BIE", "term": None}, {"db": "BIE"}),
    ({"db": "BIE", "term": ""}, {"db": "BIE"}),
    ({"db": " BIE ", "term": " \t "}, {"db": "BIE"}),
    ({"db": "BIE", "term": " ngs "}, {"db": "BIE", "term": "ngs"}),
])
def test_database_search_optional_keywords_reach_http_without_invented_filters(monkeypatch, arguments, filters):
    calls, closed = [], []
    response = SimpleNamespace(ok=True, json=lambda: {"results": [{"SDI": "record-1", "Title": "Example"}], "total": 1},
        close=lambda: closed.append(True))
    monkeypatch.setattr(backend, "_headers", lambda **kwargs: {})
    monkeypatch.setattr(backend.requests, "get", lambda url, **kwargs: calls.append(kwargs) or response)

    async def run():
        async with Client(mcp) as client:
            tool = next(tool for tool in await client.list_tools() if tool.name == "search_bdbe_metadata")
            assert tool.inputSchema["required"] == ["db"]
            assert "default" not in tool.inputSchema["properties"]["db"]
            assert tool.meta["piflow"]["view_type"] == "table"
            result = await client.call_tool(tool.name, {**arguments, "page": 2, "pagesize": 3})
            assert result.data["items"][0]["db"] == filters["db"]
            assert result.data["pagination"] == {"page": 2, "page_size": 3, "total": 1}
    asyncio.run(run())
    assert len(calls) == 1 and closed == [True]
    assert calls[0]["params"] == {**filters, "page": 2, "pagesize": 3, "language": "ch", "userid": "1"}


@pytest.mark.parametrize("arguments", [{}, {"term": "ngs"}, {"db": None}, {"db": ""}, {"db": " \t "}])
def test_search_requires_a_database_before_http_dispatch(monkeypatch, arguments):
    calls = []
    monkeypatch.setattr(backend.requests, "get", lambda *args, **kwargs: calls.append(kwargs))

    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool("search_bdbe_metadata", arguments, raise_on_error=False)
            assert result.is_error
    asyncio.run(run())
    with pytest.raises((ValueError, TypeError)):
        backend.query_metadata(**arguments)
    assert calls == []


@pytest.mark.parametrize("sdi,expected", [(None, {}), ("", {}), (" ACT ", {"sdi": "ACT"})])
def test_database_index_transport_preserves_filters_cookies_and_raw_shape(monkeypatch, sdi, expected):
    calls, closed = [], []
    body = [{"sdi": "ACT", "index": "example-index"}]
    response = SimpleNamespace(ok=True, json=lambda: body, close=lambda: closed.append(True))
    monkeypatch.setattr(backend, "_base_url", lambda: "http://upstream.example")
    monkeypatch.setattr(backend, "_headers", lambda: {"Host": "bdbe.cn", "X-AK": "private-test-key"})
    monkeypatch.setattr(backend.requests, "get", lambda url, **kwargs: calls.append((url, kwargs)) or response)

    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool("get_bdbe_db_indexes", {"sdi": sdi, "sessionid": "private-test-session"})
            assert not result.is_error
    asyncio.run(run())
    assert len(calls) == 1 and closed == [True]
    url, arguments = calls[0]
    assert url == "http://upstream.example/bioservice/meta/db_indexes"
    assert arguments["params"] == expected
    assert arguments["cookies"] == {"sessionid": "private-test-session"}
    assert "private-test-session" not in str(arguments["params"])


@pytest.mark.parametrize("tool_name,arguments", BDBE_HTTP_CALLS)
@pytest.mark.parametrize("status,code,header", [
    (400, "invalid_parameters", None), (401, "authentication_required", None),
    (403, "permission_denied", None), (429, "upstream_unavailable", "6"),
    (500, "upstream_unavailable", None),
    (503, "upstream_unavailable", "Wed, 21 Oct 2037 07:28:00 GMT"),
])
def test_mcp_http_errors_preserve_status_and_retry_header(files, monkeypatch, tool_name, arguments, status, code, header):
    closed = []
    response = requests.Response()
    response.status_code, response._content = status, b'{"message":"controlled upstream failure"}'
    if header is not None:
        response.headers["Retry-After"] = header
    monkeypatch.setattr(response, "close", lambda: closed.append(True))
    monkeypatch.setattr(backend, "_headers", lambda **kwargs: {})
    monkeypatch.setattr(backend.requests, "get", lambda *args, **kwargs: response)

    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool(tool_name, arguments, raise_on_error=False,
                meta=execution_metadata("alice", "http-failure", arguments, 120, secret=SECRET))
            assert result.is_error
            expected = {"error_code": code, "http_status": status}
            if header is not None:
                expected["retry_after"] = header
            assert result.meta["piflow"] == expected
            error = tool_failure(result)
            assert error.code == code and error.status == status
            assert error.detail.get("retry_after") == header
    asyncio.run(run())
    assert closed == [True] and not files.writes


@pytest.mark.parametrize("tool_name,arguments", BDBE_HTTP_CALLS)
@pytest.mark.parametrize("failure,code", [
    (requests.ConnectTimeout, "upstream_unavailable"), (requests.ReadTimeout, "upstream_unavailable"),
    (requests.ConnectionError, "upstream_unavailable"), (requests.exceptions.InvalidURL, "tool_failed"),
])
def test_mcp_transport_errors_use_the_typed_cause(files, monkeypatch, tool_name, arguments, failure, code):
    def fail(*args, **kwargs):
        raise failure("private diagnostic: HTTP 403 Retry-After: 60")
    monkeypatch.setattr(backend, "_headers", lambda **kwargs: {})
    monkeypatch.setattr(backend.requests, "get", fail)

    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool(tool_name, arguments, raise_on_error=False,
                meta=execution_metadata("alice", "transport-failure", arguments, 120, secret=SECRET))
            assert result.is_error
            assert result.meta["piflow"] == {"error_code": code}
            error = tool_failure(result)
            assert error.code == code and error.detail == {"dispatched": True}
            assert "private diagnostic" not in str(error)
    asyncio.run(run())
    assert not files.writes


@pytest.mark.parametrize("failure,header,budget,recover,count,expected_wait", [
    (401, None, 120, False, 1, []), (403, None, 120, False, 1, []),
    (429, "6", 120, True, 2, [6]), (429, "60", 2, False, 1, []),
    (503, None, 120, True, 2, []), (requests.ReadTimeout, None, 120, True, 2, []),
    (requests.ReadTimeout, None, 120, False, 2, []),
    (requests.exceptions.InvalidURL, None, 120, False, 1, []),
])
def test_index_http_to_runtime_retry_is_bounded_and_respects_wait(
        monkeypatch, failure, header, budget, recover, count, expected_wait):
    arguments = {"sdi": "ACT"}
    calls, waits, closed = [], [], []
    def request(*args, **kwargs):
        calls.append(kwargs)
        success = recover and len(calls) > 1
        if success:
            assert [delay for delay in waits if delay] == expected_wait
        elif not isinstance(failure, int):
            raise failure("controlled transport failure")
        response = requests.Response()
        response.status_code = 200 if success else failure
        response._content = b'{"ACT":"index-a"}' if success else b'{"message":"controlled HTTP failure"}'
        if header is not None:
            response.headers["Retry-After"] = header
        response.close = lambda: closed.append(True)
        return response
    async def sleep(seconds):
        waits.append(seconds)
    monkeypatch.setattr(backend, "_headers", lambda **kwargs: {})
    monkeypatch.setattr(backend.requests, "get", request)
    monkeypatch.setattr(asyncio, "sleep", sleep)

    async def run():
        gateway = MCPGateway({"piflow-corpus": Server(mcp)}, agent_profile=BDBE_PROFILE,
            limits=Limits(timeout=budget, retry_delay=0))
        async with gateway.session() as tools:
            await tools.load("piflow-corpus", group="bdbe")
            tool = next(tool for tool in tools.loaded.values() if tool.name == "get_bdbe_db_indexes")
            if recover:
                _, result = await tools.call(tool.alias, arguments)
                assert result.data == {"ACT": "index-a"}
            else:
                with pytest.raises(QAError) as caught:
                    await tools.call(tool.alias, arguments)
                expected = {401: "authentication_required", 403: "permission_denied",
                    requests.exceptions.InvalidURL: "tool_failed"}.get(failure, "upstream_unavailable")
                assert caught.value.code == expected
            assert len(calls) == count
            assert len(closed) == (count if isinstance(failure, int) else int(recover))
            assert [delay for delay in waits if delay] == expected_wait
            assert all(call["params"] == arguments for call in calls)
    asyncio.run(run())


def test_raw_catalogue_contracts_and_scoped_agent_views():
    async def run():
        gateway = MCPGateway({"piflow-corpus": Server(mcp)},
            agent_profile=AgentProfile("catalogue_audit", "Catalogue audit", tool_scope=None))
        async with gateway.session() as tools:
            all_tools = await tools.tools("piflow-corpus")
            for query, expected in [
                ("我想找共和县光伏观测站相关的数据集", {"search_corpus_datasets"}),
                ("看下这个数据集的详情以及目录结构", {"get_corpus_dataset_detail", "get_corpus_dataset_directory"}),
                ("从 PubChem 找相似化合物 SMILES 并保存成 CSV", {"query_pubchem_compounds", "export_dataset"}),
                ("在 BDBE 找 ngs 相关的数据", {"search_bdbe_metadata"}),
                ("帮我在BDBE上找一些化工相关的数据", {"search_bdbe_metadata"}),
            ]:
                assert expected <= {tool.name for tool in select_tools(all_tools, query, source_scope=True)[:4]}
            # Loading an additional provider must retain the old plan identity.
            for tool in all_tools:
                if tool.name not in {"query_pubchem_compounds", "export_dataset"}:
                    continue
                legacy = profile(tool).model_dump(exclude={"label", "name_paths", "identifier_lookup", "selection_paths"})
                legacy["artifact"].pop("kind")
                legacy["result"].pop("format_path")
                body = {"schema": tool.schema, "annotations": {key: tool.annotations.get(key) for key in
                    ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")}, "qa": legacy}
                expected = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                assert tool.plan_signature == expected
            scoped = select_tools(all_tools, "BDBE ngs", source_scope=True)
            assert all(profile(tool).routing.source in {"", "BDBE"} for tool in scoped)
            await tools.load("piflow-corpus", group="bdbe")
            loaded = {tool.name: tool for tool in tools.loaded.values()}
            assert set(loaded) == {"search_bdbe_metadata", "get_bdbe_metadata_detail", "get_bdbe_db_indexes", "download_bdbe_genbank"}
            detail, download = loaded["get_bdbe_metadata_detail"], loaded["download_bdbe_genbank"]
            assert request_identifiers(download, {"dataids": ["NC_1", "NC_2"]}, "下载 NC_1、NC_2") == {"dataids": ["NC_1", "NC_2"]}
            assert request_identifiers(download, {"dataids": ["NC_1", "invented"]}, "下载 NC_1、NC_2") == {}
            records = backend.metadata_page({"results": [row(), row("OtherDB")], "total": 2})["items"]
            assert inputs(detail, {}, records[0])["sdi"] == "BIE-1"
            assert not same_object_identity(detail, *records)
            with pytest.raises(QAError):
                inputs(detail, {}, {**records[0], "source": "corpus"})
            with pytest.raises(QAError, match="缺少"):
                inputs(download, {}, records[0])
            for accession, expected in [
                ("NC_000001.11", ["NC_000001.11"]),
                ("NC_000001.11, AB123456.1", ["NC_000001.11", "AB123456.1"]),
                (["NC_000001.11", "AB123456.1", "NC_000001.11"], ["NC_000001.11", "AB123456.1"]),
            ]:
                selected = backend.metadata_page({"results": [row(UID=44, Accession=accession)]})["items"][0]
                assert selected["id"] == selected["sdi"] == "BIE-1"
                assert inputs(download, {}, selected)["dataids"] == expected
                assert inputs(download, {"dataids": expected}, selected)["dataids"] == expected
                # Metadata identity does not supply or replace sequence accessions.
                assert inputs(download, {}, {**selected, "id": None})["dataids"] == expected
                assert inputs(download, {}, {**selected, "id": "data-17"})["dataids"] == expected
                with pytest.raises(QAError, match="不一致"):
                    inputs(download, {"dataids": [selected["id"]]}, selected)
            for missing in ({**selected, "accessions": None}, {**selected, "source": "corpus"}):
                with pytest.raises(QAError):
                    inputs(download, {}, missing)
            desc = profile(loaded["search_bdbe_metadata"])
            search = SearchRun.create(desc.search, {"db": "BIE", "term": "ngs", "page": 1, "pagesize": 20}, ["ngs"])
            search.record({"items": records, "pagination": {"total": 2}}, desc.collection, "receipt")
            assert search.view()["unique_count"] == 2
        for agent, expected in [
            (PUBCHEM, {"query_pubchem_compounds", "export_dataset"}),
            (BDBE_PROFILE, {"search_bdbe_metadata", "get_bdbe_metadata_detail", "get_bdbe_db_indexes", "download_bdbe_genbank"}),
        ]:
            async with gateway.for_profile(agent).session() as tools:
                assert {t.name for t in await tools.tools("piflow-corpus")} == expected
    asyncio.run(run())
