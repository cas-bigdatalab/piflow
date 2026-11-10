#!/usr/bin/env python3
import argparse
import json
import re
import sys
from pathlib import Path


try:
    import yaml
except ImportError:
    yaml = None

from generate_piflow_skill import validate_runtime_command_contract


ALLOWED_KEYS = {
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
PATH_LIKE_SUFFIXES = ("path", "dir", "file")
PROJECT_ROOT = Path(__file__).resolve().parents[4]
CLASSIFICATION_FILE = PROJECT_ROOT / "docs" / "skill分类.txt"
STORAGE_SKILLS_DIR = PROJECT_ROOT / "storage" / "skills"
DEFAULT_CATEGORY_ICON = "Other.png"
TAG_ICON_FILENAMES = {
    "清洗": "data-cleansing.png",
    "校验": "quality-control.png",
    "去重": "data-Aggregation.png",
    "格式转换": "simple-data-format.png",
    "标准化": "Mapping & Conversion.png",
    "过滤与筛选": "Text Analysis.png",
    "增强": "data-Aggregation.png",
    "流程控制": "Workflow & Pipeline.png",
    "输出": "Document Processing.png",
    "设计创作": "Design & Creative.png",
    "输入": "Document Processing.png",
    "其他": "Other.png",
}

TEXT_SUFFIXES = {
    ".md",
    ".py",
    ".json",
    ".yaml",
    ".yml",
    ".txt",
    ".csv",
    ".tsv",
}


def fail(message: str) -> tuple[bool, str]:
    return False, message


def read_utf8_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="utf-8-sig")


def load_yaml_file(path: Path) -> tuple[bool, str | dict]:
    if yaml is None:
        return fail("PyYAML is required for validation")
    try:
        text = read_utf8_text(path)
    except UnicodeDecodeError as exc:
        return fail(f"{path} is not valid UTF-8: {exc}")
    try:
        data = yaml.safe_load(text)
    except Exception as exc:
        return fail(f"{path} YAML is invalid: {exc}")
    if not isinstance(data, dict):
        return fail(f"{path} must be a mapping")
    return True, data


def load_frontmatter(skill_md: Path) -> tuple[bool, str | dict]:
    try:
        content = read_utf8_text(skill_md)
    except UnicodeDecodeError as exc:
        return fail(f"SKILL.md is not valid UTF-8: {exc}")

    if not content.startswith("---\n"):
        return fail("SKILL.md must start with YAML frontmatter")

    match = re.match(r"^---\n(.*?)\n---\n?", content, re.DOTALL)
    if not match:
        return fail("SKILL.md frontmatter delimiter is invalid")

    if yaml is None:
        return fail("PyYAML is required for validation")

    try:
        data = yaml.safe_load(match.group(1))
    except Exception as exc:
        return fail(f"frontmatter YAML is invalid: {exc}")

    if not isinstance(data, dict):
        return fail("frontmatter must be a mapping")
    return True, data


def validate_params(params, field_name: str) -> tuple[bool, str]:
    if params is None:
        return True, "ok"
    if not isinstance(params, list):
        return fail(f"{field_name} must be a list")
    seen = set()
    for index, item in enumerate(params):
        if not isinstance(item, dict):
            return fail(f"{field_name}[{index}] must be a mapping")
        for required_key in ("name", "type", "description"):
            if required_key not in item or not str(item[required_key]).strip():
                return fail(f"{field_name}[{index}] missing {required_key}")
        name = str(item["name"])
        if name in seen:
            return fail(f"{field_name}[{index}] duplicates parameter name: {name}")
        seen.add(name)
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            return fail(f"{field_name}[{index}] has unsafe parameter name: {name}")
        if field_name == "input_params":
            if "required" not in item:
                return fail(f"{field_name}[{index}] missing required")
            if not isinstance(item["required"], bool):
                return fail(f"{field_name}[{index}].required must be boolean")
        if "role" in item and item["role"] not in {"input_data", "output_data", "data"}:
            return fail(f"{field_name}[{index}].role is invalid: {item['role']}")
        if "name_zh" in item and (not isinstance(item["name_zh"], str) or not item["name_zh"].strip()):
            return fail(f"{field_name}[{index}].name_zh must be a non-empty string when present")
        if field_name == "output_params" and str(item.get("role", "")).lower() == "output_data":
            # 路径类输出参数不能声明成整型/布尔/列表等标量类型，
            # 否则运行时无法把它解析成文件路径。
            normalized_type = str(item.get("type", "")).strip().lower()
            if name.lower().endswith(PATH_LIKE_SUFFIXES) and normalized_type in NON_PATH_SCALAR_TYPES:
                return fail(
                    f"{field_name}[{index}] path-like output parameter '{name}' declares scalar "
                    f"type '{item.get('type')}'; use a file-like type "
                    f"(e.g. text_file / json_file / directory)"
                )
    return True, "ok"


def load_json_file(path: Path) -> tuple[bool, str | dict]:
    try:
        text = read_utf8_text(path)
    except UnicodeDecodeError as exc:
        return fail(f"{path} is not valid UTF-8: {exc}")
    try:
        data = json.loads(text)
    except Exception as exc:
        return fail(f"{path} JSON is invalid: {exc}")
    if not isinstance(data, dict):
        return fail(f"{path} must be a JSON object")
    return True, data


def validate_text_files_utf8(skill_dir: Path) -> tuple[bool, str]:
    for path in skill_dir.rglob("*"):
        if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES:
            try:
                read_utf8_text(path)
            except UnicodeDecodeError as exc:
                return fail(f"{path.relative_to(skill_dir)} is not valid UTF-8: {exc}")
    return True, "ok"


def validate_classification_registry(skill_dir: Path, frontmatter: dict) -> tuple[bool, str]:
    if not CLASSIFICATION_FILE.exists():
        return True, "ok"

    try:
        content = read_utf8_text(CLASSIFICATION_FILE)
    except UnicodeDecodeError:
        return True, "ok"

    pattern = re.compile(rf"^- \*\*{re.escape(frontmatter['name'])}\*\*: ", re.MULTILINE)
    if not pattern.search(content):
        print(f"warning: docs/skill分类.txt missing registration for {frontmatter['name']}", file=sys.stderr)
    return True, "ok"


def validate_storage_icon(skill_dir: Path, frontmatter: dict) -> tuple[bool, str]:
    icon = STORAGE_SKILLS_DIR / f"{skill_dir.name}.png"
    category_icon_name = TAG_ICON_FILENAMES.get(frontmatter.get("tag", "其他"), DEFAULT_CATEGORY_ICON)
    category_icon = STORAGE_SKILLS_DIR / category_icon_name
    if not icon.exists() and not category_icon.exists():
        return fail(f"storage icon not found for skill or tag: {icon.name}, {category_icon.name}")
    return True, "ok"


def validate_resource_layout(skill_dir: Path) -> tuple[bool, str]:
    for dirname in ("scripts", "references", "assets", "agents"):
        path = skill_dir / dirname
        if path.exists() and not path.is_dir():
            return fail(f"{dirname} must be a directory")

    for path in skill_dir.rglob("*"):
        if path.is_file() and path.name.lower() in {
            "readme.md",
            "installation_guide.md",
            "quick_reference.md",
            "changelog.md",
        }:
            return fail(f"extraneous documentation file is not allowed: {path.relative_to(skill_dir)}")
    return True, "ok"


def validate_skill_json(skill_dir: Path, frontmatter: dict) -> tuple[bool, str]:
    skill_json = skill_dir / "skill.json"
    if not skill_json.exists():
        return True, "ok"

    ok, data_or_message = load_json_file(skill_json)
    if not ok:
        return False, str(data_or_message)
    data = data_or_message

    for key in ("name", "version", "description", "language", "script_path", "entrypoint", "input_params", "output_params"):
        if key not in data:
            return fail(f"skill.json missing {key}")

    if data["name"] != frontmatter["name"]:
        return fail("skill.json name must match SKILL.md frontmatter name")

    if "version" in frontmatter and str(data["version"]) != str(frontmatter["version"]):
        return fail("skill.json version must match SKILL.md frontmatter version")

    script_path = str(data.get("script_path") or "")
    if script_path:
        target = skill_dir / script_path
        if not target.exists():
            return fail(f"skill.json script_path target does not exist: {script_path}")

    entrypoint = str(data.get("entrypoint") or "")
    if script_path and script_path not in entrypoint:
        return fail("skill.json entrypoint should include script_path")

    for field_name in ("input_params", "output_params"):
        params = data.get(field_name)
        if not isinstance(params, list):
            return fail(f"skill.json {field_name} must be a list")
        for index, item in enumerate(params):
            if not isinstance(item, dict):
                return fail(f"skill.json {field_name}[{index}] must be a mapping")
            for key in ("name", "role", "type", "description"):
                if key not in item or not str(item[key]).strip():
                    return fail(f"skill.json {field_name}[{index}] missing {key}")
            if item["role"] not in {"input_data", "output_data", "data"}:
                return fail(f"skill.json {field_name}[{index}].role is invalid")
            if field_name == "input_params" and "required" not in item:
                return fail(f"skill.json {field_name}[{index}] missing required")

    command_template = data.get("command_template")
    if command_template is not None:
        if not isinstance(command_template, list) or not all(isinstance(item, str) for item in command_template):
            return fail("skill.json command_template must be a list of strings")
        token_set = set(command_template)
        for item in data.get("input_params", []):
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            option = f"--{name}"
            placeholder = f"{{{name}}}"
            if option not in token_set or placeholder not in token_set:
                return fail(
                    f"parameter '{name}' must match command_template tokens "
                    f"'{option}' and '{placeholder}'"
                )
        for item in data.get("output_params", []):
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            if str(item.get("role", "")).strip().lower() != "output_data":
                continue
            option = f"--{name}"
            placeholder = f"{{{name}}}"
            if option not in token_set or placeholder not in token_set:
                return fail(
                    f"output parameter '{name}' must match command_template tokens "
                    f"'{option}' and '{placeholder}'"
                )
        try:
            validate_runtime_command_contract(skill_json)
        except Exception as exc:
            return fail(f"skill.json fails PiFlow runtime command parsing: {exc}")

    return True, "ok"


def validate(skill_dir: Path, mode: str = "registered") -> tuple[bool, str]:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.exists():
        return fail("SKILL.md not found")

    ok, data_or_message = load_frontmatter(skill_md)
    if not ok:
        return False, str(data_or_message)
    data = data_or_message

    unexpected = set(data) - ALLOWED_KEYS
    if unexpected:
        return fail(f"unexpected frontmatter keys: {', '.join(sorted(unexpected))}")

    for key in ("name", "description"):
        if key not in data or not isinstance(data[key], str) or not data[key].strip():
            return fail(f"{key} must be a non-empty string")

    for key in ("version", "tag"):
        if key in data and (not isinstance(data[key], str) or not data[key].strip()):
            return fail(f"{key} must be a non-empty string when present")
    if "name_zh" in data and (not isinstance(data["name_zh"], str) or not data["name_zh"].strip()):
        return fail("name_zh must be a non-empty string when present")

    if data["name"] != skill_dir.name:
        return fail(f"frontmatter name must match folder name: {skill_dir.name}")

    if len(data["description"].strip()) < 30:
        return fail("description is too short to be trigger-rich")

    for field_name in ("input_params", "output_params"):
        ok, message = validate_params(data.get(field_name), field_name)
        if not ok:
            return False, message

    for checker in (
        validate_resource_layout,
        validate_text_files_utf8,
    ):
        ok, message = checker(skill_dir)
        if not ok:
            return False, message

    ok, message = validate_skill_json(skill_dir, data)
    if not ok:
        return False, message

    if mode == "registered":
        ok, message = validate_classification_registry(skill_dir, data)
        if not ok:
            return False, message

        ok, message = validate_storage_icon(skill_dir, data)
        if not ok:
            return False, message

    icon = skill_dir / "assets" / "icon.png"
    if not icon.exists():
        print("warning: assets/icon.png not found; PiFlow will use the common icon", file=sys.stderr)

    if mode == "files-only":
        return True, "PiFlow skill files are valid"
    return True, "PiFlow skill is valid"


def main():
    parser = argparse.ArgumentParser(description="Validate a PiFlow-compatible skill folder.")
    parser.add_argument("skill_dir")
    parser.add_argument(
        "--mode",
        choices=("files-only", "registered"),
        default="registered",
        help="Validation scope: files-only checks generated skill files, registered also checks classification registry and storage icons.",
    )
    args = parser.parse_args()
    ok, message = validate(Path(args.skill_dir), mode=args.mode)
    print(message)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
