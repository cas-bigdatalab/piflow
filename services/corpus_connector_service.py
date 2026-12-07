from __future__ import annotations

import io
import csv
import hashlib
import hmac
import ipaddress
import math
import logging
import os
import sqlite3
import tempfile
from contextlib import closing, contextmanager
import json
import re
import secrets
import string
import tarfile
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, unquote, urlencode, urlparse
from uuid import uuid4

import requests
from botocore.auth import S3SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials

from infra.config_loader import get_settings
from scientific_agents.dataset_qa.artifact_storage import (
    ArtifactStorageError, LocalArtifactStore, StorageConfig,
    canonical_numbers, check_identity, sign_token, storage_operation, verify_token,
)

REQUEST_TIMEOUT = 30
DATASET_PREVIEW_TIMEOUT = 600
DEFAULT_REMOTE_GRPC_PORT = 50061
DATASET_SAMPLE_MAX_SIZE = 20
DATASET_SAMPLE_MAX_RESPONSE_BYTES = 1 * 1024 * 1024
DATASET_SAMPLE_MAX_RECORD_BYTES = 256 * 1024
_TTL_PATTERN = re.compile(r"^\s*(\d+)\s*([smhdSMHD]?)\s*$")
_EARTH_SYSTEM_NUMERICAL_SIMULATION_SOURCE = "地球系统数值模拟装置"
_HUGGING_FACE_SOURCE = "Hugging Face"
_DIRECTORY_DATASET_SOURCES = frozenset(
    {
        _EARTH_SYSTEM_NUMERICAL_SIMULATION_SOURCE,
        _HUGGING_FACE_SOURCE,
    }
)


def create_remote_execution_client(remote_grpc_target: str):
    from piflow_engine.cn.piflow.remote.client import RemoteExecutionClient

    return RemoteExecutionClient(remote_grpc_target)


def list_connector_resources(
    *,
    page_num: int = 1,
    page_size: int = 10,
    grpc_port: int = DEFAULT_REMOTE_GRPC_PORT,
    keyword: str | None = None,
) -> dict[str, dict[str, Any]]:
    if page_num <= 0:
        raise ValueError("page_num must be positive")
    if page_size <= 0:
        raise ValueError("page_size must be positive")
    if grpc_port <= 0:
        raise ValueError("grpc_port must be positive")

    payload = _fetch_connector_page(page_num=page_num, page_size=page_size, keyword=keyword)
    items = _filter_connector_items(
        _extract_connector_page_items(payload),
        keyword=keyword,
    )

    result: dict[str, dict[str, Any]] = {}
    for item in items:
        connector = _normalize_connector_detail(item)
        connector_id = str(connector.get("connectorId", "") or "").strip()
        if not connector_id:
            continue
        remote_grpc_target, resource = _resolve_remote_resource(connector, grpc_port=grpc_port)
        result[connector_id] = {
            "connector": connector,
            "remote_grpc_target": remote_grpc_target,
            "resource": resource,
        }
    return result


def list_connector_details(
    *,
    page_num: int = 1,
    page_size: int = 10,
    keyword: str | None = None,
) -> dict[str, Any]:
    payload = _fetch_connector_page(page_num=page_num, page_size=page_size, keyword=keyword)
    items = _filter_connector_items(
        _extract_connector_page_items(payload),
        keyword=keyword,
    )

    result_items: list[dict[str, Any]] = []
    for item in items:
        connector = _normalize_connector_detail(item)
        if not str(connector.get("connectorId", "") or "").strip():
            continue
        result_items.append({"connector": connector})
    return {
        "items": result_items,
        "pagination": _extract_pagination(payload, page_num=page_num, page_size=page_size, item_count=len(result_items)),
    }


def list_connector_details_with_resources(
    *,
    page_num: int = 1,
    page_size: int = 10,
    grpc_port: int = DEFAULT_REMOTE_GRPC_PORT,
    keyword: str | None = None,
) -> dict[str, Any]:
    payload = _fetch_connector_page(page_num=page_num, page_size=page_size, keyword=keyword)
    items = _filter_connector_items(
        _extract_connector_page_items(payload),
        keyword=keyword,
    )

    result_items: list[dict[str, Any]] = []
    for item in items:
        connector = _normalize_connector_detail(item)
        connector_id = str(connector.get("connectorId", "") or "").strip()
        if not connector_id:
            continue
        remote_grpc_target, resource = _resolve_remote_resource(connector, grpc_port=grpc_port)
        result_items.append(
            {
                "connector": connector,
                "remote_grpc_target": remote_grpc_target,
                "resource": resource,
                "resource_display": _format_resource_display(resource),
            }
        )

    _mark_recommended_connector_items(result_items)
    return {
        "items": result_items,
        "pagination": _extract_pagination(payload, page_num=page_num, page_size=page_size, item_count=len(result_items)),
    }


def get_dataset_connector_resource(
    dataset_id: str,
    *,
    grpc_port: int = DEFAULT_REMOTE_GRPC_PORT,
) -> dict[str, Any]:
    return get_dataset_connector_detail_with_resource(dataset_id, grpc_port=grpc_port)


def get_dataset_connector_detail_with_resource(
    dataset_id: str,
    *,
    grpc_port: int = DEFAULT_REMOTE_GRPC_PORT,
    page_num: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    normalized_dataset_id = str(dataset_id or "").strip()
    if not normalized_dataset_id:
        raise ValueError("dataset_id is required")
    if grpc_port <= 0:
        raise ValueError("grpc_port must be positive")

    dataset = _normalize_dataset_detail(_fetch_dataset_detail(normalized_dataset_id))
    connectors = dataset.get("connectors", [])
    connector_id = str(dataset.get("connectorId", "") or "").strip()
    if not connector_id and connectors:
        connector_id = str(connectors[0].get("connectorId", "") or "").strip()
    if not connector_id:
        raise ValueError(f"dataset detail does not contain connectorId for dataset_id={normalized_dataset_id}")

    connector_resources = list_connector_resources(
        page_num=page_num,
        page_size=page_size,
        grpc_port=grpc_port,
    )
    connector_entry = connector_resources.get(connector_id)
    if connector_entry is None:
        raise ValueError(
            f"connector detail not found in connector page for dataset_id={normalized_dataset_id}, connectorId={connector_id}"
        )

    resolved_connectors = _resolve_dataset_connectors(connectors, connector_resources)
    return {
        "dataset": {
            "id": str(dataset.get("id", "")).strip(),
            "cstr": str(dataset.get("cstr", "")).strip(),
            "title": str(dataset.get("title", "")).strip(),
            "connectorId": connector_id,
            "fromName": str(dataset.get("fromName", "")).strip(),
            "connectors": resolved_connectors,
            "replicaCount": len(resolved_connectors),
        },
        "connector": connector_entry["connector"],
        "remote_grpc_target": str(connector_entry["remote_grpc_target"]),
        "resource": dict(connector_entry["resource"]),
    }


def list_dataset_details(
    *,
    page_num: int = 1,
    page_size: int = 10,
    filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if page_num <= 0:
        raise ValueError("page_num must be positive")
    if page_size <= 0:
        raise ValueError("page_size must be positive")

    # A dataset-list request must see one consistent, freshly loaded connector
    # view.  The same snapshot is also used below when enriching datasets, so a
    # request never scans connector pages twice.
    connector_snapshot = _fetch_all_connector_details()
    effective_filters = _apply_enabled_connector_sources(
        _normalize_dataset_source_filter(filters),
        connector_snapshot=connector_snapshot,
    )
    if effective_filters is None:
        return _empty_dataset_page(
            page_num=page_num,
            page_size=page_size,
            total=0,
        )

    payload = _fetch_dataset_page(
        page_num=page_num,
        page_size=page_size,
        filters=effective_filters,
    )
    dataset_items = _extract_page_items(payload, entity_name="dataset")
    connector_refs = [
        connector_ref
        for item in dataset_items
        if isinstance(item, dict)
        for connector_ref in _extract_dataset_connectors(item)
    ]
    connector_lookup = _add_connector_resources(
        connector_snapshot,
        connector_refs=connector_refs,
    )

    grouped_dataset_details: dict[str, dict[str, Any]] = {}
    for item in dataset_items:
        dataset_detail = _normalize_dataset_detail(item)
        dataset_key = _first_non_empty_string(dataset_detail.get("id"), dataset_detail.get("cstr"))
        existing_detail = grouped_dataset_details.get(dataset_key)
        if existing_detail is not None:
            existing_detail["connectors"] = _merge_dataset_connectors(existing_detail["connectors"], dataset_detail["connectors"])
            continue
        grouped_dataset_details[dataset_key] = dataset_detail

    result_items: list[dict[str, Any]] = []
    for dataset_detail in grouped_dataset_details.values():
        connectors = _resolve_dataset_connectors(dataset_detail["connectors"], connector_lookup)
        _mark_recommended_connectors(connectors)
        dataset_detail["connectors"] = connectors
        if connectors:
            primary_connector = connectors[0]
            dataset_detail["connectorId"] = primary_connector["connectorId"]
            dataset_detail["fromName"] = primary_connector["fromName"]
            connector_organization = _first_non_empty_string(
                primary_connector.get("connectorOrganization"),
            )
            dataset_detail["connectorOrganization"] = connector_organization
            dataset_detail["name"] = _first_non_empty_string(
                primary_connector.get("name"),
                connector_organization,
            )
        dataset_detail["replicaCount"] = len(connectors)
        result_items.append(dataset_detail)

    result = {
        "items": result_items,
        "pagination": _extract_pagination(
            payload,
            page_num=page_num,
            page_size=page_size,
            item_count=len(result_items),
        ),
    }
    return result


def list_dataset_details_v2(
    *,
    page_num: int = 1,
    page_size: int = 10,
    filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if page_num <= 0:
        raise ValueError("page_num must be positive")
    if page_size <= 0:
        raise ValueError("page_size must be positive")

    payload = _fetch_dataset_page(
        page_num=page_num,
        page_size=page_size,
        filters=filters,
    )
    dataset_items = _extract_page_items(payload, entity_name="dataset")
    result_items = [
        {
            **item,
            "replicaCount": 1,
        }
        for item in dataset_items
    ]

    return {
        "items": result_items,
        "pagination": _extract_pagination(
            payload,
            page_num=page_num,
            page_size=page_size,
            item_count=len(result_items),
        ),
    }


def get_available_dataset_total() -> int:
    """Return the dataset count exposed by enabled connectors only.

    This deliberately performs unfiltered upstream queries.  Disabled
    connector datasets are subtracted from the global dataset total to match
    the visibility rule used by the dataset list endpoint.
    """
    connector_snapshot = _fetch_all_connector_details()
    all_datasets_payload = _fetch_dataset_page(page_num=1, page_size=1)
    all_datasets_total = _extract_pagination(
        all_datasets_payload,
        page_num=1,
        page_size=1,
        item_count=len(_extract_page_items(all_datasets_payload, entity_name="dataset")),
    )["total"]

    disabled_datasets_total = 0
    # Upstream filters identify sources by name, so a shared enabled name must
    # not be subtracted merely because another connector with that name is off.
    counted_names = {str(connector.get("name", "") or "").strip()
        for connector in connector_snapshot.values() if _is_connector_enabled(connector)}
    for connector in connector_snapshot.values():
        if _is_connector_enabled(connector):
            continue
        connector_name = str(connector.get("name", "") or "").strip()
        if not connector_name or connector_name in counted_names:
            continue
        counted_names.add(connector_name)
        payload = _fetch_dataset_page(
            page_num=1,
            page_size=1,
            filters={"sources": [connector_name]},
        )
        disabled_datasets_total += _extract_pagination(
            payload,
            page_num=1,
            page_size=1,
            item_count=len(_extract_page_items(payload, entity_name="dataset")),
        )["total"]

    return max(0, all_datasets_total - disabled_datasets_total)


def get_dataset_detail(dataset_id: str) -> dict[str, Any]:
    normalized_dataset_id = str(dataset_id or "").strip()
    if not normalized_dataset_id:
        raise ValueError("dataset_id is required")
    dataset_detail = _normalize_dataset_detail(_fetch_dataset_detail(normalized_dataset_id))
    connector_lookup = (
        _add_connector_resources(_fetch_all_connector_details(), connector_refs=dataset_detail["connectors"])
        if dataset_detail["connectors"]
        else {}
    )
    connectors = _resolve_dataset_connectors(dataset_detail["connectors"], connector_lookup)
    _mark_recommended_connectors(connectors)
    dataset_detail["connectors"] = connectors
    if connectors:
        primary_connector = connectors[0]
        dataset_detail["connectorId"] = primary_connector["connectorId"]
        dataset_detail["fromName"] = primary_connector["fromName"]
        connector_organization = _first_non_empty_string(
            primary_connector.get("connectorOrganization"),
        )
        dataset_detail["connectorOrganization"] = connector_organization
        dataset_detail["name"] = _first_non_empty_string(
            primary_connector.get("name"),
            connector_organization,
        )
    dataset_detail["replicaCount"] = len(connectors)
    return dataset_detail


def get_dataset_detail_by_cstr(cstr: str) -> dict[str, Any]:
    normalized_cstr = _normalize_required_text(cstr, field_name="cstr")
    base_url = str(get_settings().corpus_route.base_url or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("settings.corpus_route.base_url must not be empty")

    url = f"{base_url}/dataset/{normalized_cstr}"
    try:
        response = requests.get(
            url,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(f"failed to fetch dataset detail for cstr={normalized_cstr}: {exc}") from exc

    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"dataset detail response must be a json object for cstr={normalized_cstr}")
    if int(payload.get("code", 0) or 0) != 200:
        raise ValueError(
            f"dataset detail request failed for cstr={normalized_cstr}: {payload.get('message', '')}"
        )

    data = payload.get("data") or {}
    if not isinstance(data, dict):
        raise ValueError(f"dataset detail response data must be an object for cstr={normalized_cstr}")
    if not data:
        raise ValueError(f"dataset detail response data is empty for cstr={normalized_cstr}")
    return data


def should_query_dataset_directory(cstr: str) -> bool:
    """Whether a dataset must be browsed through the metacat directory API."""
    normalized_cstr = _normalize_required_text(cstr, field_name="cstr")
    if normalized_cstr == "ST001-CAMPBELL-B001":
        return True
    dataset = get_dataset_detail_by_cstr(normalized_cstr)
    source = str(dataset.get("source") or "").strip()
    return source in _DIRECTORY_DATASET_SOURCES


def get_dataset_preview(cstr: str) -> dict[str, Any]:
    normalized_cstr = _normalize_required_text(cstr, field_name="cstr")
    return _request_corpus_route(
        "GET",
        "/corpus.dataset.preview",
        params={"cstr": normalized_cstr},
        timeout=DATASET_PREVIEW_TIMEOUT,
    )


def get_dataset_sampler(cstr: str, *, size: int = 5) -> dict[str, Any]:
    """Return the upstream random sample response without reshaping it."""
    normalized_cstr = _normalize_required_text(cstr, field_name="cstr")
    if size <= 0:
        raise ValueError("size must be positive")
    return _request_corpus_route(
        "GET",
        "/corpus.dataset.sampler",
        params={"cstr": normalized_cstr, "size": size},
    )


def get_dataset_directory(cstr: str, *, file_id: str | None = None) -> dict[str, Any]:
    normalized_cstr = _normalize_required_text(cstr, field_name="cstr")
    params = {"cstr": normalized_cstr}
    if file_id is not None:
        params["fileId"] = _normalize_required_text(file_id, field_name="fileId")
    return _request_corpus_route("GET", "/metacat.file.dir.query", params=params)


def get_dataset_files_by_cstr(cstr: str) -> dict[str, Any]:
    """Return the upstream file records for a dataset cstr."""
    normalized_cstr = _normalize_required_text(cstr, field_name="cstr")
    return _request_corpus_route(
        "GET",
        "/dataset.files.queryByCstr",
        params={"cstr": normalized_cstr},
    )


def get_dataset_schema_and_sample(cstr: str, *, size: int = 5) -> dict[str, Any]:
    """Return schemas and bounded samples from the first directory level.

    The directory service is intentionally queried at most two levels deep:
    the dataset root and, for each root directory, that directory's immediate
    children.  Nested directories are not expanded.
    """
    normalized_cstr = _normalize_required_text(cstr, field_name="cstr")
    if size <= 0:
        raise ValueError("size must be positive")
    requested_size = min(size, DATASET_SAMPLE_MAX_SIZE)

    root_payload = get_dataset_directory(normalized_cstr)
    root_nodes = _directory_nodes(root_payload)
    candidate_nodes = [node for node in root_nodes if _is_sample_file(node)]

    # A root directory is expanded once.  Its children are inspected but any
    # child directory is deliberately ignored.
    for node in root_nodes:
        if not _is_directory_node(node):
            continue
        child_payload = get_dataset_directory(
            normalized_cstr,
            file_id=str(node.get("fileId") or "").strip(),
        )
        candidate_nodes.extend(
            child for child in _directory_nodes(child_payload) if _is_sample_file(child)
        )

    unique_nodes: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for node in candidate_nodes:
        download_url = str(node.get("downloadUrl") or "").strip()
        if download_url and download_url not in seen_urls:
            seen_urls.add(download_url)
            unique_nodes.append(node)

    files: list[dict[str, Any]] = []
    warnings: list[str] = []
    remaining = requested_size
    total_sample_bytes = 0

    for node in unique_nodes:
        if remaining <= 0:
            break
        download_url = str(node["downloadUrl"]).strip()
        file_name = str(node.get("name") or _url_file_name(download_url)).strip()
        file_result: dict[str, Any] = {
            "fileName": file_name,
            "downloadUrl": download_url,
            "format": _json_file_format(download_url),
            "schema": None,
            "data": [],
            "returnedCount": 0,
            "truncated": False,
            "warnings": [],
        }
        try:
            schema_payload = _request_corpus_route(
                "GET",
                "/api.schema.infer",
                params={"filePath": download_url},
            )
            _require_success_payload(schema_payload, endpoint="/api.schema.infer")
            file_result["schema"] = schema_payload.get("data")
        except Exception as exc:
            file_result["warnings"].append(f"schema inference failed: {exc}")

        try:
            sample_payload = _request_corpus_route(
                "GET",
                "/corpus.url.sampler",
                params={"url": download_url, "size": remaining},
            )
            _require_success_payload(sample_payload, endpoint="/corpus.url.sampler")
            raw_data = sample_payload.get("data")
            sample_data = raw_data if isinstance(raw_data, list) else ([] if raw_data is None else [raw_data])
            bounded_data, record_truncated = _bound_sample_data(sample_data)
            encoded_size = _json_size(bounded_data)
            available_bytes = max(0, DATASET_SAMPLE_MAX_RESPONSE_BYTES - total_sample_bytes)
            if encoded_size > available_bytes:
                bounded_data = _fit_sample_to_bytes(bounded_data, available_bytes)
                record_truncated = True
            file_result["data"] = bounded_data
            file_result["returnedCount"] = len(bounded_data)
            file_result["truncated"] = record_truncated or len(bounded_data) < len(sample_data)
            remaining -= len(bounded_data)
            total_sample_bytes += _json_size(bounded_data)
        except Exception as exc:
            file_result["warnings"].append(f"sample extraction failed: {exc}")

        if file_result["warnings"]:
            warnings.extend(f"{file_name}: {warning}" for warning in file_result["warnings"])
        files.append(file_result)

    return {
        "cstr": normalized_cstr,
        "requestedSize": size,
        "effectiveSize": requested_size,
        "sizeCapped": size != requested_size,
        "returnedCount": sum(int(item["returnedCount"]) for item in files),
        "hasSample": any(item["returnedCount"] > 0 for item in files),
        "files": files,
        "warnings": warnings,
    }


def get_file_schema_and_sample(download_url: str, *, size: int = 5) -> dict[str, Any]:
    """Return a bounded schema and sample for one JSON/JSONL download URL."""
    base = _file_preview_base(download_url)
    if not base["previewable"]:
        return {**base, "schema": None, "data": [], "returnedCount": 0, "warnings": []}
    if size <= 0:
        raise ValueError("size must be positive")
    schema = _file_schema_fields(base["downloadUrl"])
    sample = _file_record_fields(base["downloadUrl"], size)
    return {**base, **schema, **sample, "warnings": schema["warnings"] + sample["warnings"]}


def get_file_schema(download_url: str) -> dict[str, Any]:
    """Read only the schema, with the existing URL and format validation."""
    base = _file_preview_base(download_url)
    fields = _file_schema_fields(base["downloadUrl"]) if base["previewable"] else {"schema": None, "warnings": []}
    return {**base, **fields}


def get_file_records(download_url: str, *, size: int = 5) -> dict[str, Any]:
    """Read only bounded sample records using the existing sampler semantics."""
    base = _file_preview_base(download_url)
    fields = _file_record_fields(base["downloadUrl"], size) if base["previewable"] else {
        "data": [], "returnedCount": 0, "warnings": []}
    return {**base, **fields}


def _file_preview_base(download_url: str) -> dict[str, Any]:
    normalized_url = _normalize_required_text(download_url, field_name="downloadUrl")
    parsed_url = urlparse(normalized_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ValueError("downloadUrl must be an absolute http or https URL")

    file_format = _json_file_format(normalized_url)
    return {
        "downloadUrl": normalized_url,
        "previewable": file_format is not None,
        "message": "不可预览：仅支持 .json 和 .jsonl 文件" if file_format is None else "",
        "format": file_format,
    }


def _file_schema_fields(normalized_url: str) -> dict[str, Any]:
    warnings: list[str] = []
    schema: Any = None

    try:
        schema_payload = _request_corpus_route(
            "GET",
            "/api.schema.infer",
            params={"filePath": normalized_url},
        )
        _require_success_payload(schema_payload, endpoint="/api.schema.infer")
        schema = schema_payload.get("data")
    except Exception as exc:
        warnings.append(f"schema inference failed: {exc}")
    return {"schema": schema, "warnings": warnings}


def _file_record_fields(normalized_url: str, size: int) -> dict[str, Any]:
    if size <= 0:
        raise ValueError("size must be positive")
    effective_size = min(size, DATASET_SAMPLE_MAX_SIZE)
    warnings: list[str] = []
    data: list[Any] = []
    truncated = size != effective_size

    try:
        sample_payload = _request_corpus_route(
            "GET",
            "/corpus.url.sampler",
            params={"url": normalized_url, "size": effective_size},
        )
        _require_success_payload(sample_payload, endpoint="/corpus.url.sampler")
        raw_data = sample_payload.get("data")
        sample_data = raw_data if isinstance(raw_data, list) else ([] if raw_data is None else [raw_data])
        data, record_truncated = _bound_sample_data(sample_data)
        if _json_size(data) > DATASET_SAMPLE_MAX_RESPONSE_BYTES:
            data = _fit_sample_to_bytes(data, DATASET_SAMPLE_MAX_RESPONSE_BYTES)
            record_truncated = True
        truncated = truncated or record_truncated or len(data) < len(sample_data)
    except Exception as exc:
        warnings.append(f"sample extraction failed: {exc}")

    return {
        "data": data,
        "requestedSize": size,
        "effectiveSize": effective_size,
        "returnedCount": len(data),
        "truncated": truncated,
        "warnings": warnings,
    }


def _directory_nodes(payload: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = payload.get("data")
    if not isinstance(nodes, list):
        return []
    return [node for node in nodes if isinstance(node, dict)]


def _require_success_payload(payload: dict[str, Any], *, endpoint: str) -> None:
    code = payload.get("code")
    if code is not None and str(code) != "200":
        raise RuntimeError(f"{endpoint} failed: {payload.get('message') or code}")


def _is_directory_node(node: dict[str, Any]) -> bool:
    return node.get("isFile") is False and bool(str(node.get("fileId") or "").strip())


def _is_sample_file(node: dict[str, Any]) -> bool:
    if node.get("isFile") is not True:
        return False
    download_url = str(node.get("downloadUrl") or "").strip()
    return bool(download_url) and _json_file_format(download_url) is not None


def _url_file_name(download_url: str) -> str:
    return Path(unquote(urlparse(download_url).path)).name


def _json_file_format(download_url: str) -> str | None:
    suffix = Path(urlparse(download_url).path).suffix.lower()
    if suffix == ".json":
        return "json"
    if suffix == ".jsonl":
        return "jsonl"
    return None


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _bound_sample_data(data: list[Any]) -> tuple[list[Any], bool]:
    bounded: list[Any] = []
    truncated = False
    for record in data:
        if _json_size(record) <= DATASET_SAMPLE_MAX_RECORD_BYTES:
            bounded.append(record)
            continue
        bounded.append(
            {
                "__truncated__": True,
                "__reason__": "record exceeds DATASET_SAMPLE_MAX_RECORD_BYTES",
                "__originalBytes__": _json_size(record),
            }
        )
        truncated = True
    return bounded, truncated


def _fit_sample_to_bytes(data: list[Any], max_bytes: int) -> list[Any]:
    if max_bytes <= 2:
        return []
    fitted: list[Any] = []
    for record in data:
        candidate = fitted + [record]
        if _json_size(candidate) > max_bytes:
            break
        fitted.append(record)
    return fitted


def get_dataset_file_jsonl(cstr: str, *, file_name: str | None = None) -> dict[str, Any]:
    normalized_cstr = _normalize_required_text(cstr, field_name="cstr")
    download_urls = _fetch_dataset_file_urls(normalized_cstr)
    if not download_urls:
        raise ValueError(f"no dataset file url found for cstr={normalized_cstr}")

    selected_record = _select_dataset_file_record(download_urls, file_name=file_name)
    file_bytes = _download_bytes(selected_record["downloadUrl"])
    parsed_json, content_file_name = _parse_json_file(
        file_bytes,
        download_url=selected_record["downloadUrl"],
    )
    return {
        "cstr": normalized_cstr,
        "fileName": selected_record["fileName"],
        "downloadUrl": selected_record["downloadUrl"],
        "contentFileName": content_file_name,
        "json": parsed_json,
    }


def create_corpus_connector(connector: dict[str, Any]) -> dict[str, Any]:
    return _request_corpus_route("POST", "/dataset.connector.save", json_body=connector)


def update_corpus_connector(connector: dict[str, Any]) -> dict[str, Any]:
    return _request_corpus_route("POST", "/dataset.connector.update", json_body=connector)


def delete_corpus_connector(connector_id: str) -> dict[str, Any]:
    normalized_connector_id = _normalize_required_text(connector_id, field_name="id")
    return _request_corpus_route("GET", "/dataset.connector.delete", params={"id": normalized_connector_id})


def disable_corpus_connector(connector_id: str) -> dict[str, Any]:
    normalized_connector_id = _normalize_required_text(connector_id, field_name="id")
    return _request_corpus_route("GET", "/dataset.connector.disable", params={"id": normalized_connector_id})


def get_corpus_connector_detail(connector_id: str) -> dict[str, Any]:
    normalized_connector_id = _normalize_required_text(connector_id, field_name="id")
    return _request_corpus_route("GET", "/dataset.connector.detail", params={"id": normalized_connector_id})


def get_corpus_connector_latency(
    connector_id: str,
    *,
    grpc_port: int = DEFAULT_REMOTE_GRPC_PORT,
) -> dict[str, Any]:
    normalized_connector_id = _normalize_required_text(connector_id, field_name="id")
    if grpc_port <= 0:
        raise ValueError("grpc_port must be positive")

    connector_lookup = _fetch_connector_details_by_connector_id({normalized_connector_id})
    connector = connector_lookup.get(normalized_connector_id)
    if connector is None:
        raise ValueError(f"connector not found: {normalized_connector_id}")

    remote_grpc_target, resource = _resolve_remote_resource(
        connector,
        grpc_port=grpc_port,
    )
    latency_ms = resource.get("latency_ms")
    if latency_ms is None:
        raise RuntimeError(
            f"failed to probe connector latency for connector_id={normalized_connector_id}"
        )
    return {
        "connectorId": normalized_connector_id,
        "remote_grpc_target": remote_grpc_target,
        "latency_ms": latency_ms,
    }


def enable_corpus_connector(connector_id: str) -> dict[str, Any]:
    normalized_connector_id = _normalize_required_text(connector_id, field_name="id")
    return _request_corpus_route("GET", "/dataset.connector.enable", params={"id": normalized_connector_id})


def get_corpus_connector_tree() -> dict[str, Any]:
    return _request_corpus_route("GET", "/dataset.connector.tree")


def create_rustfs_temporary_credentials(
    ttl: str,
    *,
    name: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    ttl_seconds = _parse_ttl_seconds(ttl)
    expiration = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
    expiration_text = expiration.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    generated_access_key = _generate_rustfs_access_key()
    generated_secret_key = _generate_rustfs_secret_key()

    payload = {
        "accessKey": generated_access_key,
        "secretKey": generated_secret_key,
        "name": _normalize_optional_text(name) or f"mount-{uuid4().hex[:12]}",
        "description": _normalize_optional_text(description) or "",
        "expiration": expiration_text,
    }
    response_payload = _request_rustfs_admin(
        "PUT",
        "/rustfs/admin/v3/add-service-accounts",
        json_body=payload,
    )
    credentials_payload = response_payload.get("credentials")
    if isinstance(credentials_payload, dict):
        response_payload = credentials_payload
    access_key = _normalize_required_response_text(
        response_payload.get("accessKey"),
        field_name="accessKey",
    )
    secret_key = _normalize_required_response_text(
        response_payload.get("secretKey"),
        field_name="secretKey",
    )
    response_expiration = _normalize_required_response_text(
        response_payload.get("expiration") or response_payload.get("expiry"),
        field_name="expiration",
    )
    return {
        "credentials": {
            "accessKey": access_key,
            "secretKey": secret_key,
            "expiration": response_expiration,
        }
    }


def build_rustfs_mount_info(
    file_name: str,
    *,
    ttl: str = "3m",
) -> dict[str, Any]:
    normalized_input_file_name = _normalize_required_text(file_name, field_name="fileName")
    mount_file_name = _normalize_mount_file_name(normalized_input_file_name)
    mount_dir_name = _derive_mount_dir_name(normalized_input_file_name)
    mount_path = f"/mnt/corpus/{mount_dir_name}"
    mount_account_name = _derive_mount_account_name(normalized_input_file_name)
    credentials_result = create_rustfs_temporary_credentials(
        ttl,
        name=mount_account_name,
        description=f"temporary mount credential for {mount_file_name}",
    )
    credentials = credentials_result["credentials"]
    access_key = _normalize_required_response_text(credentials.get("accessKey"), field_name="accessKey")
    secret_key = _normalize_required_response_text(credentials.get("secretKey"), field_name="secretKey")
    expiration = _normalize_required_response_text(credentials.get("expiration"), field_name="expiration")

    install_command = "curl https://rclone.org/install.sh | sudo bash"
    mkdir_command = f"mkdir -p {mount_path}"
    mount_command = (
        "rclone --config /dev/null mount MOUNTTMP:corpus \\\n"
        f"  {mount_path} \\\n"
        f"  --include '/{mount_file_name}' \\\n"
        "  --vfs-cache-mode full \\\n"
        "  --read-only \\\n"
        "  --daemon"
    )
    script = "\n".join(
        [
            "# CentOS 安装 rclone",
            install_command,
            "",
            "export RCLONE_CONFIG_MOUNTTMP_TYPE='s3'",
            "export RCLONE_CONFIG_MOUNTTMP_PROVIDER='Other'",
            f"export RCLONE_CONFIG_MOUNTTMP_ACCESS_KEY_ID='{access_key}'",
            f"export RCLONE_CONFIG_MOUNTTMP_SECRET_ACCESS_KEY='{secret_key}'",
            "export RCLONE_CONFIG_MOUNTTMP_ENDPOINT='http://10.0.85.201:9000'",
            "export RCLONE_CONFIG_MOUNTTMP_REGION='cn-east-1'",
            "",
            "# 创建本地目录",
            mkdir_command,
            "",
            mount_command,
        ]
    )
    return {
        "fileName": mount_file_name,
        "mountDirName": mount_dir_name,
        "mountPath": mount_path,
        "ttl": ttl,
        "credentials": {
            "accessKey": access_key,
            "secretKey": secret_key,
            "expiration": expiration,
        },
        "env": {
            "RCLONE_CONFIG_MOUNTTMP_TYPE": "s3",
            "RCLONE_CONFIG_MOUNTTMP_PROVIDER": "Other",
            "RCLONE_CONFIG_MOUNTTMP_ACCESS_KEY_ID": access_key,
            "RCLONE_CONFIG_MOUNTTMP_SECRET_ACCESS_KEY": secret_key,
            "RCLONE_CONFIG_MOUNTTMP_ENDPOINT": "http://10.0.85.201:9000",
            "RCLONE_CONFIG_MOUNTTMP_REGION": "cn-east-1",
        },
        "commands": {
            "installRclone": install_command,
            "mkdir": mkdir_command,
            "mount": mount_command,
        },
        "script": script,
    }


def _fetch_dataset_detail(dataset_id: str) -> dict[str, Any]:
    base_url = str(get_settings().corpus_route.base_url or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("settings.corpus_route.base_url must not be empty")

    url = f"{base_url}/dataset.queryDataset"
    try:
        response = requests.get(
            url,
            params={"id": dataset_id},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(f"failed to fetch dataset detail for dataset_id={dataset_id}: {exc}") from exc

    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"dataset detail response must be a json object for dataset_id={dataset_id}")
    if int(payload.get("code", 0) or 0) != 200:
        raise ValueError(
            f"dataset detail request failed for dataset_id={dataset_id}: {payload.get('message', '')}"
        )

    data = payload.get("data")
    if data is None or data == {}:
        raise ValueError(f"dataset detail is empty for dataset_id={dataset_id}; check upstream catalog and detail endpoint")
    if not isinstance(data, dict):
        raise ValueError(f"dataset detail response data must be an object for dataset_id={dataset_id}")
    if not data:
        raise ValueError(f"dataset detail response data is empty for dataset_id={dataset_id}")
    return data


def _request_rustfs_admin(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    base_url = str(settings.rustfs_admin.base_url or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("settings.rustfs_admin.base_url must not be empty")

    access_key = str(settings.rustfs_admin.access_key or "").strip()
    secret_key = str(settings.rustfs_admin.secret_key or "").strip()
    if not access_key or not secret_key:
        raise ValueError("settings.rustfs_admin.access_key and secret_key must not be empty")

    service = str(settings.rustfs_admin.service or "s3").strip() or "s3"
    region = str(settings.rustfs_admin.region or "us-east-1").strip() or "us-east-1"
    session_token = str(settings.rustfs_admin.session_token or "").strip()
    timeout_seconds = int(settings.rustfs_admin.timeout_seconds or REQUEST_TIMEOUT)
    if timeout_seconds <= 0:
        raise ValueError("settings.rustfs_admin.timeout_seconds must be positive")

    url = f"{base_url}{path}"
    normalized_method = str(method or "").strip().upper()
    body_text = json.dumps(_normalize_json_body(json_body), ensure_ascii=False, separators=(",", ":"))
    headers = {
        "Content-Type": "application/json",
        "X-Amz-Content-Sha256": "UNSIGNED-PAYLOAD",
    }

    request = AWSRequest(
        method=normalized_method,
        url=url,
        data=body_text,
        headers=headers,
    )
    request.context["payload_signing_enabled"] = False
    S3SigV4Auth(
        Credentials(access_key=access_key, secret_key=secret_key, token=session_token or None),
        service,
        region,
    ).add_auth(request)

    prepared_request = request.prepare()
    try:
        response = requests.request(
            normalized_method,
            url,
            data=body_text,
            headers=dict(prepared_request.headers.items()),
            timeout=timeout_seconds,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"failed to request rustfs admin path={path}: {exc}") from exc
    if int(getattr(response, "status_code", 200) or 200) >= 400:
        raise RuntimeError(
            f"rustfs admin request failed path={path} "
            f"status={getattr(response, 'status_code', 'unknown')} "
            f"body={getattr(response, 'text', '')}"
        )

    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"rustfs admin response must be a json object for path={path}")
    return payload


def _request_corpus_route(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: int = REQUEST_TIMEOUT,
) -> dict[str, Any]:
    base_url = str(get_settings().corpus_route.base_url or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("settings.corpus_route.base_url must not be empty")

    normalized_method = str(method or "").strip().upper()
    if normalized_method not in {"GET", "POST"}:
        raise ValueError(f"unsupported corpus route method: {method}")
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    url = f"{base_url}{path}"
    normalized_params = _normalize_query_params(params)
    normalized_json_body = _normalize_json_body(json_body)
    try:
        if normalized_method == "GET":
            response = requests.get(
                url,
                params=normalized_params,
                timeout=timeout,
            )
        else:
            response = requests.post(
                url,
                params=normalized_params,
                json=normalized_json_body,
                timeout=timeout,
            )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(f"failed to request corpus route path={path}: {exc}") from exc

    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"corpus route response must be a json object for path={path}")
    return payload


def _parse_ttl_seconds(ttl: str) -> int:
    normalized_ttl = str(ttl or "").strip()
    if not normalized_ttl:
        raise ValueError("ttl is required")

    match = _TTL_PATTERN.fullmatch(normalized_ttl)
    if match is None:
        raise ValueError("ttl must look like '30s', '5m', '1h', or '1d'")

    amount = int(match.group(1))
    if amount <= 0:
        raise ValueError("ttl must be positive")

    unit = match.group(2).lower() or "s"
    multiplier = {
        "s": 1,
        "m": 60,
        "h": 3600,
        "d": 86400,
    }[unit]
    ttl_seconds = amount * multiplier
    if ttl_seconds > 7 * 24 * 3600:
        raise ValueError("ttl must not exceed 7d")
    return ttl_seconds


def _normalize_mount_file_name(file_name: str) -> str:
    normalized = _normalize_required_text(file_name, field_name="fileName")
    if "." not in normalized:
        return f"{normalized}.tar"
    return normalized


def _derive_mount_dir_name(file_name: str) -> str:
    normalized = _normalize_required_text(file_name, field_name="fileName")
    name_without_suffix = Path(normalized).stem if "." in normalized else normalized
    return name_without_suffix.upper()


def _derive_mount_account_name(file_name: str) -> str:
    normalized = _normalize_required_text(file_name, field_name="fileName")
    sanitized = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    return f"mount-{sanitized or 'temp'}"


def _normalize_optional_text(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def _normalize_required_response_text(value: Any, *, field_name: str) -> str:
    normalized = _normalize_optional_text(value)
    if normalized is None:
        raise ValueError(f"rustfs admin response missing {field_name}")
    return normalized


def _generate_rustfs_access_key(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _generate_rustfs_secret_key(length: int = 40) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _fetch_dataset_page(*, page_num: int, page_size: int, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    base_url = str(get_settings().corpus_route.base_url or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("settings.corpus_route.base_url must not be empty")

    url = f"{base_url}/dataset.page"
    request_body = _normalize_dataset_filters(filters)
    try:
        response = requests.post(
            url,
            params={"pageNum": page_num, "pageSize": page_size},
            json=request_body,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(
            f"failed to fetch dataset page for pageNum={page_num}, pageSize={page_size}: {exc}"
        ) from exc

    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("dataset page response must be a json object")
    if int(payload.get("code", 0) or 0) != 200:
        raise ValueError(f"dataset page request failed: {payload.get('message', '')}")
    return payload


def _fetch_all_dataset_items(
    *,
    page_size: int,
    filters: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch all upstream pages so filtering can produce an accurate total."""
    all_items: list[dict[str, Any]] = []
    page_num = 1
    seen_pages: set[tuple[tuple[str, str, str, tuple[str, ...]], ...]] = set()

    while True:
        payload = _fetch_dataset_page(
            page_num=page_num,
            page_size=page_size,
            filters=filters,
        )
        page_items = _extract_page_items(payload, entity_name="dataset")
        if not page_items:
            break

        page_signature = tuple(
            (
                _first_non_empty_string(item.get("id")),
                _first_non_empty_string(item.get("cstr")),
                _first_non_empty_string(item.get("title"), item.get("name")),
                tuple(_extract_dataset_connector_ids(item)),
            )
            for item in page_items
        )
        # Protect against an upstream service repeatedly returning page 1.
        if page_signature in seen_pages:
            break
        seen_pages.add(page_signature)
        all_items.extend(page_items)

        if len(page_items) < page_size:
            break
        page_num += 1

    return all_items


def _fetch_dataset_file_urls(cstr: str) -> list[dict[str, Any]]:
    base_url = str(get_settings().corpus_route.base_url or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("settings.corpus_route.base_url must not be empty")

    url = f"{base_url}/dataset.files?{urlencode({'cstr': cstr})}"
    try:
        response = requests.get(url, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(f"failed to fetch corpus dataset download urls for cstr={cstr}: {exc}") from exc

    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"download urls response must be a json object for cstr={cstr}")
    if int(payload.get("code", 0) or 0) != 200:
        raise ValueError(f"download urls request failed for cstr={cstr}: {payload.get('message', '')}")

    data = payload.get("data") or []
    if not isinstance(data, list):
        raise ValueError(f"download urls response data must be a list for cstr={cstr}")

    records: list[dict[str, Any]] = []
    for item in data:
        download_urls: list[Any]
        if isinstance(item, str):
            # Keep compatibility with the old response format:
            # data: ["https://.../file.jsonl"].
            download_urls = [item]
        elif isinstance(item, dict):
            raw_download_urls = item.get("downloadUrls") or []
            download_urls = raw_download_urls if isinstance(raw_download_urls, list) else []
            if not download_urls:
                download_url = item.get("downloadUrl") or item.get("url")
                if not download_url and item.get("fileName"):
                    download_url = (
                        f"{base_url}/dataset.file.download/"
                        f"{quote(cstr, safe='')}/{quote(str(item['fileName']), safe='')}"
                    )
                download_urls = [download_url] if download_url else []
        else:
            download_urls = []

        for download_url in download_urls:
            if not isinstance(download_url, str):
                continue
            normalized = download_url.strip()
            if not normalized:
                continue
            file_name = Path(unquote(urlparse(normalized).path)).name
            if not file_name:
                continue
            records.append(
                {
                    "fileName": file_name,
                    "downloadUrl": normalized,
                }
            )
    return records


def _select_dataset_file_record(records: list[dict[str, Any]], *, file_name: str | None = None) -> dict[str, Any]:
    normalized_file_name = str(file_name or "").strip()
    if not normalized_file_name:
        return records[0]

    for record in records:
        if str(record.get("fileName", "")).strip() == normalized_file_name:
            return record

    raise ValueError(f"requested fileName not found: {normalized_file_name}")


def _download_bytes(download_url: str) -> bytes:
    try:
        response = requests.get(download_url, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(f"failed to download corpus dataset file from {download_url}: {exc}") from exc
    return response.content


def _parse_json_file(payload: bytes, *, download_url: str) -> tuple[Any, str]:
    if not payload:
        raise ValueError(f"downloaded empty corpus dataset file from {download_url}")

    direct_result = _try_parse_json_or_jsonl(payload)
    if direct_result is not None:
        return direct_result, Path(urlparse(download_url).path).name

    archive_result = _parse_json_from_archive(payload, download_url=download_url)
    if archive_result is not None:
        return archive_result

    raise ValueError(
        f"downloaded file is not valid json/jsonl and contains no readable json/jsonl member: {download_url}"
    )


def _try_parse_json_or_jsonl(payload: bytes) -> Any | None:
    try:
        text = payload.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    if not text:
        return None

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        lines: list[Any] = []
        try:
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                lines.append(json.loads(stripped))
        except json.JSONDecodeError:
            return None
        return lines or None

    return parsed


def _parse_json_from_archive(payload: bytes, *, download_url: str) -> tuple[Any, str] | None:
    archive_stream = io.BytesIO(payload)

    if zipfile.is_zipfile(archive_stream):
        with zipfile.ZipFile(archive_stream) as archive:
            members = [
                info
                for info in archive.infolist()
                if not info.is_dir() and _looks_like_json_file(info.filename)
            ]
            for member in members:
                parsed = _try_parse_json_or_jsonl(archive.read(member))
                if parsed is not None:
                    return parsed, member.filename

    archive_stream.seek(0)
    if tarfile.is_tarfile(archive_stream):
        archive_stream.seek(0)
        with tarfile.open(fileobj=archive_stream, mode="r:*") as archive:
            members = [
                member
                for member in archive.getmembers()
                if member.isfile() and _looks_like_json_file(member.name)
            ]
            for member in members:
                extracted = archive.extractfile(member)
                if extracted is None:
                    continue
                parsed = _try_parse_json_or_jsonl(extracted.read())
                if parsed is not None:
                    return parsed, member.name

    return None


def _looks_like_json_file(file_name: str) -> bool:
    suffix = Path(file_name).suffix.lower()
    return suffix in {".json", ".jsonl", ".ndjson"}


def _normalize_dataset_filters(filters: dict[str, Any] | None) -> dict[str, Any]:
    if not filters:
        return {}

    normalized: dict[str, Any] = {}
    for key, value in filters.items():
        if value is None:
            continue
        if isinstance(value, str):
            text = value.strip()
            if text:
                normalized[key] = text
            continue
        if hasattr(value, "isoformat"):
            normalized[key] = value.isoformat()
            continue
        normalized[key] = value
    return normalized


def _normalize_query_params(params: dict[str, Any] | None) -> dict[str, Any] | None:
    if not params:
        return None

    normalized: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, str):
            text = value.strip()
            if text:
                normalized[key] = text
            continue
        normalized[key] = value
    return normalized or None


def _normalize_json_body(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not payload:
        return {}

    normalized: dict[str, Any] = {}
    for key, value in payload.items():
        if value is None:
            continue
        if isinstance(value, str):
            normalized[key] = value.strip()
            continue
        normalized[key] = value
    return normalized


def _fetch_connector_page(
    *,
    page_num: int,
    page_size: int,
    keyword: str | None = None,
) -> dict[str, Any]:
    base_url = str(get_settings().corpus_route.base_url or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("settings.corpus_route.base_url must not be empty")

    url = f"{base_url}/dataset.connector.page"
    try:
        response = requests.get(
            url,
            params=_normalize_query_params(
                {
                    "pageNum": page_num,
                    "pageSize": page_size,
                    "keyword": keyword,
                }
            ),
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(
            f"failed to fetch connector page for pageNum={page_num}, pageSize={page_size}: {exc}"
        ) from exc

    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("connector page response must be a json object")
    if int(payload.get("code", 0) or 0) != 200:
        raise ValueError(f"connector page request failed: {payload.get('message', '')}")
    return payload


def _extract_connector_page_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return _extract_page_items(payload, entity_name="connector")


def _filter_connector_items(
    items: list[dict[str, Any]],
    *,
    keyword: str | None,
) -> list[dict[str, Any]]:
    normalized_keyword = str(keyword or "").strip().lower()
    if not normalized_keyword:
        return items

    matched_items: list[dict[str, Any]] = []
    for item in items:
        searchable_text = " ".join(
            str(item.get(field, "") or "")
            for field in (
                "connectorId",
                "name",
                "connectorName",
                "organization",
                "organizationName",
                "description",
                "remark",
            )
        ).lower()
        if normalized_keyword in searchable_text:
            matched_items.append(item)
    return matched_items


def _normalize_connector_detail(source: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(source, dict):
        raise ValueError("connector detail must be a json object")

    connector_id = _first_non_empty_string(
        source.get("connectorId"),
    )
    connector_name = _first_non_empty_string(
        source.get("name"),
        source.get("connectorName"),
    )
    raw_status = source.get("status")
    enabled = _normalize_connector_enabled(source)
    service_url = _first_non_empty_string(
        source.get("serviceUrl"),
        source.get("serverUrl"),
        preserve_controls=True,
    )
    protocol = _first_non_empty_string(
        source.get("protocol"),
    )
    institution = _first_non_empty_string(
        _extract_nested_text(source, "institution"),
        _extract_nested_text(source, "institutionName"),
        _extract_nested_text(source, "organization"),
        _extract_nested_text(source, "organizationName"),
        _extract_nested_text(source, "orgName"),
        _extract_nested_text(source, "companyName"),
        _extract_nested_text(source, "fromName"),
    )
    host = _first_non_empty_string(
        source.get("host"),
        source.get("ip"),
        preserve_controls=True,
    )
    remote_grpc_target = _first_non_empty_string(
        source.get("remoteGrpcTarget"),
        source.get("grpcTarget"),
    )
    grpc_port = "" if source.get("grpcPort") is None else str(source["grpcPort"]).strip(" ")
    sync = _first_non_empty_string(
        source.get("sync"),
        source.get("syncAt"),
        source.get("lastSyncAt"),
        source.get("updateAt"),
        source.get("updatedAt"),
        source.get("pushAt"),
    )
    recommended = _normalize_bool(source.get("recommended"), default=False)

    return {
        "connectorId": connector_id,
        "name": connector_name,
        "enabled": enabled,
        "status": raw_status,
        "serviceUrl": service_url,
        "protocol": protocol,
        "institution": institution,
        "host": host,
        "remoteGrpcTarget": remote_grpc_target,
        "grpcPort": grpc_port,
        "sync": sync,
        "recommended": recommended,
        "raw": source,
    }


def _normalize_dataset_detail(source: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(source, dict):
        raise ValueError("dataset detail must be a json object")

    connectors = _extract_dataset_connectors(source)
    primary_connector = connectors[0] if connectors else {"connectorId": "", "fromName": ""}
    return {
        "id": _first_non_empty_string(source.get("id")),
        "cstr": _first_non_empty_string(source.get("cstr")),
        "title": _first_non_empty_string(source.get("title"), source.get("name")),
        "connectorId": _first_non_empty_string(source.get("connectorId"), primary_connector.get("connectorId")),
        "fromName": _first_non_empty_string(source.get("fromName"), primary_connector.get("fromName")),
        "source": _first_non_empty_string(source.get("source")),
        "connectors": connectors,
        "replicaCount": len(connectors),
        "raw": source,
    }


def _extract_dataset_connector_ids(source: dict[str, Any]) -> list[str]:
    return [
        connector_id
        for connector in _extract_dataset_connectors(source)
        if (connector_id := str(connector.get("connectorId", "") or "").strip())
    ]


def _extract_dataset_connector_names(source: dict[str, Any]) -> list[str]:
    return [
        connector_name
        for connector in _extract_dataset_connectors(source)
        if (connector_name := str(connector.get("name", "") or "").strip())
    ]


def _extract_dataset_connectors(source: dict[str, Any]) -> list[dict[str, str]]:
    connectors: list[dict[str, str]] = []

    def append_connector(candidate: Any) -> None:
        normalized = _normalize_dataset_connector_entry(candidate)
        if not _dataset_connector_ref_has_value(normalized):
            return
        for index, existing in enumerate(connectors):
            if _dataset_connector_refs_match(existing, normalized):
                connectors[index] = _merge_dataset_connector_ref(existing, normalized)
                return
        connectors.append(normalized)

    for key in ("fromList", "connectors", "connectorList", "replicas", "datasetCopies", "copies"):
        value = source.get(key)
        if isinstance(value, list):
            for item in value:
                append_connector(item)

    append_connector(
        {
            "connectorId": source.get("connectorId"),
            "from": source.get("from"),
            "sourceId": source.get("sourceId"),
            "fromName": source.get("fromName"),
            "source": source.get("source"),
            "connector": source.get("connector"),
        }
    )
    return connectors


def _normalize_dataset_connector_entry(source: Any) -> dict[str, str]:
    if isinstance(source, str):
        return {
            "connectorId": source.strip(),
            "fromName": "",
            "name": source.strip(),
            "_untyped": True,
        }
    if not isinstance(source, dict):
        return {"connectorId": "", "fromName": "", "name": ""}

    nested_connector = source.get("connector")
    connector_id = _first_non_empty_string(
        source.get("connectorId"),
        source.get("from"),
        source.get("sourceId"),
        nested_connector.get("connectorId") if isinstance(nested_connector, dict) else "",
    )
    from_name = _first_non_empty_string(
        source.get("fromName"),
        source.get("name"),
        source.get("connectorName"),
        nested_connector.get("fromName") if isinstance(nested_connector, dict) else "",
        nested_connector.get("name") if isinstance(nested_connector, dict) else "",
    )
    connector_name = _first_non_empty_string(
        source.get("source"),
        source.get("name"),
        source.get("connectorName"),
        nested_connector.get("name") if isinstance(nested_connector, dict) else "",
        from_name,
    )
    return {
        "connectorId": connector_id,
        "fromName": from_name,
        "name": connector_name,
    }


def _find_dataset_connector(
    reference: dict[str, Any], connector_lookup: dict[Any, dict[str, Any]],
) -> dict[str, Any] | None:
    """IDs are exact; an untyped string may also denote one unique name."""
    candidates = [
        {**entry["connector"], "resource": entry.get("resource")}
        if "connector" in entry else entry
        for entry in connector_lookup.values()
    ]
    identifier = str(reference.get("connectorId", "") or "").strip()
    if identifier:
        matches = [entry for entry in candidates if entry.get("connectorId") == identifier]
        if len(matches) == 1:
            return matches[0]
        if matches or not reference.get("_untyped"):
            return None
    name = _normalize_lookup_key(reference.get("name"))
    matches = [entry for entry in candidates if name and _normalize_lookup_key(entry.get("name")) == name]
    return matches[0] if len(matches) == 1 else None


def _resolve_dataset_connectors(
    connectors: list[dict[str, str]],
    connector_lookup: dict[str, dict[str, Any]],
) -> list[dict[str, str]]:
    resolved: list[dict[str, str]] = []
    for connector_ref in connectors:
        connector = _find_dataset_connector(connector_ref, connector_lookup)
        connector_id = _first_non_empty_string(
            connector.get("connectorId") if connector else "",
            connector_ref.get("connectorId"),
        )
        connector_name = _first_non_empty_string(
            _extract_nested_text(connector, "name") if connector else "",
            _extract_nested_text(connector, "connectorName") if connector else "",
            connector_ref.get("name"),
            connector_ref.get("fromName"),
        )

        connector_organization = _extract_connector_organization(connector)
        enabled = _is_connector_enabled(connector) if connector is not None else False
        resolved_connector = {
            "connectorId": connector_id,
            "fromName": _first_non_empty_string(connector_ref.get("fromName"), connector_name),
            "connectorOrganization": connector_organization,
            "name": connector_name,
            "status": "可用" if enabled else "不可用",
            "sync": _first_non_empty_string(connector.get("sync")) if connector else "",
            "recommended": False,
        }
        resource = connector.get("resource") if connector else None
        latency_ms = resource.get("latency_ms") if isinstance(resource, dict) else None
        if latency_ms is not None:
            resolved_connector["latency_ms"] = latency_ms
        if not any(_dataset_connector_refs_match(existing, resolved_connector) for existing in resolved):
            resolved.append(resolved_connector)
    return resolved


def _merge_dataset_connectors(
    left: list[dict[str, str]],
    right: list[dict[str, str]],
) -> list[dict[str, str]]:
    merged: list[dict[str, str]] = []
    for connector in [*left, *right]:
        normalized = {
            "connectorId": str(connector.get("connectorId", "") or "").strip(),
            "fromName": str(connector.get("fromName", "") or "").strip(),
            "name": str(connector.get("name", "") or "").strip(),
        }
        if connector.get("_untyped"):
            normalized["_untyped"] = True
        if not _dataset_connector_ref_has_value(normalized):
            continue
        for index, existing in enumerate(merged):
            if _dataset_connector_refs_match(existing, normalized):
                merged[index] = _merge_dataset_connector_ref(existing, normalized)
                break
        else:
            merged.append(normalized)
    return merged


def _normalize_bool(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    return default


def _fetch_remote_resource(remote_grpc_target: str) -> dict[str, Any]:
    client = create_remote_execution_client(remote_grpc_target)
    started_at = time.perf_counter()
    try:
        resource = client.get_server_resource()
    finally:
        client.close()
    latency_ms = round((time.perf_counter() - started_at) * 1000, 3)
    return {
        "cpu_cores": float(resource.cpu_cores),
        "memory_gb": float(resource.memory_gb),
        "free_disk_gb": float(resource.free_disk_gb),
        "hostname": str(resource.hostname),
        "latency_ms": latency_ms,
    }


def _resolve_remote_resource(connector: dict[str, Any], *, grpc_port: int) -> tuple[str, dict[str, Any]]:
    try:
        remote_grpc_target = _build_remote_grpc_target(connector, grpc_port=grpc_port)
    except ValueError:
        return "", _empty_remote_resource()

    try:
        resource = _fetch_remote_resource(remote_grpc_target)
    except Exception:
        return remote_grpc_target, _empty_remote_resource()

    return remote_grpc_target, resource


def _empty_remote_resource() -> dict[str, Any]:
    return {
        "cpu_cores": None,
        "memory_gb": None,
        "free_disk_gb": None,
        "hostname": None,
        "latency_ms": None,
    }


def _fetch_connector_details_by_connector_id(connector_ids: set[str]) -> dict[str, dict[str, Any]]:
    remaining_ids = {str(connector_id).strip() for connector_id in connector_ids if str(connector_id).strip()}
    if not remaining_ids:
        return {}

    lookup: dict[str, dict[str, Any]] = {}
    page_num = 1
    page_size = 100

    while remaining_ids:
        payload = _fetch_connector_page(page_num=page_num, page_size=page_size)
        items = _extract_connector_page_items(payload)
        for item in items:
            connector = _normalize_connector_detail(item)
            connector_id = connector.get("connectorId", "")
            if connector_id and connector_id in remaining_ids:
                lookup[connector_id] = connector
                remaining_ids.remove(connector_id)

        if len(items) < page_size:
            break
        page_num += 1

    return lookup


def _fetch_all_connector_details() -> dict[Any, dict[str, Any]]:
    """Keep canonical IDs and ID-less rows so names cannot hide ambiguity."""
    lookup: dict[Any, dict[str, Any]] = {}
    page_num = 1
    page_size = 100

    while True:
        payload = _fetch_connector_page(page_num=page_num, page_size=page_size)
        items = _extract_connector_page_items(payload)
        for index, item in enumerate(items):
            connector = _normalize_connector_detail(item)
            key = connector.get("connectorId") or (page_num, index)
            lookup[key] = connector

        if len(items) < page_size:
            break
        page_num += 1

    return lookup


def _apply_enabled_connector_sources(
    filters: dict[str, Any] | None,
    *,
    connector_snapshot: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Restrict sources only when the refreshed snapshot has disabled nodes.

    ``None`` signals a known-empty result, avoiding a dataset-page request whose
    empty ``sources`` value might otherwise be interpreted as no filter.
    """
    normalized_filters = dict(filters or {})
    if all(_is_connector_enabled(connector) for connector in connector_snapshot.values()):
        return normalized_filters

    enabled_names = {
        str(connector.get("name", "") or "").strip()
        for connector in connector_snapshot.values()
        if _is_connector_enabled(connector) and str(connector.get("name", "") or "").strip()
    }
    requested_sources = normalized_filters.get("sources")
    if requested_sources is None:
        selected_sources = enabled_names
    elif isinstance(requested_sources, (list, tuple, set)):
        selected_sources = {
            str(source).strip()
            for source in requested_sources
            if str(source).strip() in enabled_names
        }
    else:
        selected_sources = {
            str(requested_sources).strip()
        } & enabled_names

    if not selected_sources:
        return None
    normalized_filters["sources"] = sorted(selected_sources)
    return normalized_filters


def _normalize_dataset_source_filter(filters: dict[str, Any] | None) -> dict[str, Any]:
    """Use the multi-value ``sources`` filter for legacy single ``source`` input."""
    normalized_filters = dict(filters or {})
    sources = normalized_filters.pop("sources", None)
    source = str(normalized_filters.pop("source", "") or "").strip()

    if isinstance(sources, (list, tuple, set)):
        normalized_sources = [str(item).strip() for item in sources if str(item).strip()]
        if normalized_sources:
            normalized_filters["sources"] = normalized_sources
        return normalized_filters

    if sources is not None and str(sources).strip():
        normalized_filters["sources"] = [str(sources).strip()]
        return normalized_filters

    if source:
        normalized_filters["sources"] = [source]
    return normalized_filters


def _add_connector_resources(
    connector_snapshot: dict[Any, dict[str, Any]],
    *,
    connector_refs: list[dict[str, Any]],
) -> dict[Any, dict[str, Any]]:
    """Enrich the flat complete snapshot without another connector query."""
    lookup = dict(connector_snapshot)
    selected = {id(connector) for reference in connector_refs
        if (connector := _find_dataset_connector(reference, connector_snapshot)) is not None}
    for key, connector in connector_snapshot.items():
        if id(connector) not in selected:
            continue
        remote_grpc_target, resource = _resolve_remote_resource(
            connector,
            grpc_port=DEFAULT_REMOTE_GRPC_PORT,
        )
        lookup[key] = {
            **connector,
            "remote_grpc_target": remote_grpc_target,
            "resource": resource,
        }
    return lookup


def _empty_dataset_page(*, page_num: int, page_size: int, total: int) -> dict[str, Any]:
    return {
        "items": [],
        "pagination": {
            "pageNum": page_num,
            "pageSize": page_size,
            "total": total,
        },
    }


def _fetch_connector_details_with_resources_by_connector_id(
    connector_ids: set[str],
) -> dict[str, dict[str, Any]]:
    lookup = _fetch_connector_details_by_connector_id(connector_ids)
    for connector_id, connector in lookup.items():
        remote_grpc_target, resource = _resolve_remote_resource(
            connector,
            grpc_port=DEFAULT_REMOTE_GRPC_PORT,
        )
        lookup[connector_id] = {
            **connector,
            "remote_grpc_target": remote_grpc_target,
            "resource": resource,
        }
    return lookup


def _fetch_connector_details_by_name(connector_names: set[str]) -> dict[str, dict[str, Any]]:
    if not connector_names:
        return {}
    snapshot = _fetch_all_connector_details()
    return {_normalize_lookup_key(name): connector for name in connector_names
        if (connector := _find_dataset_connector({"name": name}, snapshot)) is not None}


def _fetch_connector_details_with_resources_by_name(
    connector_names: set[str],
) -> dict[str, dict[str, Any]]:
    lookup = _fetch_connector_details_by_name(connector_names)
    for connector_name, connector in lookup.items():
        remote_grpc_target, resource = _resolve_remote_resource(
            connector,
            grpc_port=DEFAULT_REMOTE_GRPC_PORT,
        )
        lookup[connector_name] = {
            **connector,
            "remote_grpc_target": remote_grpc_target,
            "resource": resource,
        }
    return lookup


def _mark_recommended_connector_items(items: list[dict[str, Any]]) -> None:
    resource_items = [
        item
        for item in items
        if _resource_is_available(item.get("resource"))
        and _is_connector_enabled(item.get("connector", {}))
    ]
    if not resource_items:
        return
    recommended_item = max(
        resource_items,
        key=lambda item: _resource_sort_key(item["resource"]),
    )
    recommended_id = str(
        recommended_item.get("connector", {}).get("connectorId", "") or ""
    ).strip()
    for item in items:
        connector = item.get("connector")
        if isinstance(connector, dict):
            connector["recommended"] = (
                str(connector.get("connectorId", "") or "").strip() == recommended_id
            )


def _mark_recommended_connectors(connectors: list[dict[str, Any]]) -> None:
    for connector in connectors:
        connector["recommended"] = False

    connectors_with_latency = [
        connector
        for connector in connectors
        if connector.get("latency_ms") is not None
    ]
    if not connectors_with_latency:
        return

    recommended_connector = min(
        connectors_with_latency,
        key=lambda item: (
            float(item.get("latency_ms") or 0.0),
            str(item.get("connectorId", "") or "").strip(),
            str(item.get("name", "") or "").strip(),
        ),
    )
    recommended_id = str(recommended_connector.get("connectorId", "") or "").strip()
    recommended_name = str(recommended_connector.get("name", "") or "").strip()
    for connector in connectors:
        connector_id = str(connector.get("connectorId", "") or "").strip()
        connector_name = str(connector.get("name", "") or "").strip()
        connector["recommended"] = bool(
            (recommended_id and connector_id == recommended_id)
            or (recommended_name and connector_name == recommended_name)
        )


def _resource_is_available(resource: Any) -> bool:
    return (
        isinstance(resource, dict)
        and resource.get("cpu_cores") is not None
        and resource.get("memory_gb") is not None
        and resource.get("free_disk_gb") is not None
    )


def _resource_sort_key(resource: dict[str, Any]) -> tuple[float, float, float]:
    return (
        float(resource.get("cpu_cores") or 0.0),
        float(resource.get("memory_gb") or 0.0),
        float(resource.get("free_disk_gb") or 0.0),
    )


def _extract_connector_institution(connector: dict[str, Any] | None) -> str:
    return _extract_connector_organization(connector)


def _is_connector_enabled(connector: dict[str, Any]) -> bool:
    status = connector.get("status")
    if status is not None:
        return _normalize_bool(status, default=False)
    enabled = connector.get("enabled")
    if isinstance(enabled, bool):
        return enabled
    if isinstance(enabled, str):
        return enabled.strip().lower() not in {"false", "0", "no", "off"}
    if isinstance(enabled, (int, float)):
        return enabled != 0
    return True


def _normalize_connector_enabled(source: dict[str, Any]) -> Any:
    if not isinstance(source, dict):
        return None
    if source.get("status") is not None:
        return _normalize_bool(source.get("status"), default=False)
    return source.get("enabled")


def _extract_connector_organization(connector: dict[str, Any] | None) -> str:
    if not connector:
        return ""
    return _first_non_empty_string(
        _extract_nested_text(connector, "organization"),
        _extract_nested_text(connector, "organizationName"),
        _extract_nested_text(connector, "institution"),
        _extract_nested_text(connector, "institutionName"),
        _extract_nested_text(connector, "orgName"),
        _extract_nested_text(connector, "companyName"),
    )


def _normalize_lookup_key(value: Any) -> str:
    return str(value or "").strip().lower()


def _dataset_connector_ref_has_value(connector: dict[str, str]) -> bool:
    return bool(
        str(connector.get("connectorId", "") or "").strip()
        or str(connector.get("name", "") or "").strip()
    )


def _dataset_connector_refs_match(left: dict[str, str], right: dict[str, str]) -> bool:
    left_id = str(left.get("connectorId", "") or "").strip()
    right_id = str(right.get("connectorId", "") or "").strip()
    if left_id or right_id:
        return bool(left_id and right_id and left_id == right_id)

    left_name = _normalize_lookup_key(left.get("name"))
    right_name = _normalize_lookup_key(right.get("name"))
    return bool(left_name and right_name and left_name == right_name)


def _merge_dataset_connector_ref(left: dict[str, str], right: dict[str, str]) -> dict[str, str]:
    merged = {
        "connectorId": _first_non_empty_string(left.get("connectorId"), right.get("connectorId")),
        "fromName": _first_non_empty_string(left.get("fromName"), right.get("fromName")),
        "name": _first_non_empty_string(left.get("name"), right.get("name")),
    }
    if left.get("_untyped") and right.get("_untyped"):
        merged["_untyped"] = True
    return merged


def _extract_nested_text(source: dict[str, Any], key: str) -> str:
    if not isinstance(source, dict) or not key:
        return ""

    direct_value = source.get(key)
    if isinstance(direct_value, str):
        text = direct_value.strip()
        if text:
            return text
    elif direct_value is not None and not isinstance(direct_value, (dict, list)):
        text = str(direct_value).strip()
        if text:
            return text

    for value in source.values():
        if isinstance(value, dict):
            nested = _extract_nested_text(value, key)
            if nested:
                return nested
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    nested = _extract_nested_text(item, key)
                    if nested:
                        return nested
    return ""


def _format_resource_display(resource: dict[str, Any]) -> dict[str, Any]:
    cpu_cores = resource.get("cpu_cores")
    memory_gb = resource.get("memory_gb")
    free_disk_gb = resource.get("free_disk_gb")
    hostname = resource.get("hostname")
    if cpu_cores is None and memory_gb is None and free_disk_gb is None and hostname is None:
        return {
            "hostname": None,
            "cpu": None,
            "memory": None,
            "free_disk": None,
            "summary": "",
        }

    resolved_cpu_cores = float(cpu_cores or 0.0)
    resolved_memory_gb = float(memory_gb or 0.0)
    resolved_free_disk_gb = float(free_disk_gb or 0.0)
    resolved_hostname = str(hostname or "").strip()
    return {
        "hostname": resolved_hostname,
        "cpu": f"{resolved_cpu_cores:g} 核",
        "memory": f"{resolved_memory_gb:.2f} GB",
        "free_disk": f"{resolved_free_disk_gb:.2f} GB",
        "summary": (
            f"{resolved_hostname or 'unknown'} · CPU {resolved_cpu_cores:g} 核 · "
            f"内存 {resolved_memory_gb:.2f} GB · 剩余磁盘 {resolved_free_disk_gb:.2f} GB"
        ),
    }


def _build_remote_grpc_target(connector: dict[str, Any], *, grpc_port: int) -> str:
    explicit_target = str(connector.get("remoteGrpcTarget", "") or "").strip()
    if explicit_target:
        return explicit_target

    host = str(connector.get("host", "") or "")
    if not host:
        service_url = str(connector.get("serviceUrl", "") or "")
        host = _extract_host(service_url)
    if not host:
        connector_id = str(connector.get("connectorId", "") or "").strip()
        raise ValueError(
            f"connector detail for connectorId={connector_id or '<unknown>'} does not contain host/serviceUrl/remoteGrpcTarget"
        )

    host = _normalize_remote_host(host)
    raw_grpc_port = connector.get("grpcPort")
    port_missing = raw_grpc_port is None or isinstance(raw_grpc_port, str) and not raw_grpc_port.strip(" ")
    resolved_port = _validate_remote_port(grpc_port if port_missing else raw_grpc_port)
    return f"{'[' + host + ']' if ':' in host else host}:{resolved_port}"


def _validate_remote_port(value: Any) -> int:
    if isinstance(value, str) and any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("remote port contains control characters")
    if (type(value) is not int and not (isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()))):
        raise ValueError("remote port must be an integer")
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError("remote port must be between 1 and 65535")
    return port


def _normalize_remote_host(value: str) -> str:
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("remote host contains control characters")
    host = value.strip()
    if not host or any(char.isspace() for char in host):
        raise ValueError("remote host is empty or contains whitespace")
    if host.startswith("[") or host.endswith("]"):
        if not (host.startswith("[") and host.endswith("]")):
            raise ValueError("invalid bracketed remote host")
        return str(ipaddress.IPv6Address(host[1:-1]))
    if ":" in host:
        return str(ipaddress.IPv6Address(host))
    if "." in host and re.fullmatch(r"[0-9.]+", host):
        return str(ipaddress.IPv4Address(host))
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("invalid remote hostname") from exc
    labels = host[:-1].split(".") if host.endswith(".") else host.split(".")
    if len(host.rstrip(".")) > 253 or any(
            not re.fullmatch(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?", label)
            for label in labels):
        raise ValueError("invalid remote hostname")
    return host


def _extract_host(service_url: str) -> str:
    if any(ord(char) < 32 or ord(char) == 127 for char in service_url):
        raise ValueError("service URL contains control characters")
    normalized = str(service_url or "").strip()
    if not normalized:
        return ""
    if any(char.isspace() for char in normalized):
        raise ValueError("service URL contains whitespace")
    if ("://" not in normalized and not normalized.startswith("[")
            and normalized.count(":") > 1 and "/" not in normalized):
        return _normalize_remote_host(normalized)
    if "://" not in normalized:
        normalized = f"http://{normalized}"
    parsed = urlparse(normalized)
    authority = parsed.netloc.rsplit("@", 1)[-1]
    if authority.startswith("[") and authority.partition("]")[2] and not authority.partition("]")[2].startswith(":"):
        raise ValueError("invalid bracketed service authority")
    if parsed.port is not None:
        _validate_remote_port(parsed.port)
    elif parsed.netloc.endswith(":"):
        raise ValueError("service URL has an empty port")
    return _normalize_remote_host(str(parsed.hostname or ""))


def _extract_page_items(payload: dict[str, Any], *, entity_name: str) -> list[dict[str, Any]]:
    data = payload.get("data")
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("content", "records", "list", "items", "rows", "data"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    raise ValueError(f"{entity_name} page response data does not contain a {entity_name} list")


def _extract_pagination(
    payload: dict[str, Any],
    *,
    page_num: int,
    page_size: int,
    item_count: int,
) -> dict[str, int]:
    # Different corpus service versions place pagination beside `data`, inside
    # a paged `data` object, or inside a `pagination` object.
    candidates: list[dict[str, Any]] = []
    for key in ("pagination", "page", "data"):
        value = payload.get(key)
        if isinstance(value, dict):
            candidates.append(value)
    candidates.append(payload)

    raw_total: Any = None
    raw_page_num: Any = None
    raw_page_size: Any = None
    for candidate in candidates:
        if raw_total is None:
            for key in ("total", "count", "totalCount", "totalElements"):
                if candidate.get(key) is not None:
                    raw_total = candidate.get(key)
                    break
        if raw_page_num is None:
            for key in ("pageNum", "page", "current", "currentPage"):
                if candidate.get(key) is not None:
                    raw_page_num = candidate.get(key)
                    break
        if raw_page_size is None:
            for key in ("pageSize", "size", "limit", "perPage"):
                if candidate.get(key) is not None:
                    raw_page_size = candidate.get(key)
                    break

    total = _safe_positive_int(raw_total, default=item_count, allow_zero=True)
    resolved_page_num = _safe_positive_int(raw_page_num, default=page_num)
    resolved_page_size = _safe_positive_int(raw_page_size, default=page_size)

    return {
        "pageNum": resolved_page_num,
        "pageSize": resolved_page_size,
        "total": total,
    }


def _safe_positive_int(value: Any, *, default: int, allow_zero: bool = False) -> int:
    try:
        resolved = int(value)
    except (TypeError, ValueError):
        return default
    if allow_zero and resolved == 0:
        return 0
    if resolved <= 0:
        return default
    return resolved


def _first_non_empty_string(*values: Any, preserve_controls: bool = False) -> str:
    for value in values:
        text = str(value or "").strip(" " if preserve_controls else None)
        if text:
            return text
    return ""


def _normalize_required_text(value: Any, *, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field_name} is required")
    return text


# File-producing MCP services. References are portable across MCP/QA processes;
# only storage primitives, not an agent runtime or conversation state, are shared.
_PUBCHEM_ROOT = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
_ENTREZ_ROOT = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
# PUG property name: (Entrez index, value type, units). Schema and execution use
# the same catalogue; molecular formula is an output, not a numeric predicate.
PUBCHEM_PROPERTIES = {
    "MolecularFormula": (None, str, None),
    "MolecularWeight": ("MW", float, "g/mol"),
    "XLogP": ("LOGP", float, "dimensionless"),
    "TPSA": ("TPSA", float, "angstrom^2"),
    "Complexity": ("CPLX", float, "dimensionless"),
    "Charge": ("TFC", int, "elementary charge"),
}
CompoundProperty = Literal[tuple(PUBCHEM_PROPERTIES)]
CompoundFilterField = Literal[tuple(name for name, spec in PUBCHEM_PROPERTIES.items() if spec[0])]
CompoundSearchType = Literal["similarity", "substructure", "superstructure", "property"]
_COMPOUND_FIELDS = ("CID", "SMILES", "MolecularWeight", "XLogP")
_FILTER_FIELDS = frozenset(name for name, spec in PUBCHEM_PROPERTIES.items() if spec[0])
_CANDIDATE_LIMIT = 20000
_RESULT_BYTES = 64 * 1024 * 1024


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_canonical(canonical_numbers(value)).encode()).hexdigest()


def _signature(secret, domain, value):
    return hmac.new(str(secret).encode(), (domain+"\n"+_canonical(value)).encode(), "sha256").hexdigest()


def _check_execution(metadata, arguments, secret):
    context = dict(metadata or {})
    signature = context.pop("signature", "")
    if (not secret or not hmac.compare_digest(str(signature), _signature(secret, "qa-execution-v1", context))
            or context.get("arguments") != _digest(arguments)
            or not isinstance(context.get("user"), str) or not context["user"]
            or not isinstance(context.get("request_id"), str) or not context["request_id"]
            or type(context.get("deadline")) not in {int, float}
            or not time.time() < context["deadline"] <= time.time()+600):
        raise ValueError("需要有效的调用方执行凭据")
    return context


def _checkpoint(deadline):
    # anyio workers can observe cancellation between HTTP batches and before
    # publishing a completed file. Direct service callers have no cancel scope.
    import anyio
    try:
        anyio.from_thread.check_cancelled()
    except RuntimeError:
        pass
    if time.time() >= deadline:
        raise TimeoutError("本次数据获取时间预算已用完")


@contextmanager
def _file_execution_lock(path, deadline):
    """Per-operation cross-process lock; independent requests do not block each other."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        while True:
            _checkpoint(deadline)
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (BlockingIOError, OSError):
                time.sleep(0.1)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class _ResultFiles:
    """Owned local resource handles and committed result manifests."""
    def __init__(self, metadata, arguments):
        self.config = StorageConfig.load()
        self.secret = self.config.secret
        self.context = _check_execution(metadata, arguments, self.secret)
        self.owner = hashlib.sha256(self.context["user"].encode()).hexdigest()
        self.root = self.config.root / ".execution"
        self.storage = LocalArtifactStore(self.config, self.owner)
        self.storage.prepare()
        with storage_operation():
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def token(self, key):
        # Retain the existing local handle format so saved references stay valid.
        body = {"owner": self.owner, "key": key, "backend": "local"}
        return "v2."+sign_token(self.secret, "qa-resource-v2", body)

    def resolve(self, token):
        try:
            version, signed = token.split(".", 1)
            if version != "v2":
                raise ValueError()
            body = verify_token(self.secret, "qa-resource-v2", signed)
            if set(body) != {"owner", "key", "backend"} or body["backend"] != "local":
                raise ValueError()
            check_identity(body.get("owner"), body.get("key"))
            if body["owner"] != self.owner:
                raise ValueError()
            return body["key"]
        except (ValueError, TypeError, KeyError, UnicodeError, AttributeError) as exc:
            raise ValueError("请选择当前用户已经取得的有效结果文件") from exc

    def previous(self, key):
        with storage_operation():
            value = self.storage.read_json(key)
            if value and value.get("resource"):
                resource = value["resource"]
                if resource.get("format") not in {"csv", "jsonl"} or self.storage.stat_size(key, resource["format"]) != resource["size_bytes"]:
                    raise ArtifactStorageError("已保存的结果文件需要重新核实")
                resource["downloadUrl"] = self.storage.url(key, resource)
                value["downloadUrl"] = resource["downloadUrl"]
            return value

    def save(self, key, path, value, fields, count, fmt, name):
        _checkpoint(self.context["deadline"])
        checksum = hashlib.sha256()
        with path.open("rb") as data:
            for chunk in iter(lambda: data.read(1024 * 1024), b""):
                checksum.update(chunk)
        size = path.stat().st_size
        if size > _RESULT_BYTES:
            raise ValueError("结果超过本次文件大小预算")
        self.storage.put_file(key, path, fmt)
        if self.storage.stat_size(key, fmt) != size:
            raise ArtifactStorageError("结果文件尚未完整保存")
        result = {**value, "record_count": count, "resource": {"source_ref": self.token(key),
            "name": name, "format": fmt, "fields": list(fields), "record_count": count,
            "size_bytes": size, "sha256": checksum.hexdigest()}}
        return self.save_outcome(key, result)

    def save_outcome(self, key, result):
        body = _canonical(result).encode()
        self.storage.put_json(key, body)
        return self.previous(key)

    def rows(self, source_ref, depth=0):
        if depth > 8:
            raise ValueError("结果文件的来源链超出支持范围")
        key = self.resolve(source_ref)
        result = self.previous(key)
        if not result or not result.get("resource"):
            raise ArtifactStorageError("所选结果文件当前不可用")
        resource = result["resource"]
        with storage_operation():
            raw = self.storage.read_bytes(key, resource["format"], _RESULT_BYTES)
        if len(raw) > _RESULT_BYTES or hashlib.sha256(raw).hexdigest() != resource["sha256"]:
            raise ArtifactStorageError("所选文件与已保存版本不一致")
        text = raw.decode("utf-8-sig")
        if resource["format"] == "csv" and result.get("parent_source_ref"):
            _, rows = self.rows(result["parent_source_ref"], depth+1)
        else:
            rows = [json.loads(line) for line in text.splitlines() if line.strip()] if resource["format"] == "jsonl" else list(csv.DictReader(io.StringIO(text)))
        if len(rows) != resource["record_count"] or any(not isinstance(row, dict) for row in rows):
            raise ArtifactStorageError("所选文件的记录信息不一致")
        return result, rows


def _pubchem_slot(root, deadline, *, interval=0.25):
    # Shared by workers on this backend host, rather than one limiter per user.
    # A short SQLite transaction reserves a slot without holding it over HTTP.
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(root / "pubchem-rate.sqlite"), timeout=2)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS rate (id INTEGER PRIMARY KEY, next_at REAL NOT NULL)")
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT next_at FROM rate WHERE id=1").fetchone()
        slot = max(time.time(), row[0] if row else 0)
        if slot >= deadline:
            raise TimeoutError("本次请求等待时间已达到预算")
        conn.execute("INSERT OR REPLACE INTO rate VALUES (1, ?)", (slot+interval,))
    while time.time() < slot:
        _checkpoint(deadline)
        time.sleep(min(0.1, max(0, slot-time.time())))


def _pubchem_request(session, route, data, params, root, deadline):
    return _compound_request(session, _PUBCHEM_ROOT+route, data, params, root, deadline)


def _entrez_request(session, params, root, deadline):
    # E-utilities permits three requests/second without an API key. Its limiter
    # is shared across users/workers, independently of the PUG REST budget.
    return _compound_request(session, _ENTREZ_ROOT+"/esearch.fcgi", params, {},
        root / "entrez", deadline, interval=0.34)


def _compound_request(session, url, data, params, root, deadline, *, interval=0.25):
    for attempt in range(2):
        _checkpoint(deadline)
        _pubchem_slot(root, deadline, interval=interval)
        try:
            with session.post(url, data=data, params=params,
                    stream=True, timeout=(min(5, max(0.1, deadline-time.time())), min(30, max(0.1, deadline-time.time())))) as response:
                if response.status_code in {429, 502, 503, 504} and attempt == 0:
                    time.sleep(min(1, max(0, deadline-time.time())))
                    continue
                # A structured PUG NotFound is distinct from an invalid route,
                # a proxy HTML 404, and a missing property batch.
                if response.status_code != 404:
                    response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    _checkpoint(deadline)
                    body.extend(chunk)
                    if len(body) > 8 * 1024 * 1024:
                        raise ValueError("数据源响应超过单批预算")
                if any(state in response.headers.get("X-Throttling-Control", "") for state in ("Red", "Black")):
                    time.sleep(min(1, max(0, deadline-time.time())))
                value = json.loads(body)
                if not isinstance(value, dict):
                    raise ValueError("数据源响应不是有效的结果对象")
                fault = value.get("Fault")
                if (response.status_code == 404 and "/compound/fast" in url
                        and isinstance(fault, dict) and fault.get("Code") == "PUGREST.NotFound"):
                    return {"IdentifierList": {"CID": []}}
                response.raise_for_status()
                return value
        except (requests.Timeout, requests.ConnectionError):
            if attempt:
                raise
    raise RuntimeError("本次数据源暂未提供完整响应")


class CompoundQueryError(ValueError):
    """Public input guidance, separate from upstream and storage diagnostics."""
    def __init__(self, message, path):
        super().__init__(message)
        self.path = list(path)


def prepare_compound_query(search_type, smiles, smarts, similarity_threshold, filters, properties, limit):
    """Shared, side-effect-free validation and preparation for every caller."""
    if (search_type not in {"similarity", "substructure", "superstructure", "property"}
            or type(similarity_threshold) is not int or not 1 <= similarity_threshold <= 100
            or limit is not None and (type(limit) is not int or not 1 <= limit <= _CANDIDATE_LIMIT)):
        raise CompoundQueryError("请提供有效的检索模式、相似度阈值和目标数量", [])
    for name, structure in (("smiles", smiles), ("smarts", smarts)):
        if structure is not None and (not isinstance(structure, str) or not structure.strip() or len(structure) > 4000):
            raise CompoundQueryError("结构须为非空的 SMILES 或 SMARTS，长度不超过 4000", [name])
    if search_type == "property":
        valid_structure = smiles is None and smarts is None
    elif search_type == "substructure":
        valid_structure = (smiles is None) != (smarts is None)
    else:
        valid_structure = smiles is not None and smarts is None
    if not valid_structure or (search_type != "similarity" and similarity_threshold != 80):
        raise CompoundQueryError("相似/超结构使用 SMILES；子结构使用 SMILES 或 SMARTS 二选一；纯属性不传结构。相似度仅适用于相似检索", ["search_type"])
    rules = [] if filters is None else filters
    if not isinstance(rules, list) or len(rules) > 8:
        raise CompoundQueryError("属性筛选条件超出支持范围", ["filters"])
    for index, rule in enumerate(rules):
        if (not isinstance(rule, dict) or set(rule)-{"field", "minimum", "maximum"}
                or not isinstance(rule.get("field"), str)
                or rule.get("field") not in _FILTER_FIELDS
                or not any(rule.get(k) is not None for k in ("minimum", "maximum"))):
            raise CompoundQueryError("筛选须使用支持的数值属性，并至少提供 minimum 或 maximum 中的一项", ["filters", index])
        for key in ("minimum", "maximum"):
            value = rule.get(key)
            if value is not None and (type(value) not in {int, float} or not math.isfinite(value)):
                raise CompoundQueryError("属性范围须为有限数值", ["filters", index, key])
            if value is not None and PUBCHEM_PROPERTIES[rule["field"]][1] is int and int(value) != value:
                raise CompoundQueryError("整数属性的上下限须为整数", ["filters", index, key])
        if rule.get("minimum") is not None and rule.get("maximum") is not None and rule["minimum"] > rule["maximum"]:
            raise CompoundQueryError("属性下限 minimum 不能大于上限 maximum", ["filters", index])
    if search_type == "property" and not rules:
        raise CompoundQueryError("纯属性检索至少需要一个数值范围条件", ["filters"])
    # Intersect repeated predicates before sending them to the index. Never
    # silently replace or drop a contradictory user condition.
    ranges = {}
    for index, rule in enumerate(rules):
        low, high = ranges.get(rule["field"], (None, None))
        if rule.get("minimum") is not None:
            low = max(low, rule["minimum"]) if low is not None else rule["minimum"]
        if rule.get("maximum") is not None:
            high = min(high, rule["maximum"]) if high is not None else rule["maximum"]
        if low is not None and high is not None and low > high:
            raise CompoundQueryError("同一属性的多个范围没有交集，请明确所需范围", ["filters", index])
        ranges[rule["field"]] = low, high
    chosen = list(_COMPOUND_FIELDS[2:]) if properties is None else properties
    if not isinstance(chosen, list) or len(chosen) > len(PUBCHEM_PROPERTIES) or any(
            not isinstance(field, str) or field not in PUBCHEM_PROPERTIES for field in chosen):
        raise CompoundQueryError("请选择工具定义中支持的导出属性", ["properties"])
    fields = tuple(dict.fromkeys(("CID", "SMILES", *chosen)))
    fetched = tuple(dict.fromkeys((*fields[1:], *(rule["field"] for rule in rules))))
    # Entrez documents closed numeric ranges, not wildcard bounds. Push down
    # only exact ranges; one-sided predicates are checked on every fetched row.
    # Bounded scans are reported as partial, never as global absence of matches.
    terms = [f"{low}:{high}[{PUBCHEM_PROPERTIES[field][0]}]" for field, (low, high) in ranges.items()
        if low is not None and high is not None]
    return rules, fields, fetched, " AND ".join(terms) or "all[filt]"


def _compound_candidates(client, search_type, smiles, smarts, threshold, term, root, deadline, state):
    seen = set()
    if search_type != "property":
        method = {"similarity": "fastsimilarity_2d", "substructure": "fastsubstructure",
            "superstructure": "fastsuperstructure"}[search_type]
        namespace, structure = ("smarts", smarts) if smarts is not None else ("smiles", smiles)
        params = {"MaxRecords": _CANDIDATE_LIMIT}
        if search_type == "similarity":
            params["Threshold"] = threshold
        payload = _pubchem_request(client, f"/compound/{method}/{namespace}/cids/JSON",
            {namespace: structure}, params, root, deadline)
        identifiers = payload.get("IdentifierList")
        raw = identifiers.get("CID") if isinstance(identifiers, dict) else None
        if not isinstance(raw, list) or any(type(cid) is not int or cid <= 0 for cid in raw):
            raise ValueError("数据源返回的候选标识不完整")
        cids = list(dict.fromkeys(raw))[:_CANDIDATE_LIMIT]
        state.update(candidates=len(cids), duplicates=len(raw)-len(set(raw)),
            capped=len(raw) >= _CANDIDATE_LIMIT, exhausted=len(raw) < _CANDIDATE_LIMIT)
        for offset in range(0, len(cids), 200):
            yield cids[offset:offset+200]
        return
    offset, total, history = 0, None, {}
    while total is None or offset < min(total, _CANDIDATE_LIMIT):
        _checkpoint(deadline)
        size = min(200, _CANDIDATE_LIMIT-offset)
        params = {"db": "pccompound", "term": term, "retmode": "json", "usehistory": "y",
            "retstart": offset, "retmax": size, **history}
        payload = _entrez_request(client, params, root, deadline)
        page = payload.get("esearchresult")
        if not isinstance(page, dict) or page.get("ERROR") or payload.get("error"):
            raise ValueError("数据源暂未提供有效的属性检索结果")
        errors = page.get("errorlist") or {}
        if not isinstance(errors, dict) or any(errors.values()):
            raise ValueError("数据源暂未提供有效的属性检索结果")
        raw, count = page.get("idlist"), page.get("count")
        if (not isinstance(raw, list) or any(not isinstance(cid, str) or not cid.isdecimal() or int(cid) <= 0 for cid in raw)
                or not isinstance(count, str) or not count.isdecimal()):
            raise ValueError("数据源返回的候选标识不完整")
        if total is not None and total != int(count):
            raise ValueError("数据源返回的查询快照不一致")
        total = int(count)
        if len(raw) != min(size, total-offset):
            raise ValueError("数据源未完整返回本批候选")
        if offset+len(raw) < min(total, _CANDIDATE_LIMIT) and not history:
            if not page.get("querykey") or not page.get("webenv"):
                raise ValueError("数据源暂未提供后续分页引用")
            history = {"term": "#"+str(page["querykey"]), "WebEnv": page["webenv"]}
        batch = []
        for value in raw:
            cid = int(value)
            if cid in seen:
                state["duplicates"] += 1
            else:
                seen.add(cid)
                batch.append(cid)
        offset += len(raw)
        state.update(candidates=len(seen), source_candidates=total, capped=total > _CANDIDATE_LIMIT,
            exhausted=offset >= total)
        if batch:
            yield batch


def _compound_value(field, value):
    kind = PUBCHEM_PROPERTIES[field][1]
    if kind is str:
        return value if isinstance(value, str) and value.strip() else None
    try:
        number = float(value) if not isinstance(value, bool) else float("nan")
        if not math.isfinite(number) or kind is int and not number.is_integer():
            return None
        return kind(number)
    except (ValueError, TypeError, OverflowError):
        return None


def query_pubchem_records(smiles=None, similarity_threshold=80, filters=None, limit=None, *,
        search_type="similarity", smarts=None, properties=None, execution=None):
    """Bounded candidate discovery, batched properties, exact filters, immutable output."""
    legacy = {"smiles": smiles, "similarity_threshold": similarity_threshold, "filters": filters, "limit": limit}
    arguments = {**legacy, "search_type": search_type, "smarts": smarts, "properties": properties}
    # Old clients sign the four original parameters. Accept that signature only
    # for unchanged defaults; all new choices remain bound to the signed input.
    if (search_type == "similarity" and smarts is None and properties is None
            and isinstance(execution, dict) and execution.get("arguments") == _digest(legacy)):
        arguments = legacy
    files = _ResultFiles(execution, arguments)
    rules, fields, fetched, term = prepare_compound_query(search_type, smiles, smarts, similarity_threshold, filters, properties, limit)
    key = _digest(["pubchem-v1", files.context["request_id"], arguments])
    with _file_execution_lock(files.root / (key+".lock"), files.context["deadline"]):
        if previous := files.previous(key):
            return previous
        deadline = min(files.context["deadline"]-10, time.time()+300)
        accepted, reasons, missing = [], {}, {}
        checked, output_bytes = 0, 0
        state = {"candidates": 0, "duplicates": 0, "capped": False, "exhausted": False}
        stop, coverage = "candidates_exhausted", "complete"
        try:
            with requests.Session() as client:
                for batch in _compound_candidates(client, search_type, smiles, smarts, similarity_threshold,
                        term, files.root, deadline, state):
                    _checkpoint(deadline)
                    table = _pubchem_request(client, "/compound/cid/property/"+",".join(fetched)+"/JSON",
                        {"cid": ",".join(map(str, batch))}, {}, files.root, deadline).get("PropertyTable")
                    rows = table.get("Properties") if isinstance(table, dict) else None
                    if not isinstance(rows, list):
                        raise ValueError("数据源返回的属性信息不完整")
                    indexed = {row["CID"]: row for row in rows if isinstance(row, dict)
                        and type(row.get("CID")) is int and row["CID"] in batch}
                    for cid in batch:
                        checked += 1
                        row = indexed.get(cid)
                        reason = "missing_properties" if row is None else None
                        record = {"CID": cid, "SMILES": (row or {}).get("SMILES") or (row or {}).get("CanonicalSMILES")}
                        for field in fetched[1:]:
                            record[field] = _compound_value(field, (row or {}).get(field))
                        for rule in rules:
                            value = record[rule["field"]]
                            if reason:
                                break
                            if value is None:
                                reason = "missing_"+rule["field"]
                            elif ((rule.get("minimum") is not None and value < rule["minimum"])
                                    or (rule.get("maximum") is not None and value > rule["maximum"])):
                                reason = "outside_"+rule["field"]
                        if reason:
                            reasons[reason] = reasons.get(reason, 0)+1
                        else:
                            record = {field: record[field] for field in fields}
                            size = len(_canonical(record).encode())+1
                            if output_bytes+size > _RESULT_BYTES:
                                checked -= 1
                                stop, coverage = "output_limit", "partial"
                                break
                            output_bytes += size
                            accepted.append(record)
                            for field, value in record.items():
                                if value is None:
                                    missing[field] = missing.get(field, 0)+1
                        if limit and len(accepted) >= limit:
                            stop = "target_reached"
                            coverage = "complete" if state["exhausted"] and checked == state["candidates"] else "partial"
                            break
                    if stop in {"target_reached", "output_limit"}:
                        break
                if stop == "candidates_exhausted" and state["capped"]:
                    stop, coverage = "candidate_limit", "partial"
        except (requests.RequestException, TimeoutError, ValueError) as exc:
            logging.getLogger("flow.corpus.pubchem").info("Query interrupted: operation=%s code=%s checked=%s accepted=%s",
                key[:12], type(exc).__name__, checked, len(accepted))
            stop, coverage = "source_interrupted", "partial"
        result = {"status": "ready" if accepted else "empty" if coverage == "complete" else "unavailable",
            "source": "PubChem", "query": arguments, "coverage": coverage, "stop_reason": stop,
            "record_count": len(accepted), "target_count": limit, "target_met": None if limit is None else len(accepted) >= limit,
            "statistics": {"candidates": state["candidates"], "checked": checked, "accepted": len(accepted),
                "excluded": sum(reasons.values()), "exclusion_reasons": reasons, "duplicate_candidates": state["duplicates"],
                "reason_policy": "first_failed_condition"},
            "message": "已按指定条件取得结果" if accepted else "当前条件下未取得匹配记录" if coverage == "complete" else "本次暂未取得可确认的记录",
            "resource": None}
        if missing:
            result["statistics"]["missing_output_fields"] = missing
        if "source_candidates" in state:
            result["statistics"]["source_candidates"] = state["source_candidates"]
        if not accepted:
            return files.save_outcome(key, result)
        with tempfile.TemporaryDirectory(dir=files.root) as temporary:
            path = Path(temporary) / "records.jsonl"
            with path.open("w", encoding="utf-8", newline="\n") as handle:
                for row in accepted:
                    handle.write(_canonical(row)+"\n")
            return files.save(key, path, result, fields, len(accepted), "jsonl", "pubchem-compounds.jsonl")


def export_record_file(source_ref, format="csv", *, execution=None):
    """Export a server-issued immutable record resource; never accept arbitrary paths/URLs."""
    arguments = {"source_ref": source_ref, "format": format}
    files = _ResultFiles(execution, arguments)
    if format not in {"csv", "jsonl"}:
        raise ValueError("当前支持导出 CSV 或 JSONL")
    files.resolve(source_ref)
    key = _digest(["export-v2", source_ref, format])
    with _file_execution_lock(files.root / (key+".lock"), files.context["deadline"]):
        if previous := files.previous(key):
            return previous
        original, rows = files.rows(source_ref)
        fields = original["resource"]["fields"]
        result = {key: value for key, value in original.items() if key not in {"resource", "downloadUrl"}}
        result.update(status="ready", parent_source_ref=source_ref, message="结果文件已生成")
        with tempfile.TemporaryDirectory(dir=files.root) as temporary:
            path = Path(temporary) / ("records."+format)
            with path.open("w", encoding="utf-8", newline="") as handle:
                if format == "csv":
                    writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="raise", lineterminator="\n")
                    writer.writeheader()
                for row in rows:
                    _checkpoint(files.context["deadline"])
                    if format == "csv":
                        writer.writerow({k: _canonical(v) if isinstance(v, (dict, list)) else v for k, v in row.items()})
                    else:
                        handle.write(_canonical(row)+"\n")
            return files.save(key, path, result, fields, len(rows), format, "dataset."+format)
