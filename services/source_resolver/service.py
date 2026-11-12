"""输入源解析主流程。

只做确定性匹配；歧义或未解析时输出候选与原因，由 planner 向用户追问。
"""

from __future__ import annotations

import logging
from pathlib import PurePosixPath
from typing import Any

from services.source_resolver.adapters.base import (
    BaseSourceAdapter,
    normalize_text,
)
from services.source_resolver.registry import (
    SOURCE_TYPE_CATALOG,
    SourceTypeSpec,
    iter_enabled_sources,
)
from services.source_resolver.schema import (
    ResolvedSource,
    SourceManifest,
)

log = logging.getLogger(__name__)

PROTOCOL_MARKERS = ("s3://", "dataspace://", "mysql://", "mongodb://")
PRONOUN_MARKERS = ("这个", "该", "刚才", "上面", "已有", "之前", "现有")
EXCLUDED_TYPES = frozenset({"local", "dataspace"})
REUSE_REASON = "沿用当前 DAG 中已确认的输入源"

_SPEC_BY_TYPE: dict[str, SourceTypeSpec] = {
    spec.type_code: spec for spec in SOURCE_TYPE_CATALOG
}


def detect_trigger(message: str, known_sources: list[dict[str, Any]] | None = None) -> str:
    """判断本轮是否需要触发解析；返回 trigger 名称，空串表示不触发。"""
    text = normalize_text(message)
    if any(marker in text for marker in PROTOCOL_MARKERS):
        return "protocol"
    if _match_keyword_types(text):
        return "keyword"
    if any(_is_incomplete_source(source) for source in known_sources or []):
        return "dag"
    return ""


def resolve_sources(
    message: str,
    *,
    known_sources: list[dict[str, Any]] | None = None,
    adapters: dict[str, BaseSourceAdapter] | None = None,
) -> SourceManifest:
    """解析本轮消息中的输入源，返回事实 manifest。"""
    known = list(known_sources or [])
    trigger = detect_trigger(message, known)
    if not trigger:
        return SourceManifest(
            items=[],
            status="unresolved",
            trace={"trigger": "none", "tier": "exact", "rounds": 0},
        )

    intent_types = _detect_intent_types(message, known, trigger)
    manifest = SourceManifest(
        items=[],
        status="unresolved",
        trace={"trigger": trigger, "tier": "exact", "rounds": 1, "types": intent_types},
    )
    if not intent_types:
        return manifest

    adapter_map = adapters if adapters is not None else _build_adapters()
    reused_outputs: set[str] = set()
    known_outputs = {
        str(source.get("output") or "").strip()
        for source in known
        if str(source.get("output") or "").strip()
    }

    for type_code in intent_types:
        reused = _match_known_source(message, type_code, known)
        if reused is not None:
            reused_outputs.add(str(reused.params.get("output") or "").strip())
            manifest.items.append(reused)
            continue

        adapter = adapter_map.get(type_code)
        if adapter is None:
            # 尚无适配器的类型（如 corpus）不注入事实，保持 planner 原有能力。
            continue

        try:
            manifest.items.append(adapter.resolve(message))
        except Exception as exc:  # noqa: BLE001 - 解析失败必须降级为未解析
            log.warning("source resolver failed type=%s error=%s", type_code, exc)
            manifest.items.append(
                ResolvedSource(
                    type_code=type_code,
                    display_name="",
                    skill_name=_skill_name_for(type_code),
                    validated=False,
                    reason=f"解析 {type_code} 数据源失败，需要用户确认",
                )
            )

    _dedupe_outputs(manifest, known_outputs, reused_outputs)
    manifest.status = manifest.derive_status()
    return manifest


def _build_adapters() -> dict[str, BaseSourceAdapter]:
    from services.source_resolver.adapters.dataset import DatasetSourceAdapter
    from services.source_resolver.adapters.mysql import MysqlSourceAdapter
    from services.source_resolver.adapters.s3 import S3SourceAdapter

    return {
        "s3": S3SourceAdapter(),
        "dataset": DatasetSourceAdapter(),
        "mysql": MysqlSourceAdapter(),
    }


def _match_keyword_types(text: str) -> list[str]:
    matched: list[str] = []
    for spec in iter_enabled_sources():
        if spec.type_code in EXCLUDED_TYPES:
            continue
        if any(normalize_text(keyword) in text for keyword in spec.keywords):
            matched.append(spec.type_code)
    return matched


def _detect_intent_types(
    message: str,
    known_sources: list[dict[str, Any]],
    trigger: str,
) -> list[str]:
    text = normalize_text(message)
    ordered = _match_keyword_types(text)

    if "s3://" in text and "s3" not in ordered:
        ordered.append("s3")
    if "corpus" in ordered and "dataset" in ordered:
        ordered.remove("dataset")

    if trigger == "dag":
        for source in known_sources:
            type_code = str(source.get("type_code") or "")
            if not type_code or type_code in EXCLUDED_TYPES:
                continue
            if type_code not in ordered and _is_incomplete_source(source):
                ordered.append(type_code)

    return ordered


def _match_known_source(
    message: str,
    type_code: str,
    known_sources: list[dict[str, Any]],
) -> ResolvedSource | None:
    """用户用“这个 / 该 / 刚才”等指代当前 DAG 中已确认源时直接复用。"""
    if not any(marker in message for marker in PRONOUN_MARKERS):
        return None

    matches = [
        source
        for source in known_sources
        if source.get("type_code") == type_code and str(source.get("path") or "").strip()
    ]
    if len(matches) != 1:
        return None

    source = matches[0]
    spec = _SPEC_BY_TYPE.get(type_code)
    if spec is None:
        return None

    params = dict(source.get("params") or {})
    return ResolvedSource(
        type_code=type_code,
        display_name=str(source.get("node_name") or spec.skill_name),
        skill_name=spec.skill_name,
        params=params,
        source_id=str(source.get("source_id") or ""),
        validated=True,
        reason=REUSE_REASON,
    )


def _is_incomplete_source(source: dict[str, Any]) -> bool:
    spec = _SPEC_BY_TYPE.get(str(source.get("type_code") or ""))
    if spec is None:
        return False
    return not str(source.get("path") or "").strip()


def _skill_name_for(type_code: str) -> str:
    spec = _SPEC_BY_TYPE.get(type_code)
    return spec.skill_name if spec else ""


def _dedupe_outputs(
    manifest: SourceManifest,
    known_outputs: set[str],
    reused_outputs: set[str],
) -> None:
    used = set(known_outputs)
    for item in manifest.items:
        if not item.validated:
            continue
        output = str(item.params.get("output") or "").strip()
        if not output:
            continue
        if output in reused_outputs:
            continue
        if output in used:
            output = _unique_output_name(output, used)
            item.params["output"] = output
        used.add(output)


def _unique_output_name(name: str, used: set[str]) -> str:
    path = PurePosixPath(name)
    base = str(path.with_suffix("")) if path.suffix else name
    suffix = path.suffix
    index = 2
    while f"{base}_{index}{suffix}" in used:
        index += 1
    return f"{base}_{index}{suffix}"
