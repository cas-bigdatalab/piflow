"""数据集问询的结构化 payload（前端渲染契约）。

约定：

- 只有"数据集检索 / 预览 / 解析"这类问询才生成 payload；其它答复（DAG 规划等）
  不带 ``dataset`` 字段，避免影响既有前端逻辑。
- payload 完全由后端从 MCP 工具返回体生成，不经过 LLM 转述，保证字段名、数值、
  顺序稳定。
- schema 版本化，前端遇到未知 ``kind`` 时应回退到 markdown 渲染。
- 记录层面区分两种"截断"：``hasMoreRecords``（文件里还有未展示的记录）与
  ``recordTruncated``（记录内容/列被裁剪）。
"""

from __future__ import annotations

import json
from typing import Any

DATASET_PAYLOAD_SCHEMA = "piflow.dataset.v1"

TOOL_SEARCH = "search_corpus_datasets"
TOOL_PREVIEW = "preview_corpus_dataset_records"
TOOL_RESOLVE = "resolve_corpus_dataset_file"

DATASET_TOOL_NAMES: tuple[str, ...] = (TOOL_SEARCH, TOOL_PREVIEW, TOOL_RESOLVE)

# 列表项投影字段：MCP 原始 item 有 40+ 个键（多为 null 或内部字段），
# 前端只需要展示用的稳定子集。
DATASET_LIST_ITEM_FIELDS: tuple[str, ...] = (
    "cstr",
    "title",
    "field",
    "corpusType",
    "type",
    "publisher",
    "source",
    "rawFormat",
    "size",
    "unit",
    "language",
    "number",
    "updateAt",
    "description",
)
DATASET_LIST_ITEM_DESCRIPTION_CHARS = 160
DATASET_ERROR_MESSAGE_CHARS = 300

# 检索参数沿用 MCP 工具入参命名，便于前端"加载更多"时原样回传
DATASET_QUERY_FIELDS: tuple[str, ...] = (
    "query",
    "title",
    "field",
    "corpus_type",
    "publisher",
    "source",
    "dataset_type",
    "page",
    "page_size",
)


def parse_tool_result(content: Any) -> tuple[dict[str, Any] | None, str | None]:
    """把工具返回解析为 dict；失败时返回错误文案。"""
    if isinstance(content, dict):
        return content, None

    text = str(content or "").strip()
    if not text:
        return None, "数据集工具没有返回内容"

    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None, text

    if not isinstance(parsed, dict):
        return None, text
    return parsed, None


def _clamp(text: str, limit: int) -> str:
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[:limit] + "..."


def _is_blank(value: Any) -> bool:
    return value is None or value == "" or value in ([], {})


def _clean_query(args: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(args, dict):
        return {}
    return {
        field: args[field]
        for field in DATASET_QUERY_FIELDS
        if not _is_blank(args.get(field))
    }


def project_list_item(item: Any) -> dict[str, Any]:
    """把 MCP 数据集条目裁剪成前端展示字段。"""
    if not isinstance(item, dict):
        return {}

    projected: dict[str, Any] = {}
    for field in DATASET_LIST_ITEM_FIELDS:
        value = item.get(field)
        if _is_blank(value):
            continue
        if field == "description":
            value = _clamp(str(value), DATASET_LIST_ITEM_DESCRIPTION_CHARS)
        projected[field] = value
    return projected


def _build_list_payload(
    result: dict[str, Any],
    args: dict[str, Any] | None,
) -> dict[str, Any]:
    raw_items = result.get("items")
    items = [project_list_item(item) for item in raw_items] if isinstance(raw_items, list) else []
    items = [item for item in items if item]

    pagination = result.get("pagination") if isinstance(result.get("pagination"), dict) else {}
    query = _clean_query(args)
    try:
        page_num = int(pagination.get("pageNum") or query.get("page") or 1)
    except (TypeError, ValueError):
        page_num = 1
    try:
        page_size = int(pagination.get("pageSize") or query.get("page_size") or len(items) or 1)
    except (TypeError, ValueError):
        page_size = len(items) or 1
    try:
        total = int(pagination.get("total") or len(items))
    except (TypeError, ValueError):
        total = len(items)

    has_more = page_num * page_size < total
    payload: dict[str, Any] = {
        "schema": DATASET_PAYLOAD_SCHEMA,
        "kind": "list" if items else "empty",
        "query": query,
        "pagination": {
            "pageNum": page_num,
            "pageSize": page_size,
            "total": total,
            "hasMore": has_more,
        },
        "items": items,
    }
    if has_more:
        payload["nextQuery"] = {**query, "page": page_num + 1, "page_size": page_size}
    return payload


def _collect_record_fields(records: list[Any]) -> list[str]:
    fields: list[str] = []
    seen: set[str] = set()
    for record in records:
        if not isinstance(record, dict):
            continue
        if "_previewError" in record and len(record) == 1:
            continue
        for key in record:
            if key == "_previewError" or key in seen:
                continue
            seen.add(key)
            fields.append(key)
    return fields


def _build_preview_payload(
    result: dict[str, Any],
    dataset_hint: dict[str, Any] | None,
) -> dict[str, Any]:
    records = result.get("records")
    bounded_records = records if isinstance(records, list) else []

    cstr = str(result.get("cstr") or "").strip()
    dataset: dict[str, Any] = {"cstr": cstr}
    hint_cstr = str((dataset_hint or {}).get("cstr") or "").strip()
    if dataset_hint and hint_cstr and hint_cstr.upper() == cstr.upper():
        for field in ("title", "datasetPath", "exists"):
            value = dataset_hint.get(field)
            if not _is_blank(value):
                dataset[field] = value

    payload: dict[str, Any] = {
        "schema": DATASET_PAYLOAD_SCHEMA,
        "kind": "preview",
        "dataset": dataset,
        "file": {
            "fileName": result.get("fileName"),
            "format": result.get("format"),
        },
        "count": result.get("count", len(bounded_records)),
        "fields": _collect_record_fields(bounded_records),
        "records": bounded_records,
        "hasMoreRecords": bool(result.get("hasMoreRecords")),
        "recordTruncated": bool(result.get("recordTruncated")),
    }
    hint_text = str((dataset_hint or {}).get("hint") or "").strip()
    if hint_text:
        payload["notes"] = [_clamp(hint_text, DATASET_ERROR_MESSAGE_CHARS)]
    return payload


def _build_resolve_payload(result: dict[str, Any]) -> dict[str, Any]:
    dataset = {
        field: result.get(field)
        for field in ("cstr", "title", "datasetPath", "format", "size", "exists")
        if not _is_blank(result.get(field))
    }
    payload: dict[str, Any] = {
        "schema": DATASET_PAYLOAD_SCHEMA,
        "kind": "resolve",
        "dataset": dataset,
    }
    hint = str(result.get("hint") or "").strip()
    if hint:
        payload["notes"] = [_clamp(hint, DATASET_ERROR_MESSAGE_CHARS)]
    return payload


def _build_error_payload(tool_name: str, message: str) -> dict[str, Any]:
    return {
        "schema": DATASET_PAYLOAD_SCHEMA,
        "kind": "error",
        "tool": tool_name,
        "message": _clamp(message, DATASET_ERROR_MESSAGE_CHARS),
    }


def build_dataset_payload(tool_calls: list[dict[str, Any]]) -> dict[str, Any] | None:
    """根据本轮数据集工具调用生成 payload；没有数据集工具调用时返回 None。

    ``tool_calls`` 为按调用顺序排列的 ``{"name", "args", "result", "error"}``。
    以最后一次数据集工具调用为准；preview 会用本轮 resolve/search 的结果补全
    标题、真实路径与文件是否就绪。
    """
    dataset_calls = [
        call
        for call in tool_calls or []
        if isinstance(call, dict) and call.get("name") in DATASET_TOOL_NAMES
    ]
    if not dataset_calls:
        return None

    hint: dict[str, Any] | None = None
    for call in dataset_calls:
        result = call.get("result")
        if not isinstance(result, dict):
            continue
        if call.get("name") == TOOL_RESOLVE:
            hint = {
                "cstr": result.get("cstr"),
                "title": result.get("title"),
                "datasetPath": result.get("datasetPath"),
                "exists": result.get("exists"),
                "hint": result.get("hint"),
            }
        elif call.get("name") == TOOL_SEARCH and hint is None:
            items = result.get("items")
            if isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict):
                hint = {"cstr": items[0].get("cstr"), "title": items[0].get("title")}

    last = dataset_calls[-1]
    name = str(last.get("name") or "")
    result = last.get("result")
    if not isinstance(result, dict):
        return _build_error_payload(name, str(last.get("error") or "数据集工具调用失败"))

    if name == TOOL_SEARCH:
        return _build_list_payload(result, last.get("args"))
    if name == TOOL_PREVIEW:
        return _build_preview_payload(result, hint)
    if name == TOOL_RESOLVE:
        return _build_resolve_payload(result)
    return None
