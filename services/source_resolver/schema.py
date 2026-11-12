"""输入源解析结果契约。

Manifest 结果只包含事实与候选描述，禁止出现 access_key / secret_key 等凭据。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MANIFEST_STATUSES = ("resolved", "partial", "ambiguous", "unresolved", "error")


@dataclass
class SourceCandidate:
    """歧义候选项，仅用于提示 planner 向用户追问。"""

    type_code: str
    display_name: str
    skill_name: str
    source_id: str = ""
    path: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type_code,
            "display_name": self.display_name,
            "skill_name": self.skill_name,
            "source_id": self.source_id,
            "path": self.path,
            "reason": self.reason,
        }


@dataclass
class ResolvedSource:
    """单个输入源的解析结果。

    validated=True 表示参数已校验，planner 必须原样使用；
    否则 candidates 非空表示歧义，reason 说明原因。
    """

    type_code: str
    display_name: str
    skill_name: str
    params: dict[str, Any] = field(default_factory=dict)
    source_id: str = ""
    validated: bool = False
    reason: str = ""
    candidates: list[SourceCandidate] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type_code,
            "display_name": self.display_name,
            "skill_name": self.skill_name,
            "params": dict(self.params),
            "source_id": self.source_id,
            "validated": self.validated,
            "reason": self.reason,
            "candidates": [item.to_dict() for item in self.candidates],
        }


@dataclass
class SourceManifest:
    """请求级输入源事实集合。"""

    items: list[ResolvedSource] = field(default_factory=list)
    status: str = "unresolved"
    trace: dict[str, Any] = field(default_factory=dict)

    @property
    def has_facts(self) -> bool:
        return bool(self.items)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "items": [item.to_dict() for item in self.items],
            "trace": dict(self.trace),
        }

    def derive_status(self) -> str:
        return derive_manifest_status(self.items)


def derive_manifest_status(items: list[ResolvedSource]) -> str:
    """按 item 明细推导整体状态。"""
    if not items:
        return "unresolved"

    validated = [item for item in items if item.validated]
    ambiguous = [item for item in items if not item.validated and item.candidates]

    if ambiguous and validated:
        return "partial"
    if ambiguous:
        return "ambiguous"
    if validated:
        return "resolved"
    return "unresolved"
