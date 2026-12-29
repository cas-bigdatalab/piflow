#!/usr/bin/env python3
import argparse
import ast
import json
import re
import shutil
import sys
from contextlib import closing
from pathlib import Path
from typing import Iterable


DEFAULT_OUTPUT_ROOT = "skills/generated"
LEGACY_OUTPUT_ROOTS = {
    "workspace/skills",
    "workspace/skills/generated",
    "flow-deepagents/workspace/skills",
    "flow-deepagents/workspace/skills/generated",
}
PARAM_ROLES = {"input_data", "output_data", "data"}
PATH_LIKE_PARAM_TYPES = {
    "file",
    "directory",
    "csv_file",
    "json_file",
    "jsonl_file",
    "xlsx_file",
    "xls_file",
    "pdf_file",
    "text_file",
    "markdown_file",
    "binary_file",
    "image_file",
    "audio_file",
    "video_file",
    "xml_file",
    "yaml_file",
    "html_file",
    "parquet_file",
    "directory_path",
    "file_path",
}
# 与路径语义直接矛盾、不能用作文件/目录输出的标量类型
NON_PATH_SCALAR_TYPES = {
    "integer",
    "int",
    "number",
    "float",
    "double",
    "boolean",
    "bool",
    "list",
    "array",
    "object",
    "dict",
    "map",
    "tuple",
}
PATH_LIKE_NAME_RE = re.compile(
    r"(^|_)(path|file|dir|directory|folder|report|summary|manifest|artifact|archive|export|result)($|_)",
    re.IGNORECASE,
)
OUTPUT_HINT_RE = re.compile(
    r"(^|_)(output|out|result|report|save|dest|destination|target|export|artifact|summary|manifest)($|_)",
    re.IGNORECASE,
)
INPUT_HINT_RE = re.compile(
    r"(^|_)(input|in|source|src|raw|from)($|_)",
    re.IGNORECASE,
)
CONFIG_HINT_RE = re.compile(
    r"(^|_)(format|mode|type|config|option|flag|threshold|max|min|limit|count|size|pattern|strategy)($|_)",
    re.IGNORECASE,
)
PATH_LIKE_DESCRIPTION_HINTS = (
    "文件路径",
    "输出路径",
    "输入路径",
    "目录路径",
    "保存路径",
    "写入路径",
    "输入文件",
    "输出文件",
    "输入目录",
    "输出目录",
    "报告路径",
    "清单路径",
    "result path",
    "output path",
    "input path",
    "file path",
    "directory path",
    "report path",
    "manifest path",
)
FRONTMATTER_KEYS = {
    "name",
    "name_zh",
    "description",
    "version",
    "tag",
    "input_params",
    "output_params",
    "allowed-tools",
    "compatibility",
    "license",
    "metadata",
}
CLASSIFICATION_FILE = Path(__file__).resolve().parents[4] / "docs" / "skill分类.txt"
STORAGE_SKILLS_DIR = Path(__file__).resolve().parents[4] / "storage" / "skills"
DEFAULT_CATEGORY = "数据转换"
DEFAULT_CATEGORY_ICON = "Other.png"
TAG_TO_CLASSIFICATION = {
    "数据清洗": "数据清洗",
    "清洗": "数据清洗",
    "去重": "数据清洗",
    "数据筛选": "数据筛选",
    "过滤": "数据筛选",
    "过滤与筛选": "数据筛选",
    "筛选": "数据筛选",
    "数据标准化": "数据标准化",
    "标准化": "数据标准化",
    "格式转换": "格式转换",
    "数据转换": "格式转换",
    "数据抽取": "数据抽取",
    "抽取": "数据抽取",
    "数据解析": "数据抽取",
    "解析": "数据抽取",
    "数据校验": "数据校验",
    "校验": "数据校验",
    "数据重组": "数据重组",
    "数据衍生": "数据重组",
    "增强": "数据重组",
    "聚合": "数据重组",
    "科学计算": "科学计算",
    "智能处理": "智能处理",
    "AI处理": "智能处理",
    "设计创作": "智能处理",
    "LLM": "智能处理",
    "流程控制": "流程控制",
    "输入": "输入",
    "输出": "输出",
    "数据输出": "输出",
    "其他": "格式转换",
}
CLASSIFICATION_ICON_ALIASES = {
    "数据清洗": "data-cleansing.png",
    "数据筛选": "Text Analysis.png",
    "数据标准化": "Mapping & Conversion.png",
    "格式转换": "simple-data-format.png",
    "数据抽取": "Document Processing.png",
    "数据校验": "quality-control.png",
    "数据重组": "data-Aggregation.png",
    "科学计算": "Workflow & Pipeline.png",
    "智能处理": "Design & Creative.png",
    "流程控制": "Workflow & Pipeline.png",
    "输入": "Document Processing.png",
    "输出": "Document Processing.png",
}


def workspace_root() -> Path:
    # This script lives in <workspace>/skills/piflow-skill-generator/scripts.
    return Path(__file__).resolve().parents[3]


def workspace_relative_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(workspace_root().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="utf-8-sig")


def resolve_source_path(raw_path: str) -> Path:
    path = Path(str(raw_path))
    if path.is_absolute():
        if path.exists():
            return path
        virtual = workspace_root() / str(raw_path).lstrip("/\\")
        return virtual if virtual.exists() else path
    for candidate in (Path.cwd() / path, workspace_root() / path):
        if candidate.exists():
            return candidate
    return Path.cwd() / path


def resolve_output_root(raw_output_root: str | None) -> Path:
    raw = (raw_output_root or DEFAULT_OUTPUT_ROOT).strip().replace("\\", "/")
    if raw.count("workspace/") >= 2 or raw.startswith("workspace/workspace/"):
        raise ValueError(f"output_root must not contain nested workspace prefixes: {raw_output_root}")
    if raw in LEGACY_OUTPUT_ROOTS:
        raw = DEFAULT_OUTPUT_ROOT
    path = Path(raw)
    if path.is_absolute():
        return path
    # Normalize: strip "workspace/" prefix if user accidentally included it
    for prefix in ("workspace/", "flow-deepagents/workspace/"):
        if raw.startswith(prefix) and raw != prefix.strip("/"):
            raw = raw[len(prefix):]
            path = Path(raw)
            break
    if raw == DEFAULT_OUTPUT_ROOT or raw.startswith(f"{DEFAULT_OUTPUT_ROOT}/"):
        return workspace_root() / path
    # Any other relative path: resolve against workspace root
    return workspace_root() / path


def read_json(path: Path) -> dict:
    data = json.loads(read_text(path))
    if not isinstance(data, dict):
        raise ValueError("spec must be a JSON object")
    return data


def read_spec_input(*, spec_path: Path | None = None, flow_path: Path | None = None, restored_spec_path: Path | None = None) -> dict:
    if spec_path and flow_path:
        raise ValueError("provide either spec_path or flow_path, not both")
    if not spec_path and not flow_path:
        raise ValueError("either spec_path or flow_path is required")

    if spec_path:
        return read_json(spec_path)

    flow = read_json(flow_path)
    spec = restore_spec_from_flow(flow)
    if restored_spec_path:
        write_text(restored_spec_path, json.dumps(spec, ensure_ascii=False, indent=2) + "\n")
    return spec


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def safe_rel_path(raw_path: str, field_name: str) -> Path:
    path = Path(str(raw_path or ""))
    if not str(path) or path.is_absolute() or any(part in {"..", ""} for part in path.parts):
        raise ValueError(f"{field_name} must be a safe relative path: {raw_path}")
    return path


def classification_file() -> Path:
    return CLASSIFICATION_FILE


def storage_skills_dir() -> Path:
    return STORAGE_SKILLS_DIR


def as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def non_empty_text(value) -> str:
    return str(value or "").strip()


def to_pascal_case(value: str) -> str:
    tokens = [token for token in re.split(r"[^A-Za-z0-9]+", str(value or "").strip()) if token]
    return "".join(token[0].upper() + token[1:] for token in tokens)


def slugify_name(value: str, default: str = "RestoredSkill") -> str:
    return to_pascal_case(value) or default


def normalize_description(spec: dict) -> str:
    description = str(spec.get("description", "")).strip()
    triggers = [str(t).strip() for t in spec.get("triggers", []) if str(t).strip()]
    if triggers and all(token not in description for token in ("当用户", "触发", "Use when")):
        description = f"{description} 当用户提到{'、'.join(triggers)}等需求时使用此 skill。"
    return description


def normalize_restored_params(items, *, is_input: bool) -> list[dict]:
    params = []
    for item in as_list(items):
        if not isinstance(item, dict):
            continue
        name = non_empty_text(item.get("name"))
        description = non_empty_text(item.get("description")) or ("输入参数" if is_input else "输出参数")
        param = {
            "name": name,
            "type": non_empty_text(item.get("type")) or ("string" if is_input else "json_file"),
            "description": description,
        }
        param["role"] = non_empty_text(item.get("role")) or infer_role(param, is_input)
        if is_input:
            param["required"] = bool(item.get("required", True))
            if "default" in item:
                param["default"] = item["default"]
        params.append(param)
    return params


def flow_task_block(flow: dict) -> dict:
    task = flow.get("task")
    return task if isinstance(task, dict) else {}


def flow_text(flow: dict, *keys: str) -> str:
    task = flow_task_block(flow)
    for key in keys:
        if key.startswith("task."):
            value = task.get(key.split(".", 1)[1])
        else:
            value = flow.get(key)
        text = non_empty_text(value)
        if text:
            return text
    return ""


def flow_list(flow: dict, *keys: str):
    task = flow_task_block(flow)
    for key in keys:
        if key.startswith("task."):
            value = task.get(key.split(".", 1)[1])
        else:
            value = flow.get(key)
        if value:
            return value
    return []


def normalize_restored_scripts(flow: dict) -> list[dict]:
    script_items = []
    primary_script = flow.get("script")
    if isinstance(primary_script, dict) and primary_script.get("path"):
        script_items.append(primary_script)
    for item in as_list(flow.get("scripts")):
        if isinstance(item, dict) and item.get("path"):
            script_items.append(item)
    return script_items


def normalize_processing_steps(flow: dict) -> list[str]:
    steps = [str(step).strip() for step in as_list(flow_list(flow, "processing_steps", "steps")) if str(step).strip()]
    nodes = [node for node in as_list(flow.get("nodes")) if isinstance(node, dict)]
    if nodes:
        node_steps = []
        for node in nodes:
            node_name = non_empty_text(node.get("node_name") or node.get("name"))
            skill_name = non_empty_text(node.get("skill_name"))
            if node_name or skill_name:
                summary = " / ".join(part for part in (node_name, skill_name) if part)
                node_steps.append(f"节点：{summary}")
        steps.extend(node_steps)
    return steps


def normalize_success_evidence(flow: dict):
    return flow.get("success_evidence") or flow.get("validation") or flow.get("output_structure") or {}


def restore_spec_from_flow(flow: dict) -> dict:
    if not isinstance(flow, dict):
        raise ValueError("flow summary must be a JSON object")

    name = slugify_name(flow_text(flow, "skill_name", "name", "task_name", "task.name"))
    title = flow_text(flow, "title", "task_name", "task.name") or name
    name_zh = non_empty_text(flow.get("skill_name_zh") or flow.get("name_zh") or title or name)
    task_description = flow_text(flow, "task_description", "description", "task.description")
    processing_steps = normalize_processing_steps(flow)
    script_items = normalize_restored_scripts(flow)
    references = [item for item in as_list(flow.get("references")) if isinstance(item, dict) and item.get("path")]
    examples = [item for item in as_list(flow.get("examples")) if isinstance(item, dict)]
    success_evidence = normalize_success_evidence(flow)

    description = task_description or f"基于已验证成功的处理流程恢复 {name} skill 草稿。"
    trigger_conditions = [
        "当一次真实处理流程已经跑通，并且用户希望将其封装为可复用 skill 时使用此技能。",
        "当现有技能库无法直接满足需求，但已经通过脚本或步骤成功完成任务，并希望回调式沉淀为 skill 时使用此技能。"
    ]
    if non_empty_text(flow.get("manual_trigger_hint")):
        trigger_conditions.insert(0, non_empty_text(flow["manual_trigger_hint"]))

    metadata = dict(flow.get("metadata") or {})
    metadata.update(
        {
            "restored_from_flow": True,
            "flow_task_name": flow_text(flow, "task_name", "task.name"),
            "flow_success_evidence": success_evidence or {},
        }
    )

    spec = {
        "name": name,
        "name_zh": name_zh,
        "title": title,
        "description": description,
        "version": non_empty_text(flow.get("version")) or "1.0.0",
        "tag": non_empty_text(flow.get("tag")) or "其他",
        "triggers": [item for item in as_list(flow.get("triggers")) if str(item).strip()],
        "trigger_conditions": trigger_conditions,
        "input_params": normalize_restored_params(flow_list(flow, "inputs", "input_params"), is_input=True),
        "output_params": normalize_restored_params(flow_list(flow, "outputs", "output_params"), is_input=False),
        "scripts": script_items,
        "references": references,
        "examples": examples,
        "processing_logic": processing_steps,
        "core_features": [str(item).strip() for item in as_list(flow.get("core_features")) if str(item).strip()],
        "supported_formats": [str(item).strip() for item in as_list(flow.get("supported_formats")) if str(item).strip()],
        "output_structure": flow.get("output_structure") or success_evidence or {},
        "output_examples": flow.get("output_examples") or success_evidence or {},
        "dependencies": [str(item).strip() for item in as_list(flow.get("dependencies")) if str(item).strip()],
        "metadata": metadata,
        "notes": [
            "本 skill 草稿由已验证成功的处理流程恢复生成，建议人工补齐命名、图标与触发表达。",
            "在回调式沉淀链路中，应优先复用已有脚本和成功证据，而不是重新手写实现。",
        ],
    }
    return spec


def parse_classification_sections(text: str) -> list[tuple[str, list[tuple[str, str]]]]:
    sections: list[tuple[str, list[tuple[str, str]]]] = []
    current_name = ""
    current_items: list[tuple[str, str]] = []
    item_pattern = re.compile(r"^- \*\*(.+?)\*\*: (.+)$")

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            if current_name:
                sections.append((current_name, current_items))
            current_name = line[3:].strip()
            current_items = []
            continue
        match = item_pattern.match(line)
        if match and current_name:
            current_items.append((match.group(1).strip(), match.group(2).strip()))

    if current_name:
        sections.append((current_name, current_items))
    return sections


def load_classification_sections() -> list[tuple[str, list[tuple[str, str]]]]:
    path = classification_file()
    if not path.exists():
        return []
    return parse_classification_sections(read_text(path))


def known_classifications(sections: Iterable[tuple[str, list[tuple[str, str]]]]) -> set[str]:
    return {name for name, _ in sections if name}


def category_icon_filename(classification: str) -> str:
    return CLASSIFICATION_ICON_ALIASES.get(classification, DEFAULT_CATEGORY_ICON)


def infer_classification(spec: dict) -> str:
    sections = load_classification_sections()
    available = known_classifications(sections)
    candidates = [
        non_empty_text(spec.get("classification")),
        non_empty_text(spec.get("classification_name")),
        non_empty_text(spec.get("tag")),
    ]
    for candidate in candidates:
        if candidate in available:
            return candidate
        mapped = TAG_TO_CLASSIFICATION.get(candidate)
        if mapped and (not available or mapped in available):
            return mapped
    return DEFAULT_CATEGORY if DEFAULT_CATEGORY in available or not available else sorted(available)[0]


def normalize_param(param: dict, *, is_input: bool) -> dict:
    item = dict(param)
    item["name"] = str(item.get("name", "")).strip()
    item["type"] = str(item.get("type", "string")).strip()
    item["description"] = str(item.get("description", "")).strip()
    item["role"] = item.get("role") or infer_role(item, is_input)
    if is_input:
        item["required"] = bool(item.get("required", False))
    return item


def is_path_like_param(param: dict) -> bool:
    param_type = str(param.get("type", "")).strip().lower()
    name = str(param.get("name", "")).strip().lower()
    description = str(param.get("description", "")).strip().lower()
    if param_type in PATH_LIKE_PARAM_TYPES:
        return True
    if PATH_LIKE_NAME_RE.search(name):
        return True
    return any(token in description for token in PATH_LIKE_DESCRIPTION_HINTS)


def looks_like_config_param(param: dict) -> bool:
    name = str(param.get("name", "")).strip().lower()
    description = str(param.get("description", "")).strip().lower()
    if CONFIG_HINT_RE.search(name):
        return True
    config_description_hints = (
        "输出格式",
        "输入格式",
        "格式类型",
        "阈值",
        "上限",
        "下限",
        "数量限制",
        "模式",
        "配置",
        "选项",
        "format",
        "threshold",
        "limit",
        "mode",
        "config",
        "option",
        "flag",
    )
    return any(token in description for token in config_description_hints)


def infer_role(param: dict, is_input: bool) -> str:
    name = str(param.get("name", "")).lower()
    is_path_like = is_path_like_param(param)
    if not is_input:
        return "output_data" if is_path_like else "data"
    if looks_like_config_param(param) and not is_path_like:
        return "data"
    if is_path_like:
        if OUTPUT_HINT_RE.search(name):
            return "output_data"
        if INPUT_HINT_RE.search(name):
            return "input_data"
        return "input_data"
    return "data"


def validate_spec(spec: dict) -> None:
    name = str(spec.get("name", "")).strip()
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        raise ValueError("spec.name must be a safe folder name")
    if len(name) > 128:
        raise ValueError("spec.name is too long for PiFlow use")
    if not normalize_description(spec):
        raise ValueError("spec.description is required")

    for field_name, is_input in (("input_params", True), ("output_params", False)):
        params = spec.get(field_name, [])
        if not isinstance(params, list):
            raise ValueError(f"spec.{field_name} must be a list")
        for index, raw in enumerate(params):
            if not isinstance(raw, dict):
                raise ValueError(f"spec.{field_name}[{index}] must be an object")
            param = normalize_param(raw, is_input=is_input)
            for key in ("name", "type", "description"):
                if not param[key]:
                    raise ValueError(f"spec.{field_name}[{index}] missing {key}")
            if is_input and "required" not in raw:
                raise ValueError(f"spec.{field_name}[{index}] missing required")
            if param["role"] not in PARAM_ROLES:
                raise ValueError(f"spec.{field_name}[{index}].role must be one of {sorted(PARAM_ROLES)}")
            if not is_input and param["role"] == "output_data":
                name = param["name"].lower()
                param_type = param["type"].lower()
                if name.endswith(("path", "dir", "file")) and param_type in NON_PATH_SCALAR_TYPES:
                    raise ValueError(
                        f"spec.{field_name}[{index}] '{param['name']}' is a path-like output parameter "
                        f"but declares scalar type '{param['type']}'; use a file-like type "
                        f"(e.g. text_file / json_file / directory)"
                    )


def normalize_spec(spec: dict) -> dict:
    normalized = dict(spec)
    if not spec.get("preserve_name"):
        normalized["name"] = slugify_name(spec.get("name"), default="")
        if not normalized["name"]:
            raise ValueError("spec.name must contain ASCII letters or digits")
    validate_spec(normalized)
    normalized["description"] = normalize_description(spec)
    normalized["version"] = str(spec.get("version", "1.0.0"))
    normalized["name_zh"] = non_empty_text(spec.get("name_zh") or spec.get("title_zh"))
    normalized["display_name_en"] = non_empty_text(spec.get("display_name_en")) or to_pascal_case(normalized["name"])
    normalized["input_params"] = [normalize_param(p, is_input=True) for p in spec.get("input_params", [])]
    normalized["output_params"] = [normalize_param(p, is_input=False) for p in spec.get("output_params", [])]
    normalized["script_path"] = str(spec.get("script_path") or first_script_path(spec))
    normalized["command"] = str(spec.get("command") or command_from_spec(normalized)).strip()
    normalized["classification"] = infer_classification(normalized)
    return normalized


def build_rewrite_followup_suggestion(*, skill_name: str, skill_dir: str, rewrite_followup_hint: str = "") -> dict:
    message = non_empty_text(rewrite_followup_hint) or (
        "如果用户在 skill 生成完成后又提供了新的成功流程，可以询问是否要以新的流程为指引继续改写当前 skill。"
    )
    return {
        "skill_name": skill_name,
        "skill_dir": skill_dir,
        "message": message,
        "command": (
            f"python scripts/rewrite_piflow_skill.py --skill-dir {skill_dir} "
            "--flow path/to/new-flow-summary.json --restored-spec-out artifacts/rewrite-spec.json"
        ),
        "reference": "references/rewrite_followup_internal.md",
    }


def first_script_path(spec: dict) -> str:
    script = spec.get("script")
    if isinstance(script, dict) and script.get("path"):
        return str(script["path"])
    scripts = spec.get("scripts") or []
    if scripts and isinstance(scripts[0], dict) and scripts[0].get("path"):
        return str(scripts[0]["path"])
    return ""


def command_from_spec(spec: dict) -> str:
    script_path = spec.get("script_path") or first_script_path(spec)
    if not script_path:
        return ""
    tokens = ["python", script_path]
    for param in spec.get("input_params", []):
        name = param["name"]
        token = f"--{name} <{name}>"
        tokens.append(token if param.get("required") else f"[{token}]")
    return " ".join(tokens)


def command_template(spec: dict) -> list[str]:
    explicit = spec.get("command_template")
    if isinstance(explicit, list) and explicit:
        tokens = [str(item) for item in explicit]
    else:
        tokens = ["python", "{script_path}"] if spec.get("script_path") else []

    input_params = spec.get("input_params", [])
    output_params = spec.get("output_params", [])
    script_flags = script_cli_flags(spec)
    tokens = repair_command_template(tokens, input_params, script_flags)
    tokens = repair_command_template(tokens, output_data_params(output_params), script_flags, enforce_script=False)
    validate_command_template_contract(tokens, input_params, output_params)
    return tokens


def output_data_params(params: list[dict]) -> list[dict]:
    return [
        param
        for param in params or []
        if str(param.get("role", "")).strip().lower() == "output_data"
    ]


def script_cli_flags(spec: dict) -> set[str] | None:
    """Return flags declared by the entry script's argparse, or None when unknown.

    None means the entry script is generated from the template, which always
    declares every input parameter, so the contract can be repaired safely.
    """
    script = spec.get("script")
    if not isinstance(script, dict):
        return None
    content = script.get("content")
    if not content and script.get("source"):
        try:
            source = resolve_source_path(script["source"])
            if source.is_file():
                content = read_text(source)
        except Exception:
            content = None
    if not content:
        return None
    try:
        tree = ast.parse(str(content))
    except SyntaxError:
        return None

    flags: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_argument"
        ):
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    if arg.value.startswith("-"):
                        flags.add(arg.value.lstrip("-"))
    return flags


def _flag_key(name: str) -> str:
    return name.replace("_", "").replace("-", "").lower()


def repair_command_template(
    tokens: list[str],
    params: list[dict],
    script_flags: set[str] | None,
    *,
    enforce_script: bool = True,
) -> list[str]:
    """Make command_template agree with the declared parameters.

    Missing ``--name`` / ``{name}`` tokens are appended (or inserted) instead of
    aborting the whole generation. When the entry script declares the same flag
    with a different spelling (camelCase vs snake_case), that is a real
    inconsistency and is reported so the planner can repair its spec.
    """
    flags = script_flags or set()
    flags_by_key = {_flag_key(flag): flag for flag in flags}
    repaired = list(tokens)
    for param in params or []:
        name = str(param.get("name", "")).strip()
        if not name:
            continue
        option = f"--{name}"
        placeholder = f"{{{name}}}"
        if option not in repaired:
            if enforce_script and script_flags is not None:
                near_match = flags_by_key.get(_flag_key(name))
                if near_match and near_match != name:
                    raise ValueError(
                        f"parameter '{name}' uses a different spelling from the entry script flag "
                        f"'--{near_match}'; keep name, command_template and script argparse consistent"
                    )
            repaired.extend([option, placeholder])
            continue
        if placeholder not in repaired:
            repaired.insert(repaired.index(option) + 1, placeholder)
    return repaired


def validate_command_template_contract(
    tokens: list[str],
    input_params: list[dict],
    output_params: list[dict] | None = None,
) -> None:
    token_set = set(tokens)
    for param in input_params or []:
        name = str(param.get("name", "")).strip()
        if not name:
            continue
        option = f"--{name}"
        placeholder = f"{{{name}}}"
        if option not in token_set or placeholder not in token_set:
            raise ValueError(
                f"parameter '{name}' must match command_template tokens "
                f"'{option}' and '{placeholder}'"
            )
    for param in output_params or []:
        name = str(param.get("name", "")).strip()
        if not name:
            continue
        if str(param.get("role", "")).strip().lower() != "output_data":
            continue
        option = f"--{name}"
        placeholder = f"{{{name}}}"
        if option not in token_set or placeholder not in token_set:
            raise ValueError(
                f"output parameter '{name}' must match command_template tokens "
                f"'{option}' and '{placeholder}'"
            )


def validate_runtime_command_contract(skill_json_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from piflow_engine.cn.piflow.engine.local.command_invocation_parser import CommandInvocationParser
    from piflow_engine.cn.piflow.engine.local.resolver import FileBundleResolver

    resolver = FileBundleResolver()
    spec = resolver.resolve(str(skill_json_path.resolve()))
    CommandInvocationParser(spec)


def yaml_scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if text and re.fullmatch(r"[A-Za-z0-9_./:@+\-]+", text) and text.lower() not in {"true", "false", "null"}:
        return text
    return json.dumps(text, ensure_ascii=False)


def yaml_lines(value, indent: int = 0) -> list[str]:
    pad = " " * indent
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                lines.append(f"{pad}{key}:")
                lines.extend(yaml_lines(item, indent + 2))
            else:
                lines.append(f"{pad}{key}: {yaml_scalar(item)}")
        return lines
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, dict):
                lines.append(f"{pad}- name: {yaml_scalar(item.get('name', ''))}")
                for key, val in item.items():
                    if key == "name":
                        continue
                    child = " " * (indent + 2)
                    if isinstance(val, (dict, list)):
                        lines.append(f"{child}{key}:")
                        lines.extend(yaml_lines(val, indent + 4))
                    else:
                        lines.append(f"{child}{key}: {yaml_scalar(val)}")
            else:
                lines.append(f"{pad}- {yaml_scalar(item)}")
        return lines or [f"{pad}[]"]
    return [f"{pad}{yaml_scalar(value)}"]


def frontmatter_params(params: list[dict]) -> list[dict]:
    """Render SKILL.md parameters, keeping name_zh and role for DAG readability.

    Key order: name, name_zh, role, type, required, default, description.
    Extra keys are appended after the canonical order.
    """
    ordered_keys = ("name", "name_zh", "role", "type", "required", "default", "description")
    result = []
    for param in params:
        ordered = {}
        for key in ordered_keys:
            if key in param:
                ordered[key] = param[key]
        for key, value in param.items():
            if key not in ordered:
                ordered[key] = value
        result.append(ordered)
    return result


def frontmatter(spec: dict) -> str:
    data = {
        "name": spec["name"],
        "description": spec["description"],
    }
    if spec.get("name_zh"):
        data["name_zh"] = spec["name_zh"]
    data["version"] = spec["version"]
    for key in ("tag", "allowed-tools", "compatibility", "license", "metadata"):
        src = "allowed_tools" if key == "allowed-tools" and "allowed_tools" in spec else key
        if src in spec:
            data[key] = spec[src]
    data["input_params"] = frontmatter_params(spec["input_params"])
    data["output_params"] = frontmatter_params(spec["output_params"])

    unexpected = set(data) - FRONTMATTER_KEYS
    if unexpected:
        raise ValueError(f"unexpected frontmatter keys: {', '.join(sorted(unexpected))}")
    return "---\n" + "\n".join(yaml_lines(data)) + "\n---\n"


def md_escape(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def param_table(params: list[dict], *, include_required: bool) -> str:
    if not params:
        return "无。"
    if include_required:
        rows = ["| 参数 | 类型 | 必填 | 默认值 | 说明 |", "|------|------|------|--------|------|"]
        for p in params:
            rows.append(
                f"| {md_escape(p['name'])} | {md_escape(p['type'])} | {'是' if p.get('required') else '否'} | {md_escape(p.get('default', '-'))} | {md_escape(p['description'])} |"
            )
    else:
        rows = ["| 参数 | 类型 | 默认值 | 说明 |", "|------|------|--------|------|"]
        for p in params:
            rows.append(
                f"| {md_escape(p['name'])} | {md_escape(p['type'])} | {md_escape(p.get('default', '-'))} | {md_escape(p['description'])} |"
            )
    return "\n".join(rows)


def json_block(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (dict, list)):
        return ["```json", json.dumps(value, ensure_ascii=False, indent=2), "```"]
    text = str(value).strip()
    return [text] if text else []


def add_bullets(lines: list[str], heading: str, items) -> None:
    values = [str(item).strip() for item in as_list(items) if str(item).strip()]
    if values:
        lines.extend([f"## {heading}", "", *[f"- {item}" for item in values], ""])


def add_text(lines: list[str], heading: str, content) -> None:
    block = json_block(content)
    if block:
        lines.extend([f"## {heading}", "", *block, ""])


def dependency_install_lines(dependencies) -> list[str]:
    packages: list[str] = []
    for item in as_list(dependencies):
        text = str(item).strip().strip("`")
        if not text:
            continue
        lowered = text.lower()
        if lowered.startswith("python "):
            continue
        if "pip install" in lowered:
            packages.append(text.split("pip install", 1)[1].strip())
            continue
        if re.fullmatch(r"[A-Za-z0-9_.-]+", text):
            packages.append(text)

    deduped: list[str] = []
    for pkg in packages:
        if pkg and pkg not in deduped:
            deduped.append(pkg)

    if not deduped:
        return []

    command = "pip install " + " ".join(deduped)
    return ["## 安装依赖", "", "```bash", command, "```", ""]


def render_examples(examples) -> list[str]:
    if not examples:
        return []
    lines = ["## 示例", ""]
    for example in examples:
        if not isinstance(example, dict):
            lines.extend([str(example).strip(), ""])
            continue
        if example.get("title"):
            lines.append(f"### {example['title']}")
        if example.get("description"):
            lines.extend(["", str(example["description"]).strip()])
        if example.get("command"):
            lines.extend(["", "```bash", str(example["command"]).strip(), "```"])
        if example.get("input"):
            lines.extend(["", "输入：", *json_block(example["input"])])
        if example.get("output"):
            lines.extend(["", "输出：", *json_block(example["output"])])
        lines.append("")
    return lines


def render_body(spec: dict) -> str:
    lines = [
        f"# {spec.get('title') or spec['name']} 技能",
        "",
        "## 功能说明",
        "",
        str(spec.get("overview") or spec["description"]).strip(),
        "",
    ]

    triggers = [f"当用户提到“{t}”时优先考虑使用此技能。" for t in spec.get("triggers", [])]
    trigger_lines = []
    if spec.get("tag"):
        trigger_lines.append(f"DAG 类型：{spec['tag']}")
    trigger_lines.extend(triggers)
    trigger_lines.extend(str(t).strip() for t in as_list(spec.get("trigger_conditions")) if str(t).strip())
    add_bullets(lines, "触发条件", trigger_lines)

    add_bullets(lines, "核心功能", spec.get("core_features"))
    add_bullets(lines, "处理逻辑", spec.get("processing_logic"))
    add_bullets(lines, "支持的文件格式", spec.get("supported_formats"))

    if spec.get("command"):
        lines.extend(["## 使用方法", "", "```bash", spec["command"], "```", ""])

    lines.extend([
        "## 参数说明",
        "",
        param_table(spec["input_params"], include_required=True),
        "",
        "## 输出参数",
        "",
        param_table(spec["output_params"], include_required=False),
        "",
    ])

    lines.extend(render_examples(spec.get("examples")))
    add_text(lines, "输入格式", spec.get("input_format"))
    add_text(lines, "输出结构", spec.get("output_structure"))
    if not spec.get("output_structure"):
        add_text(lines, "输出格式", spec.get("output_format"))
    add_text(lines, "输出示例", spec.get("output_examples"))

    refs = [str(item["path"]) for item in as_list(spec.get("references")) if isinstance(item, dict) and item.get("path")]
    add_bullets(lines, "参考资料", [f"需要详细规则或字段说明时读取 `{path}`。" for path in refs])
    add_text(lines, "实现说明", spec.get("implementation") or spec.get("implementation_notes"))
    add_bullets(lines, "依赖", spec.get("dependencies"))
    lines.extend(dependency_install_lines(spec.get("dependencies")))

    for section in as_list(spec.get("body_sections")):
        if isinstance(section, dict):
            add_text(lines, section.get("heading", "说明"), section.get("content", ""))
        else:
            add_text(lines, "说明", section)

    notes = spec.get("notes") or [
        "所有中文内容按 UTF-8 处理。",
        "调用脚本时只传入用户明确提供或有默认值的参数。",
        "输出文件路径应写入 PiFlow 工作区可访问的位置。",
    ]
    add_bullets(lines, "注意事项", notes)
    return "\n".join(lines).rstrip() + "\n"


def render_skill_json(spec: dict) -> str:
    data = {
        "name": spec["name"],
        "display_name_en": spec.get("display_name_en") or to_pascal_case(spec["name"]),
        "version": spec["version"],
        "description": spec["description"],
        "language": spec.get("language") or ("python" if spec.get("script_path", "").endswith(".py") else ""),
        "script_path": spec.get("script_path", ""),
        "entrypoint": spec.get("entrypoint") or (f"python {spec['script_path']}" if spec.get("script_path") else ""),
        "input_params": spec["input_params"],
        "output_params": spec["output_params"],
    }
    if spec.get("name_zh"):
        data["name_zh"] = spec["name_zh"]
    data["command_template"] = command_template(spec)
    if spec.get("tag"):
        data["tag"] = spec["tag"]
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def skill_display_description(spec: dict) -> str:
    return non_empty_text(spec.get("title_zh") or spec.get("name_zh") or spec.get("title") or spec["name"])


def update_classification_registry(spec: dict) -> None:
    path = classification_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    sections = load_classification_sections()
    section_name = spec["classification"]
    skill_name = spec["name"]
    description = skill_display_description(spec)

    if not sections:
        sections = [(section_name, [])]

    target_index = None
    for index, (name, _) in enumerate(sections):
        if name == section_name:
            target_index = index
            break
    if target_index is None:
        sections.append((section_name, []))
        target_index = len(sections) - 1

    # Remove existing registrations so the skill only appears once.
    cleaned_sections: list[tuple[str, list[tuple[str, str]]]] = []
    for name, items in sections:
        filtered = [(existing_name, existing_desc) for existing_name, existing_desc in items if existing_name != skill_name]
        cleaned_sections.append((name, filtered))
    sections = cleaned_sections

    section_items = list(sections[target_index][1])
    section_items.append((skill_name, description))
    section_items.sort(key=lambda item: item[0].lower())
    sections[target_index] = (section_name, section_items)

    lines: list[str] = []
    for index, (name, items) in enumerate(sections):
        if index:
            lines.append("")
        lines.append(f"## {name}")
        for item_name, item_desc in items:
            lines.append(f"- **{item_name}**: {item_desc}")
    write_text(path, "\n".join(lines).rstrip() + "\n")


def sync_storage_skill_icon(skill_dir: Path, spec: dict) -> None:
    storage_dir = storage_skills_dir()
    storage_dir.mkdir(parents=True, exist_ok=True)

    skill_icon = skill_dir / "assets" / "icon.png"
    if skill_icon.exists():
        shutil.copy2(skill_icon, storage_dir / f"{spec['name']}.png")

    section_name = spec["classification"]
    category_icon_path = storage_dir / category_icon_filename(section_name)
    if category_icon_path.exists():
        return

    alias_path = storage_dir / DEFAULT_CATEGORY_ICON
    if alias_path.exists():
        shutil.copy2(alias_path, category_icon_path)
        return

    fallback = storage_dir / DEFAULT_CATEGORY_ICON
    if fallback.exists():
        shutil.copy2(fallback, category_icon_path)


def backup_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.__backup__")


def prepare_file_backup(path: Path) -> Path | None:
    backup = backup_path(path)
    if backup.exists():
        if backup.is_dir():
            shutil.rmtree(backup)
        else:
            backup.unlink()

    if path.exists():
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        return backup
    return None


def restore_file_backup(path: Path, backup: Path | None) -> None:
    if path.exists():
        path.unlink()
    if backup and backup.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(backup), str(path))


def cleanup_file_backup(backup: Path | None) -> None:
    if backup and backup.exists():
        backup.unlink()


def resource_items(spec: dict, key: str) -> list[dict]:
    value = spec.get(key)
    if not value:
        return []
    items = [value] if isinstance(value, dict) else value
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError(f"spec.{key} must be an object or list of objects")
    return items


def copy_or_write(skill_dir: Path, item: dict, field_name: str, fallback_content: str | None = None) -> None:
    rel_path = safe_rel_path(item.get("path"), field_name)
    target = skill_dir / rel_path
    if item.get("source"):
        source = resolve_source_path(item["source"])
        if source.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            return
    if "content" in item or fallback_content is not None:
        write_text(target, str(item.get("content", fallback_content)))
        return
    if item.get("source"):
        raise FileNotFoundError(f"{field_name} source not found: {source}")
    raise ValueError(f"{field_name} item requires source or content: {item.get('path')}")


def script_template(spec: dict) -> str:
    lines = [
        "#!/usr/bin/env python3",
        "import argparse",
        "",
        "",
        "def main():",
        f"    parser = argparse.ArgumentParser(description={json.dumps(spec['description'], ensure_ascii=False)})",
    ]
    for param in spec["input_params"]:
        default = "" if "default" not in param else f", default={json.dumps(param['default'], ensure_ascii=False)}"
        lines.append(
            f"    parser.add_argument('--{param['name']}', required={str(bool(param.get('required')))}, help={json.dumps(param['description'], ensure_ascii=False)}{default})"
        )
    lines.extend([
        "    args = parser.parse_args()",
        "    _ = args",
        f"    raise NotImplementedError({json.dumps('Implement ' + spec['name'] + ' operator logic here.', ensure_ascii=False)})",
        "",
        "",
        'if __name__ == "__main__":',
        "    main()",
        "",
    ])
    return "\n".join(lines)


def write_resources(skill_dir: Path, spec: dict) -> None:
    if spec.get("icon") or spec.get("assets"):
        (skill_dir / "assets").mkdir(parents=True, exist_ok=True)
    if spec.get("icon"):
        icon = resolve_source_path(spec["icon"])
        if not icon.exists():
            raise FileNotFoundError(f"icon not found: {spec['icon']}")
        shutil.copy2(icon, skill_dir / "assets" / "icon.png")

    if isinstance(spec.get("script"), dict) and spec["script"].get("path"):
        copy_or_write(skill_dir, spec["script"], "script", script_template(spec))
    for item in resource_items(spec, "scripts"):
        copy_or_write(skill_dir, item, "scripts", script_template(spec))
    for key in ("references", "assets"):
        for item in resource_items(spec, key):
            copy_or_write(skill_dir, item, key)


def generate_skill_files(spec: dict, output_root: Path, overwrite: bool) -> dict:
    spec = normalize_spec(spec)
    skill_dir = output_root / spec["name"]
    backup_dir: Path | None = None

    if skill_dir.exists():
        if not overwrite:
            raise FileExistsError(f"skill already exists: {skill_dir}")
        backup_dir = skill_dir.with_name(f"{skill_dir.name}.__backup__")
        if backup_dir.exists():
            shutil.rmtree(backup_dir)
        shutil.move(str(skill_dir), str(backup_dir))

    try:
        skill_dir.mkdir(parents=True)

        write_text(skill_dir / "SKILL.md", frontmatter(spec) + "\n" + render_body(spec))
        write_resources(skill_dir, spec)
        if spec.get("skill_json", True):
            skill_json_path = skill_dir / "skill.json"
            write_text(skill_json_path, render_skill_json(spec))
            validate_runtime_command_contract(skill_json_path)
    except Exception:
        if skill_dir.exists():
            shutil.rmtree(skill_dir)
        if backup_dir and backup_dir.exists():
            shutil.move(str(backup_dir), str(skill_dir))
        raise

    if backup_dir and backup_dir.exists():
        shutil.rmtree(backup_dir)

    return {
        "skill_dir": workspace_relative_path(skill_dir),
        "skill_md": workspace_relative_path(skill_dir / "SKILL.md"),
        "skill_json": workspace_relative_path(skill_dir / "skill.json") if spec.get("skill_json", True) else "",
    }


def register_skill_artifacts(spec: dict, skill_dir: Path) -> dict:
    spec = normalize_spec(spec)
    classification_backup: Path | None = None
    skill_icon_backup: Path | None = None
    category_icon_backup: Path | None = None

    classification_path = classification_file()
    storage_dir = storage_skills_dir()
    skill_icon_path = storage_dir / f"{spec['name']}.png"
    category_icon_path = storage_dir / category_icon_filename(spec["classification"])

    try:
        classification_backup = prepare_file_backup(classification_path)
        skill_icon_backup = prepare_file_backup(skill_icon_path)
        category_icon_backup = prepare_file_backup(category_icon_path)

        update_classification_registry(spec)
        sync_storage_skill_icon(skill_dir, spec)
    except Exception:
        restore_file_backup(classification_path, classification_backup)
        restore_file_backup(skill_icon_path, skill_icon_backup)
        restore_file_backup(category_icon_path, category_icon_backup)
        raise

    cleanup_file_backup(classification_backup)
    cleanup_file_backup(skill_icon_backup)
    cleanup_file_backup(category_icon_backup)

    return {
        "classification_file": str(classification_path),
        "skill_icon_path": str(skill_icon_path),
        "category_icon_path": str(category_icon_path),
    }


def register_generated_dag_skill(skill_dir: Path, publisher_id: str | None = None) -> dict:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from runtime.skill_manage import update_generated_dag_skills_in_database

    result = update_generated_dag_skills_in_database(skill_dir=skill_dir, publisher_id=publisher_id)
    skills = result.get("skills", []) if isinstance(result, dict) else []
    first_skill = skills[0] if skills else {}
    return {
        "dag_skill_registration_count": result.get("count", 0) if isinstance(result, dict) else 0,
        "dag_skill_id": first_skill.get("skill_id"),
    }


def get_existing_skill_publisher(skill_name: str) -> str | None:
    """Look up an active DAG skill name without exposing this policy to runtime."""
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from database.postgres import get_connection

    with closing(get_connection()) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT publisher FROM dag_skills
                WHERE skill_name = %s AND is_deleted = 0
                ORDER BY CASE WHEN publisher = 'COMMUNITY' THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (skill_name,),
            )
            row = cursor.fetchone()
    return str(row[0]).upper() if row else None


def community_name_followup(skill_name: str) -> dict:
    return {
        "followup_prompt": (
            f"DAG skills 库中已有 publisher=COMMUNITY 的 skill_name `{skill_name}`，不得覆盖或复用该名称。"
            "请对当前待生成产物做全局改名：同时修改 name、name_zh（如需要）、目录名、script.path、"
            "script_path、entrypoint 和所有 name 相关引用。新 name 必须是不同的安全英文名称。"
        )
    }


def register_generating_skill(thread_id: str, skill_name: str, skill_dir: Path) -> dict | None:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from runtime.skill_manage import upsert_generating_skill

    return upsert_generating_skill(
        skill_name,
        workspace_relative_path(skill_dir),
        thread_id=thread_id,
    )


def validate_generated_skill(skill_dir: Path) -> None:
    """Run files-only validation on a freshly generated skill directory.

    Raises RuntimeError with a human-readable message when validation fails.
    """
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from validate_piflow_skill import validate

    ok, message = validate(skill_dir, mode="files-only")
    if not ok:
        raise RuntimeError(f"skill validation failed: {message}")


def build_usage(spec: dict) -> dict:
    """Build a user-facing invocation summary for the success receipt."""
    inputs = spec.get("input_params", [])
    by_name = {param["name"]: param for param in [*inputs, *spec.get("output_params", [])]}
    example_tokens: list[str] = []
    for token in command_template(spec):
        if token.startswith("{") and token.endswith("}"):
            key = token[1:-1]
            if key == "script_path":
                example_tokens.append(str(spec.get("script_path") or ""))
                continue
            param = by_name.get(key, {})
            default = param.get("default")
            if default not in (None, ""):
                example_tokens.append(str(default))
            else:
                example_tokens.append(f"<{param.get('name_zh') or key}>")
            continue
        example_tokens.append(token)

    def summarize(params: list[dict], *, is_input: bool) -> list[dict]:
        rows = []
        for param in params:
            row = {
                "name": param.get("name", ""),
                "name_zh": param.get("name_zh", ""),
                "type": param.get("type", ""),
                "description": param.get("description", ""),
            }
            if is_input:
                row["required"] = bool(param.get("required", False))
                row["default"] = param.get("default", "")
            rows.append(row)
        return rows

    return {
        "name": str(spec.get("name") or ""),
        "name_zh": str(spec.get("name_zh") or ""),
        "description": str(spec.get("description") or ""),
        "command_example": " ".join(example_tokens),
        "entrypoint": str(spec.get("entrypoint") or spec.get("script_path") or ""),
        "input_params": summarize(inputs, is_input=True),
        "output_params": summarize(spec.get("output_params", []), is_input=False),
        "required_software": str(spec.get("required_software") or ""),
    }


def generate(spec: dict, output_root: Path, overwrite: bool, thread_id: str | None = None, user_id: str | None = None) -> dict:
    spec = normalize_spec(spec)

    existing_publisher = None
    try:
        existing_publisher = get_existing_skill_publisher(spec["name"])
    except Exception:
        # 数据库不可用时跳过冲突检查，不要阻塞生成
        existing_publisher = None

    if existing_publisher == "COMMUNITY":
        return community_name_followup(spec["name"])
    if existing_publisher == "PRIVATE":
        overwrite = True

    file_result = generate_skill_files(spec, output_root, overwrite)
    skill_dir = output_root / spec["name"]

    # Validate freshly generated files before touching global registries
    try:
        validate_generated_skill(skill_dir)
    except Exception:
        if skill_dir.exists():
            shutil.rmtree(skill_dir)
        raise

    registration_result = register_skill_artifacts(spec, skill_dir)
    dag_skill_result = register_generated_dag_skill(skill_dir, publisher_id=user_id)
    generating_skill = None
    if thread_id:
        try:
            generating_skill = register_generating_skill(thread_id, spec["name"], skill_dir)
        except Exception:
            # 临时库写入失败不应阻断主链路
            generating_skill = None

    followup = build_rewrite_followup_suggestion(
        skill_name=spec["name"],
        skill_dir=file_result["skill_dir"],
        rewrite_followup_hint=non_empty_text(spec.get("rewrite_followup_hint")),
    )
    return {
        **file_result,
        **registration_result,
        **dag_skill_result,
        "generating_skill": generating_skill,
        "rewrite_followup_suggestion": followup,
        "usage": build_usage(spec),
    }


def main():
    parser = argparse.ArgumentParser(description="Generate a PiFlow-compatible skill from a UTF-8 JSON spec.")
    parser.add_argument("--spec", help="UTF-8 JSON spec path")
    parser.add_argument("--flow", help="UTF-8 JSON successful workflow summary path")
    parser.add_argument("--restored-spec-out", help="Optional path to write restored spec when using --flow")
    parser.add_argument("--output-root", default=DEFAULT_OUTPUT_ROOT, help="Skill output root relative to workspace")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--thread-id", help="Chat thread ID used to record the generated skill into generating_skills")
    parser.add_argument("--user-id", help="Creator user id recorded as dag_skills.publisher_id")
    args = parser.parse_args()

    spec = read_spec_input(
        spec_path=resolve_source_path(args.spec) if args.spec else None,
        flow_path=resolve_source_path(args.flow) if args.flow else None,
        restored_spec_path=resolve_source_path(args.restored_spec_out) if args.restored_spec_out else None,
    )
    result = generate(spec, resolve_output_root(args.output_root), args.overwrite, args.thread_id, args.user_id)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
