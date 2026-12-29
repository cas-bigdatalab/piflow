import json
import logging
import re
import shutil
import uuid
from contextlib import closing
from datetime import datetime
import psycopg2
from psycopg2.extras import RealDictCursor
import yaml
from pathlib import Path
from typing import List, Dict, Optional

from database.postgres import get_connection
from infra.config_loader import resolve_workspace_root

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = resolve_workspace_root()
SKILLS_DIR = WORKSPACE_ROOT / "skills"
GENERATED_SKILLS_DIR = SKILLS_DIR / "generated"
DAG_SYSTEM_NODE_DIR = WORKSPACE_ROOT / "dag_system_node"
STORAGE_DIR = PROJECT_ROOT / "storage"
STORAGE_SKILLS_DIR = STORAGE_DIR / "skills"
DEFAULT_COMMON_ICON = "/storage/common/common.png"


def ensure_storage_dirs():
    STORAGE_SKILLS_DIR.mkdir(parents=True, exist_ok=True)


def _public_skill_icon_path(skill_folder: str) -> str:
    return f"/storage/skills/{skill_folder}.png"


def _skill_icon_source_path(skill_folder: str) -> Path:
    return SKILLS_DIR / skill_folder / "assets" / "icon.png"


def _skill_icon_storage_path(skill_folder: str) -> Path:
    return STORAGE_SKILLS_DIR / f"{skill_folder}.png"


def sync_skill_icon_to_storage(skill_folder: str) -> Optional[str]:
    source = _skill_icon_source_path(skill_folder)
    if not source.exists():
        return None

    ensure_storage_dirs()
    target = _skill_icon_storage_path(skill_folder)
    target.parent.mkdir(parents=True, exist_ok=True)

    if not target.exists() or source.stat().st_mtime_ns != target.stat().st_mtime_ns:
        shutil.copy2(source, target)

    return _public_skill_icon_path(skill_folder)


def normalize_skill_icon_path(icon_path: str | None = None, skill_folder: str | None = None) -> Optional[str]:
    raw_path = (icon_path or "").strip()

    if raw_path.startswith(("http://", "https://", "data:")):
        return raw_path

    if raw_path.startswith("/storage/"):
        return raw_path

    if raw_path.startswith("storage/"):
        return f"/{raw_path.lstrip('/')}"

    if skill_folder:
        return sync_skill_icon_to_storage(skill_folder) or DEFAULT_COMMON_ICON

    return DEFAULT_COMMON_ICON


def _parse_skill_info(skill_dir: Path) -> Optional[Dict[str, Optional[str]]]:
    """
    解析单个 skill 目录，返回名称、描述和 icon 路径。
    """
    skill_name = skill_dir.name

    if skill_name == "__init__":
        return None

    skill_md = skill_dir / "SKILL.md"
    description = None
    name = skill_name

    if skill_md.exists():
        try:
            content = skill_md.read_text(encoding="utf-8")
            if content.startswith("---"):
                parts = content.split("---", 2)
                if len(parts) >= 2:
                    frontmatter = yaml.safe_load(parts[1])
                    if frontmatter:
                        name = frontmatter.get("name", skill_name)
                        description = frontmatter.get("description", "")
        except Exception:
            pass

    icon_relative = sync_skill_icon_to_storage(skill_name) or DEFAULT_COMMON_ICON

    return {
        "name": name,
        "description": description,
        "icon": icon_relative,
    }

def get_all_skills_list() -> List[Dict[str, Optional[str]]]:
    """
    获取所有 skills 列表（不分页），用于兼容旧逻辑。
    """
    if not SKILLS_DIR.exists():
        return []

    results = []

    for base_dir in (SKILLS_DIR, GENERATED_SKILLS_DIR):
        if not base_dir.exists():
            continue

        for skill_dir in base_dir.iterdir():
            if not skill_dir.is_dir():
                continue

            skill_info = _parse_skill_info(skill_dir)
            if skill_info is None:
                continue

            results.append(skill_info)

    return results


def _load_skill_type_mapping() -> Dict[str, str]:
    """
    从 docs/skill分类.txt 解析技能分类映射
    """
    classification_file = PROJECT_ROOT / "docs" / "skill分类.txt"
    if not classification_file.exists():
        return {}

    type_mapping = {}
    current_type = ""

    try:
        content = classification_file.read_text(encoding="utf-8")
        for line in content.splitlines():
            line = line.strip()

            if line.startswith("## "):
                current_type = line.replace("##", "").strip()
            elif line.startswith("- **"):
                parts = line.split("**")
                if len(parts) >= 3:
                    skill_name = parts[1]
                    type_mapping[skill_name] = current_type
    except Exception:
        pass

    return type_mapping


def init_skills_to_database():
    """
    初始化本地所有 skills 到数据库
    从 workspace/skills 读取信息，从 docs/skill分类.txt 获取类型
    版本号默认 1.0.0
    """
    from runtime.chat_store import insert_skill

    type_mapping = _load_skill_type_mapping()

    all_skills = get_all_skills_list()

    count = 0
    for skill in all_skills:
        skill_name = skill.get("name", "")
        description = skill.get("description", "")
        icon_path = skill.get("icon")

        skill_type = type_mapping.get(skill_name, "其他")

        insert_skill(
            name=skill_name,
            description=description or "",
            icon_path=icon_path,
            type=skill_type,
            version="1.0.0",
        )
        count += 1

    return count


def get_skills_grouped_by_type() -> List[Dict]:
    """
    获取所有 skill 分类及每个分类的 skills 数量
    """
    from runtime.chat_store import list_skills as db_list_skills

    result = db_list_skills(limit=10000, offset=0, keyword="")

    type_count: Dict[str, int] = {}

    for r in result.get("data", []):
        skill_type = r.get("type") or "未分类"
        type_count[skill_type] = type_count.get(skill_type, 0) + 1

    grouped = []
    for type_name, count in sorted(type_count.items(), key=lambda x: x[0]):
        grouped.append(
            {
                "type": type_name,
                "count": count,
            }
        )

    return grouped


def insert_dag_skill(
    skill_name: str,
    description: str,
    name_zh: str = None,
    display_name_en: str = "",
    skill_path: str = "",
    file_path: str = "",
    input_params: dict = None,
    output_params: dict = None,
    dynamic_ports: dict = None,
    skill_type: str = "",
    language: str = "",
    command: str = "",
    icon_path: str = None,
    version: str = '1.0.0',
    disciplinary_field: str = "基础",
    publisher: str = "PRIVATE",
    publisher_id: str = None,
):
    # skill_id = uuid.uuid4().hex
    if skill_name=='' or skill_name is None:
        logging.warn("insert_dag_skill: skill_name is empty, skipping insert")
        return None
    skill_id = f'''{skill_name}_{version}'''

    try:
        with closing(get_connection()) as conn:
            with conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO dag_skills (
                            skill_id, skill_name, name_zh, display_name_en, description, skill_path, file_path,
                            input_params, output_params, dynamic_ports, skill_type,
                            language, command, icon_path, version,
                            disciplinary_field, publisher, publisher_id
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s)


                        ON CONFLICT (skill_name, version)

                        DO UPDATE SET
                            skill_name = EXCLUDED.skill_name,
                            name_zh = EXCLUDED.name_zh,
                            display_name_en = EXCLUDED.display_name_en,
                            description = EXCLUDED.description,
                            skill_path = EXCLUDED.skill_path,
                            file_path = EXCLUDED.file_path,
                            input_params = EXCLUDED.input_params,
                            output_params = EXCLUDED.output_params,
                            dynamic_ports = EXCLUDED.dynamic_ports,
                            skill_type = EXCLUDED.skill_type,
                            language = EXCLUDED.language,
                            command = EXCLUDED.command,
                            icon_path = EXCLUDED.icon_path,
                            version = EXCLUDED.version,
                            disciplinary_field = EXCLUDED.disciplinary_field,
                            publisher_id = COALESCE(EXCLUDED.publisher_id, dag_skills.publisher_id),
                            update_time = CURRENT_TIMESTAMP,
                            is_deleted = 0
                        RETURNING id, skill_id
                        """,
                        (
                            skill_id, skill_name, name_zh, display_name_en or "", description, skill_path or "", file_path or "",
                            psycopg2.extras.Json(input_params or {}),
                            psycopg2.extras.Json(output_params or {}),
                            psycopg2.extras.Json(dynamic_ports or {}),
                            skill_type, language or "", command or "", icon_path, version,
                            disciplinary_field, publisher, publisher_id or None,
                        ),
                    )
                    row = cursor.fetchone()

                    if not row:
                        return None

                    return {
                        "id": row[0],
                        "skill_id": row[1],
                    }


    except Exception as e:
        raise RuntimeError("insert_dag_skill failed") from e


def _parse_dag_skill_frontmatter(skill_dir: Path) -> Optional[dict]:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.exists():
        return None

    try:
        content = skill_md.read_text(encoding="utf-8")
        if not content.startswith("---"):
            return None

        parts = content.split("---", 2)
        if len(parts) < 2:
            return None

        frontmatter = yaml.safe_load(parts[1])
        if not frontmatter:
            return None

        name = frontmatter.get("name", skill_dir.name)
        description = frontmatter.get("description", "")
        tag = frontmatter.get("tag", "")
        disciplinary_field = frontmatter.get("disciplinary_field", "基础")
        publisher = frontmatter.get("publisher", "PRIVATE")

        raw_inputs = frontmatter.get("input_params") or []
        raw_outputs = frontmatter.get("output_params") or []

        input_params = {"params": []}
        for p in raw_inputs:
            role = p.get("role", "data")
            entry = {
                "name": p.get("name", ""),
                "name_zh": p.get("name_zh", ""),
                "type": p.get("type", "String"),
                "role": role,
                "description": p.get("description", ""),
                "required": p.get("required", False),
            }
            if "default" in p:
                entry["default_value"] = p["default"]
            if role != "output_data":
                input_params["params"].append(entry)

        output_params = {"params": []}
        for p in raw_outputs:
            entry = {
                "name": p.get("name", ""),
                "name_zh": p.get("name_zh", ""),
                "type": p.get("type", "String"),
                "role": p.get("role", "output_data"),
                "description": p.get("description", ""),
            }
            output_params["params"].append(entry)

        return {
            "name": name,
            "name_zh": frontmatter.get("name_zh", ""),
            "description": description,
            "tag": tag,
            "disciplinary_field": disciplinary_field,
            "publisher": publisher,
            "input_params": input_params,
            "output_params": output_params,
        }
    except Exception:
        return None


def _load_dynamic_ports_from_skill_json(skill_dir: Path) -> dict:
    """从 skill.json 读取 dynamic_ports 字段，不存在时返回空 dict。"""
    skill_json_path = skill_dir / "skill.json"
    if not skill_json_path.exists():
        return {}
    try:
        data = json.loads(skill_json_path.read_text(encoding="utf-8"))
        return data.get("dynamic_ports") or {}
    except Exception:
        return {}


def _to_camel_case(name: str) -> str:
    """将 skill_name 转为无下划线的大驼峰展示名。"""
    parts = re.split(r"[^A-Za-z0-9]+", name or "")
    return "".join(part[:1].upper() + part[1:] for part in parts if part)


def _load_display_name_from_skill_json(skill_dir: Path, skill_name: str) -> str:
    """从 skill.json 读取 display_name_en，缺省时由 skill_name 自动推导。"""
    skill_json_path = skill_dir / "skill.json"
    if skill_json_path.exists():
        try:
            data = json.loads(skill_json_path.read_text(encoding="utf-8"))
            value = (data.get("display_name_en") or "").strip()
            if value:
                return value
        except Exception:
            pass
    return _to_camel_case(skill_name)


def _find_skill_script_path(skill_dir: Path) -> str:
    scripts_dir = skill_dir / "scripts"
    if not scripts_dir.exists():
        return ""

    py_files = sorted(scripts_dir.glob("*.py"))
    if not py_files:
        return ""

    script_file = py_files[0]
    return str(script_file.relative_to(WORKSPACE_ROOT)).replace("\\", "/")


def _extract_command_from_skill_md(skill_dir: Path, skill_name: str, input_params: dict) -> str:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.exists():
        return ""

    try:
        content = skill_md.read_text(encoding="utf-8")
    except Exception:
        return ""

    if content.startswith("---"):
        parts = content.split("---", 2)
        if len(parts) >= 3:
            body = parts[2]
        else:
            body = content
    else:
        body = content

    bash_blocks = re.findall(r"```(?:bash|shell)\s*\n(.*?)```", body, re.DOTALL)
    for block in bash_blocks:
        for line in block.strip().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line

    return ""


def _process_single_skill_dir(skill_dir: Path, path_prefix: str, publisher_id: str = None) -> dict | None:
    if not skill_dir.exists() or not skill_dir.is_dir():
        return None
    if skill_dir.name == "__init__":
        return None

    info = _parse_dag_skill_frontmatter(skill_dir)
    if info is None:
        return None

    skill_name = info["name"]
    name_zh = info.get("name_zh", "")
    description = info["description"]
    skill_type = info["tag"]
    disciplinary_field = info.get("disciplinary_field", "基础")
    publisher = info.get("publisher", "PRIVATE")
    input_params = info["input_params"]
    output_params = info["output_params"]
    dynamic_ports = _load_dynamic_ports_from_skill_json(skill_dir)
    display_name_en = _load_display_name_from_skill_json(skill_dir, skill_name)

    # output_names = {p["name"] for p in output_params.get("params", [])}
    # input_params["params"] = [
    #         p for p in input_params.get("params", []) if p["name"] not in output_names
    #     ]

    skill_path = f"{path_prefix}/{skill_dir.name}"
    file_path = _find_skill_script_path(skill_dir)
    language = "Python" if file_path else ""
    command = _extract_command_from_skill_md(skill_dir, skill_name, input_params)
    icon_path = f"/storage/{path_prefix}/{skill_dir.name}.png"

    return insert_dag_skill(
        skill_name=skill_name,
        name_zh=name_zh,
        display_name_en=display_name_en,
        description=description,
        skill_path=skill_path,
        file_path=file_path,
        input_params=input_params,
        output_params=output_params,
        dynamic_ports=dynamic_ports,
        skill_type=skill_type,
        language=language,
        command=command,
        icon_path=icon_path,
        version="1.0.0",
        disciplinary_field=disciplinary_field,
        publisher=publisher,
        publisher_id=publisher_id,
    )


def _process_skill_dirs(base_dir: Path, path_prefix: str, publisher_id: str = None) -> dict:
    if not base_dir.exists():
        return {"count": 0, "skills": []}

    skills = []
    for skill_dir in sorted(base_dir.iterdir()):
        result = _process_single_skill_dir(skill_dir, path_prefix, publisher_id)
        if result:
            skills.append(result)

    return {
        "count": len(skills),
        "skills": skills,
    }


def init_dag_skills_to_database() -> int:
    regular = _process_skill_dirs(SKILLS_DIR, "skills")
    generated = _process_skill_dirs(GENERATED_SKILLS_DIR, "skills/generated")
    system = _process_skill_dirs(DAG_SYSTEM_NODE_DIR, "dag_system_node")
    return regular["count"] + generated["count"] + system["count"]

def _resolve_generated_skill_dir(skill_name: str | None = None, skill_dir: str | Path | None = None) -> Optional[Path]:
    if skill_dir:
        candidate = Path(skill_dir)
        if not candidate.is_absolute():
            candidate = (WORKSPACE_ROOT / candidate).resolve()
        else:
            candidate = candidate.resolve()
        if candidate.is_file():
            candidate = candidate.parent
        return candidate

    if skill_name:
        return GENERATED_SKILLS_DIR / str(skill_name).strip()

    return None


def update_generated_dag_skills_in_database(
    *,
    skill_name: str | None = None,
    skill_dir: str | Path | None = None,
    publisher_id: str | None = None,
) -> dict:
    """
    更新 workspace/skills/generated 下的技能到数据库。

    - 不传参数：全量同步 generated 目录
    - 传 skill_name 或 skill_dir：仅定向同步一个用户生成 skill
    - publisher_id：私有算子创建人 user_id，仅在定向同步时写入
    """
    target_dir = _resolve_generated_skill_dir(skill_name=skill_name, skill_dir=skill_dir)
    if target_dir is None:
        return _process_skill_dirs(GENERATED_SKILLS_DIR, "skills/generated")

    try:
        relative = target_dir.resolve().relative_to(GENERATED_SKILLS_DIR.resolve())
    except ValueError as exc:
        raise ValueError(f"generated skill dir must stay under {GENERATED_SKILLS_DIR}") from exc

    if len(relative.parts) != 1:
        raise ValueError("generated skill dir must point to a single skill directory")

    result = _process_single_skill_dir(target_dir, "skills/generated", publisher_id)
    if not result:
        return {"count": 0, "skills": []}
    return {"count": 1, "skills": [result]}


def upsert_generating_skill(
    skill_name: str,
    skill_path: str,
    status: str = "SUCCESS",
    thread_id: str = "",
) -> Optional[Dict]:
    now = datetime.now()
    try:
        with closing(get_connection()) as conn:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    if not thread_id:
                        cursor.execute(
                            """
                            INSERT INTO generating_skills (skill_name, skill_path, status, created_at, updated_at)
                            VALUES (%s, %s, %s, %s, %s)
                            RETURNING thread_id, skill_name, skill_path, status, created_at, updated_at
                            """,
                            (skill_name, skill_path, status, now, now),
                        )
                    else:
                        cursor.execute(
                            """
                            SELECT 1 FROM generating_skills WHERE thread_id = %s
                            """,
                            (thread_id,),
                        )
                        exists = cursor.fetchone()

                        if exists:
                            cursor.execute(
                                """
                                UPDATE generating_skills
                                SET skill_name = %s, skill_path = %s, status = %s, updated_at = %s
                                WHERE thread_id = %s
                                RETURNING thread_id, skill_name, skill_path, status, created_at, updated_at
                                """,
                                (skill_name, skill_path, status, now, thread_id),
                            )
                        else:
                            cursor.execute(
                                """
                                INSERT INTO generating_skills (thread_id, skill_name, skill_path, status, created_at, updated_at)
                                VALUES (%s, %s, %s, %s, %s, %s)
                                RETURNING thread_id, skill_name, skill_path, status, created_at, updated_at
                                """,
                                (thread_id, skill_name, skill_path, status, now, now),
                            )

                    row = cursor.fetchone()
                    return dict(row) if row else None

    except Exception as e:
        raise RuntimeError("upsert_generating_skill failed") from e


def get_generating_skill_by_thread_id(thread_id: str) -> Optional[Dict]:
    try:
        with closing(get_connection()) as conn:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                    cursor.execute(
                        """
                        SELECT thread_id, skill_name, skill_path, status, created_at, updated_at
                        FROM generating_skills
                        WHERE thread_id = %s
                        """,
                        (thread_id,),
                    )
                    row = cursor.fetchone()
                    return dict(row) if row else None

    except Exception as e:
        raise RuntimeError("get_generating_skill_by_thread_id failed") from e


def init_skill_to_database(skill_dir: Path, version: str, path_prefix: str = "skills", publisher: str = "PRIVATE", publisher_id: str = None) -> dict | None:
    info = _parse_dag_skill_frontmatter(skill_dir)
    if info is None:
        return None

    skill_name = info["name"]
    name_zh = info.get("name_zh", "")
    description = info["description"]
    skill_type = info.get("tag", "")
    disciplinary_field = info.get("disciplinary_field", "基础")
    input_params = info["input_params"]
    output_params = info["output_params"]
    dynamic_ports = _load_dynamic_ports_from_skill_json(skill_dir)
    display_name_en = _load_display_name_from_skill_json(skill_dir, skill_name)

    skill_path = f"{path_prefix}/{skill_dir.name}"
    file_path = _find_skill_script_path(skill_dir)
    language = "Python" if file_path else ""
    command = _extract_command_from_skill_md(skill_dir, skill_name, input_params)
    icon_path = f"/storage/{path_prefix}/{skill_dir.name}.png"

    return insert_dag_skill(
        skill_name=skill_name,
        name_zh=name_zh,
        display_name_en=display_name_en,
        description=description,
        skill_path=skill_path,
        file_path=file_path,
        input_params=input_params,
        output_params=output_params,
        dynamic_ports=dynamic_ports,
        skill_type=skill_type,
        language=language,
        command=command,
        icon_path=icon_path,
        version=version,
        disciplinary_field=disciplinary_field,
        publisher=publisher,
        publisher_id=publisher_id,
    )
