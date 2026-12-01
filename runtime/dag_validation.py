"""DAG 输出的确定性校验。

做三件事：
1. 校验 params 键名是否为算子声明的 input_params（workspace 业务算子 + 系统节点）；
2. 剔除未声明的 params 键（确定性修正，避免为此重跑模型）；
3. 识别明显虚构的占位算子名（如 missing_operator_stop 之外的自造名字）。

未收录/内置算子的参数键不做校验，避免误报影响正常 DAG 规划。
注：`source_param` 这类参数值引用不在本模块校验范围内，由 dag_panel_service
转画板 DSL 时做兜底修正。
"""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger("flow.dag_validation")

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


def _scan_param_dirs(base_dirs: tuple[Path, ...]) -> dict[str, set[str]]:
    params_map: dict[str, set[str]] = {}
    for base_dir in base_dirs:
        if not base_dir.exists():
            continue
        for skill_md in base_dir.glob("*/SKILL.md"):
            parsed = _parse_input_params(skill_md)
            if parsed is None:
                continue
            name, params = parsed
            params_map[name] = params
    return params_map


@lru_cache(maxsize=1)
def _load_params_cached(signature: tuple[tuple[str, float], ...]) -> dict[str, set[str]]:
    return _scan_param_dirs(SKILL_DIRS)


@lru_cache(maxsize=1)
def _load_system_params_cached(signature: tuple[tuple[str, float], ...]) -> dict[str, set[str]]:
    return _scan_param_dirs((SYSTEM_NODE_DIR,))


def load_workspace_skill_params() -> dict[str, set[str]]:
    """加载 workspace 内已收录算子的 input_params（按 SKILL.md mtime 缓存）。"""
    return _load_params_cached(_skill_dirs_signature())


def load_system_node_params() -> dict[str, set[str]]:
    """加载系统节点（source_stop / sink_stop 等）的 input_params。"""
    return _load_system_params_cached(_system_node_signature())


def load_pipeline_param_specs() -> dict[str, set[str]]:
    """合并 workspace 算子与系统节点的 input_params，作为 DAG 参数校验白名单。"""
    specs = dict(load_workspace_skill_params())
    specs.update(load_system_node_params())
    return specs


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


def _skill_json_signature() -> tuple[tuple[str, float], ...]:
    signature: list[tuple[str, float]] = []
    for base_dir in (*SKILL_DIRS, SYSTEM_NODE_DIR):
        if not base_dir.exists():
            continue
        for skill_json in base_dir.glob("*/skill.json"):
            try:
                signature.append((str(skill_json), skill_json.stat().st_mtime))
            except OSError:
                continue
    return tuple(sorted(signature))


@lru_cache(maxsize=1)
def _load_display_names_cached(signature: tuple[tuple[str, float], ...]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for base_dir in (*SKILL_DIRS, SYSTEM_NODE_DIR):
        if not base_dir.exists():
            continue
        for skill_json in base_dir.glob("*/skill.json"):
            try:
                data = json.loads(skill_json.read_text(encoding="utf-8"))
            except Exception:
                continue
            display = str(data.get("display_name_en") or "").strip()
            name = str(data.get("name") or skill_json.parent.name).strip()
            if display and name and display != name:
                mapping[display] = name
    return mapping


def load_display_name_map() -> dict[str, str]:
    """展示用英文名 -> 规范 skill_name 的反查表（按 skill.json mtime 缓存）。"""
    return _load_display_names_cached(_skill_json_signature())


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


def _iter_pipeline_json_blocks(text: str) -> list[tuple[int, int, dict]]:
    """定位回答文本中的 DAG JSON 片段，返回 (起始, 结束, payload)；span 含代码围栏。"""
    content = str(text or "")
    blocks: list[tuple[int, int, dict]] = []

    for match in _FENCE_PATTERN.finditer(content):
        payload = _try_parse_json(match.group(1))
        if payload is not None:
            blocks.append((match.start(), match.end(), payload))

    if blocks:
        return blocks

    decoder = json.JSONDecoder()
    for index, char in enumerate(content):
        if char != "{":
            continue
        try:
            payload, end = decoder.raw_decode(content[index:])
        except Exception:
            continue
        if _looks_like_pipeline(payload):
            blocks.append((index, index + end, payload))
    return blocks


def strip_undeclared_params(text: str) -> str:
    """确定性移除 DAG JSON 中未声明的 input_params，只改动 JSON 片段。

    保留前后解释文本；若某节点的参数全部未声明，则维持原样交给校验/修正流程，
    避免把参数名写错的关键参数静默删掉后生成缺参数的 DAG。
    """
    specs = load_pipeline_param_specs()
    if not specs:
        return text

    content = str(text or "")
    blocks = _iter_pipeline_json_blocks(content)
    if not blocks:
        return text

    removed: list[str] = []
    for start, end, payload in reversed(blocks):
        changed = False
        for node in payload.get("nodes") or []:
            if not isinstance(node, dict):
                continue
            skill_name = str(node.get("skill_name") or "").strip()
            allowed = specs.get(skill_name)
            if allowed is None:
                continue
            params = node.get("params")
            if not isinstance(params, dict):
                continue

            invalid = [key for key in params if key not in allowed]
            if not invalid or len(invalid) >= len(params):
                continue

            for key in invalid:
                params.pop(key)
                removed.append(f"{skill_name}.{key}")
            changed = True

        if not changed:
            continue

        block = content[start:end]
        fenced = block.lstrip().startswith("```")
        block_json = json.dumps(
            payload,
            ensure_ascii=False,
            indent=2 if fenced else None,
        )
        if fenced:
            fence = "```json" if block.lstrip().startswith("```json") else "```"
            block_json = f"{fence}\n{block_json}\n```"
        content = content[:start] + block_json + content[end:]

    if removed:
        log.info("pipeline params stripped: %s", ", ".join(removed))
    return content


def merge_pipeline_answer(original: str, replacement: str) -> str:
    """把修正后的 DAG JSON 换回原回答，保留其解释与结尾文本。"""
    original_blocks = _iter_pipeline_json_blocks(original)
    replacement_blocks = _iter_pipeline_json_blocks(replacement)
    if not original_blocks or not replacement_blocks:
        return replacement

    original_text = str(original)
    replacement_text = str(replacement)

    o_start, o_end, _ = original_blocks[0]
    r_start, r_end, _ = replacement_blocks[0]
    new_block = replacement_text[r_start:r_end].strip()

    if original_text[o_start:o_end].lstrip().startswith("```") and not new_block.startswith("```"):
        new_block = f"```json\n{new_block}\n```"

    return original_text[:o_start] + new_block + original_text[o_end:]


def _excluded_skill_names() -> frozenset[str]:
    """读取当前版本禁用的算子名；配置不可用时不影响正常校验。"""
    try:
        from infra.config_loader import get_settings

        names = get_settings().agents.excluded_skills or []
    except Exception:  # noqa: BLE001 - 配置异常时退化为不拦截
        log.warning("load excluded_skills failed, skip excluded skill check", exc_info=True)
        return frozenset()
    return frozenset(str(name).strip() for name in names if str(name).strip())


def validate_pipeline_payload(payload: dict) -> list[str]:
    """校验 DAG 的算子名与参数名，返回问题列表（空列表表示通过）。"""
    params_map = load_pipeline_param_specs()
    excluded = _excluded_skill_names()
    display_name_map = load_display_name_map()
    if not params_map and not excluded:
        return []

    issues: list[str] = []
    for index, node in enumerate(payload.get("nodes") or []):
        if not isinstance(node, dict):
            continue
        skill_name = str(node.get("skill_name") or "").strip()
        if not skill_name:
            continue
        node_label = str(node.get("node_name") or skill_name or f"node_{index + 1}")

        canonical_name = display_name_map.get(skill_name)
        if canonical_name:
            log.warning(
                "DAG node %s uses display name %s, normalized to %s",
                node_label,
                skill_name,
                canonical_name,
            )
            skill_name = canonical_name
            node["skill_name"] = canonical_name

        if skill_name in excluded:
            issues.append(
                f'节点「{node_label}」使用了当前版本暂不可用的算子 `{skill_name}`；'
                "请移除该节点，改为直接连接上下游节点，或说明能力缺口，不要保留该算子。"
            )
            continue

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
