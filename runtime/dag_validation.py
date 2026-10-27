"""DAG 输出的确定性校验。

只做两件事：
1. 校验已收录到 workspace/skills 的业务算子 params 键名是否为其声明的 input_params；
2. 识别明显虚构的占位算子名（如 missing_operator_stop 之外的自造名字）。

系统节点（workspace/dag_system_node）与内置/未收录算子一律跳过参数校验，
避免误报影响正常 DAG 规划；它们只用于判定"占位算子名是否合法"。
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIRS = (
    PROJECT_ROOT / "workspace" / "skills",
    PROJECT_ROOT / "workspace" / "skills" / "generated",
)
SYSTEM_NODE_DIR = PROJECT_ROOT / "workspace" / "dag_system_node"

_PLACEHOLDER_PATTERN = re.compile(
    r"(missing|placeholder|unknown|nonexistent|not_?available|todo[_-]?skill)", re.IGNORECASE
)
# 系统允许的占位算子：即使 dag_system_node 目录缺失也不能误判为虚构算子
_SYSTEM_PLACEHOLDER_ALLOWLIST = frozenset({"missing_operator_stop"})
_FENCE_PATTERN = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _skill_dirs_signature() -> tuple[tuple[str, float], ...]:
    signature: list[tuple[str, float]] = []
    for base_dir in SKILL_DIRS:
        if not base_dir.exists():
            continue
        for skill_md in base_dir.glob("*/SKILL.md"):
            try:
                signature.append((str(skill_md), skill_md.stat().st_mtime))
            except OSError:
                continue
    return tuple(sorted(signature))


def _system_node_signature() -> tuple[tuple[str, float], ...]:
    if not SYSTEM_NODE_DIR.exists():
        return ()
    signature: list[tuple[str, float]] = []
    for skill_md in SYSTEM_NODE_DIR.glob("*/SKILL.md"):
        try:
            signature.append((str(skill_md), skill_md.stat().st_mtime))
        except OSError:
            continue
    return tuple(sorted(signature))


def _parse_input_params(skill_md: Path) -> tuple[str, set[str]] | None:
    try:
        content = skill_md.read_text(encoding="utf-8")
    except Exception:
        return None
    if not content.startswith("---"):
        return None
    parts = content.split("---", 2)
    if len(parts) < 3:
        return None
    try:
        frontmatter = yaml.safe_load(parts[1])
    except Exception:
        return None
    if not isinstance(frontmatter, dict):
        return None

    name = str(frontmatter.get("name") or skill_md.parent.name).strip()
    if not name:
        return None

    params: set[str] = set()
    for item in frontmatter.get("input_params") or []:
        if isinstance(item, dict):
            param_name = str(item.get("name") or "").strip()
            if param_name:
                params.add(param_name)
    return name, params


@lru_cache(maxsize=1)
def _load_params_cached(signature: tuple[tuple[str, float], ...]) -> dict[str, set[str]]:
    params_map: dict[str, set[str]] = {}
    for base_dir in SKILL_DIRS:
        if not base_dir.exists():
            continue
        for skill_md in base_dir.glob("*/SKILL.md"):
            parsed = _parse_input_params(skill_md)
            if parsed is None:
                continue
            name, params = parsed
            params_map[name] = params
    return params_map


def load_workspace_skill_params() -> dict[str, set[str]]:
    """加载 workspace 内已收录算子的 input_params（按 SKILL.md mtime 缓存）。"""
    return _load_params_cached(_skill_dirs_signature())


@lru_cache(maxsize=1)
def _load_system_node_names_cached(signature: tuple[tuple[str, float], ...]) -> frozenset[str]:
    names: set[str] = set()
    for skill_md in SYSTEM_NODE_DIR.glob("*/SKILL.md") if SYSTEM_NODE_DIR.exists() else []:
        parsed = _parse_input_params(skill_md)
        if parsed is not None:
            names.add(parsed[0])
    return frozenset(names)


def load_system_node_names() -> frozenset[str]:
    """加载系统节点（含 missing_operator_stop）的合法 skill_name。"""
    return _load_system_node_names_cached(_system_node_signature()) | _SYSTEM_PLACEHOLDER_ALLOWLIST


def _looks_like_pipeline(payload: Any) -> bool:
    return isinstance(payload, dict) and isinstance(payload.get("nodes"), list)


def _try_parse_json(text: str) -> dict | None:
    try:
        payload = json.loads(text.strip())
    except Exception:
        return None
    return payload if _looks_like_pipeline(payload) else None


def extract_pipeline_payload(text: str) -> dict | None:
    """从回答文本中提取 DAG JSON（优先代码块，其次裸 JSON）。"""
    content = str(text or "")
    if not content:
        return None

    for match in _FENCE_PATTERN.finditer(content):
        payload = _try_parse_json(match.group(1))
        if payload is not None:
            return payload

    payload = _try_parse_json(content)
    if payload is not None:
        return payload

    decoder = json.JSONDecoder()
    for index, char in enumerate(content):
        if char != "{":
            continue
        try:
            candidate, _ = decoder.raw_decode(content[index:])
        except Exception:
            continue
        if _looks_like_pipeline(candidate):
            return candidate
    return None


def validate_pipeline_payload(payload: dict) -> list[str]:
    """校验 DAG 的算子名与参数名，返回问题列表（空列表表示通过）。"""
    params_map = load_workspace_skill_params()
    if not params_map:
        return []

    issues: list[str] = []
    for index, node in enumerate(payload.get("nodes") or []):
        if not isinstance(node, dict):
            continue
        skill_name = str(node.get("skill_name") or "").strip()
        if not skill_name:
            continue
        node_label = str(node.get("node_name") or skill_name or f"node_{index + 1}")

        if _PLACEHOLDER_PATTERN.search(skill_name) and skill_name not in load_system_node_names():
            issues.append(
                f'节点「{node_label}」使用了虚构算子 `{skill_name}`；'
                "只能使用技能目录中真实存在的 skill_name，不要自造占位算子。"
            )
            continue

        allowed = params_map.get(skill_name)
        if allowed is None:
            # 系统节点、内置算子或未收录算子，跳过参数校验以免误报
            continue

        params = node.get("params")
        if not isinstance(params, dict):
            continue

        invalid = [key for key in params if key not in allowed]
        if invalid:
            allowed_text = "、".join(sorted(allowed)) if allowed else "（该算子没有输入参数）"
            issues.append(
                f'节点「{node_label}」的算子 `{skill_name}` 不支持参数 {invalid}；'
                f"可用参数只有：{allowed_text}。"
            )
    return issues


def validate_pipeline_answer(text: str) -> list[str]:
    payload = extract_pipeline_payload(text)
    if payload is None:
        return []
    return validate_pipeline_payload(payload)


def build_pipeline_correction_message(issues: list[str]) -> dict[str, str]:
    details = "\n".join(f"- {issue}" for issue in issues)
    return {
        "role": "system",
        "content": (
            "上一版 DAG 未通过参数校验：\n"
            f"{details}\n\n"
            "请重新输出完整 DAG JSON，并遵守：\n"
            "1. 只使用技能目录中真实存在的 skill_name；\n"
            "2. 节点 params 的键名必须严格来自该算子的 input_params；\n"
            "3. 如果某项能力确实不存在，请直接说明缺口，不要虚构算子节点。\n"
            "直接输出修正后的完整 DAG JSON，不要重复解释。"
        ),
    }
