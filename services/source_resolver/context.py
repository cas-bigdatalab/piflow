"""从用户消息中提取当前 DAG JSON 与已确认的输入源。

前端可能用三种方式回传当前画板状态：
1. `<<<DAG_JSON>>> ... <<<END_DAG_JSON>>>`
2. Markdown ```json 代码块
3. 整段消息就是一个 JSON（或 JSON 前带少量说明）
"""

from __future__ import annotations

import json
import logging
from typing import Any

from services.source_resolver.registry import SOURCE_TYPE_CATALOG, SourceTypeSpec

log = logging.getLogger(__name__)

DAG_START_MARKER = "<<<DAG_JSON>>>"
DAG_END_MARKER = "<<<END_DAG_JSON>>>"

_SPEC_BY_SKILL: dict[str, SourceTypeSpec] = {
    spec.skill_name: spec for spec in SOURCE_TYPE_CATALOG
}


def extract_dag_json(message: str) -> dict[str, Any] | None:
    """从消息中提取 DAG JSON；找不到时返回 None。"""
    text = str(message or "")
    if not text.strip():
        return None

    for payload in _iter_marker_blocks(text):
        parsed = _parse_json_object(payload)
        if parsed is not None:
            return parsed

    for payload in _iter_code_fence_blocks(text):
        parsed = _parse_json_object(payload)
        if parsed is not None:
            return parsed

    parsed = _parse_json_object(text.strip())
    if parsed is not None:
        return parsed

    return _scan_first_json_object(text)


def extract_confirmed_sources(dag_json: dict[str, Any] | None) -> list[dict[str, Any]]:
    """从 DAG JSON 中提取已确认的输入源节点。"""
    if not isinstance(dag_json, dict):
        return []

    nodes = dag_json.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        task = dag_json.get("task")
        nodes = task.get("nodes") if isinstance(task, dict) else None
    if not isinstance(nodes, list):
        return []

    sources: list[dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue

        skill_name = str(node.get("skill_name") or "").strip()
        spec = _SPEC_BY_SKILL.get(skill_name)
        if spec is None:
            continue

        params = node.get("params")
        params = dict(params) if isinstance(params, dict) else {}
        source_id = str(params.get(spec.source_param) or "").strip() if spec.source_param else ""
        path = str(params.get(spec.path_param) or "").strip()
        output = str(params.get("output") or "").strip()

        sources.append(
            {
                "type_code": spec.type_code,
                "skill_name": skill_name,
                "node_name": str(node.get("node_name") or "").strip(),
                "params": params,
                "source_id": source_id,
                "path": path,
                "output": output,
            }
        )

    return sources


def _iter_marker_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    cursor = 0
    while True:
        start = text.find(DAG_START_MARKER, cursor)
        if start < 0:
            break
        start += len(DAG_START_MARKER)
        end = text.find(DAG_END_MARKER, start)
        if end < 0:
            blocks.append(text[start:])
            break
        blocks.append(text[start:end])
        cursor = end + len(DAG_END_MARKER)
    return blocks


def _iter_code_fence_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    cursor = 0
    while True:
        start = text.find("```", cursor)
        if start < 0:
            break
        body_start = text.find("\n", start)
        if body_start < 0:
            break
        end = text.find("```", body_start + 1)
        if end < 0:
            break
        blocks.append(text[body_start + 1 : end])
        cursor = end + 3
    return blocks


def _parse_json_object(payload: str) -> dict[str, Any] | None:
    text = str(payload or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    if isinstance(parsed, dict) and _looks_like_dag(parsed):
        return parsed
    return None


def _scan_first_json_object(text: str) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    cursor = 0
    attempts = 0
    while attempts < 200:
        start = text.find("{", cursor)
        if start < 0:
            return None
        attempts += 1
        try:
            parsed, _ = decoder.raw_decode(text, start)
        except ValueError:
            cursor = start + 1
            continue
        if isinstance(parsed, dict) and _looks_like_dag(parsed):
            return parsed
        cursor = start + 1
    return None


def _looks_like_dag(parsed: dict[str, Any]) -> bool:
    nodes = parsed.get("nodes")
    if isinstance(nodes, list):
        return True
    task = parsed.get("task")
    return isinstance(task, dict) and isinstance(task.get("nodes"), list)
