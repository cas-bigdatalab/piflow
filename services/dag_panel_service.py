import json
import logging
import os
import shutil
import time
import uuid
import zipfile
from contextlib import closing
from pathlib import Path
from typing import Optional

from psycopg2.extras import RealDictCursor

from database.postgres import get_connection
from infra.config_loader import resolve_workspace_root
from runtime.dag_manager import list_dag_tasks, create_or_update_task, get_next_revision, disable_current_definition, \
    insert_dag_definition, get_dag_definition_json, get_dag_skill, list_dag_skills, delete_dag_task, list_dag_skills_by_type, \
    get_dag_task_id_by_message_id, get_dag_skills_by_names, get_thread_id_by_dag_task, get_dag_task_by_id, \
    get_dag_task_by_thread, update_dag_task_name, get_current_definition_id
from runtime.skill_manage import (
    init_skill_to_database,
)
from schemas.dag.dag_skill_schema import DagSkill

log = logging.getLogger("flow.dag_panel")

WORKSPACE_ROOT = resolve_workspace_root()
SKILLS_DIR = WORKSPACE_ROOT / "skills"
GENERATED_SKILLS_DIR = SKILLS_DIR / "generated"
TEMP_COMMUNITY_SKILLS_DIR = WORKSPACE_ROOT / "temp_community_skills"
STORAGE_SKILLS_DIR = WORKSPACE_ROOT.parent / "storage" / "skills" / "generated"


def _unlink_with_retry(path: Path, retries: int = 5, delay: float = 0.2) -> None:
    for attempt in range(retries):
        try:
            path.unlink()
            return
        except PermissionError:
            if attempt == retries - 1:
                raise
            time.sleep(delay)


def get_user_dag_tasks(
    create_user_id: str,
    page: int = 1,
    page_size: int = 20,
    keyword: str = None,
) -> dict:
    try:
        result = list_dag_tasks(
            create_user_id=create_user_id,
            page=page,
            page_size=page_size,
            keyword=keyword,
        )
    except Exception as e:
        log.exception("get_user_dag_tasks failed: %s", e)
        return {"success": False, "message": str(e)}
    return result


def _is_placeholder_task_name(name: str) -> bool:
    """判断任务名称是否为空或占位名称（如空串、未命名流程、未命名任务等）。"""
    normalized = (name or "").strip().lower()
    return normalized == "" or normalized == "untitled" or normalized.startswith("未命名")


def save_dag_panel(
    definition_json:dict,
    create_user_id:str
):

    task = definition_json["task"]
    dag_task_id = task.get("dag_task_id")

    with closing(get_connection()) as conn:
        with conn:

            if dag_task_id:
                # 已有 task → 只验证存在，不更新 dag_task 的任何字段（name / description / message_id 的修改走专门的 updateTask 接口）
                existing = get_dag_task_by_id(conn, dag_task_id)
                if existing is None:
                    raise ValueError(f"task not found: {dag_task_id}")

                # 特例：名称仍为空/占位名称（首次创建时前端还没拿到真实名称）时，
                # 允许用本次 save 传来的真实名称替换一次；写入真实名称后即锁定，后续只走 updateTask
                incoming_name = (task.get("dag_task_name") or "").strip()
                if _is_placeholder_task_name(existing.get("dag_task_name")) and not _is_placeholder_task_name(incoming_name):
                    update_dag_task_name(conn, dag_task_id, incoming_name)
                    existing["dag_task_name"] = incoming_name

                # 用数据库中真实的 dag_task 元数据覆盖 definition_json.task，
                # 确保 definition 里存的是用户 createTask 时设定的名称，而不是 LLM 返回的 task.name
                definition_json["task"] = {
                    "dag_task_id": existing["dag_task_id"],
                    "dag_task_name": existing["dag_task_name"],
                    "description": existing.get("description") or "",
                    "message_id": existing.get("message_id") or "",
                }
            else:
                # 首次新建 → 用前端传来的 task 信息创建
                dag_task_id = create_or_update_task(
                    conn,
                    task,
                    create_user_id,
                )
                definition_json["task"]["dag_task_id"] = dag_task_id

            revision=get_next_revision(
                conn,
                dag_task_id,
                create_user_id
            )

            disable_current_definition(
                conn,
                dag_task_id,
                create_user_id
            )

            definition_id=insert_dag_definition(
                conn,
                dag_task_id,
                create_user_id,
                revision,
                definition_json,
            )

            return {
                "task_id":dag_task_id,
                "definition_id":definition_id,
                "revision":revision
            }

def get_panel_dag_json(create_user_id: str, dag_task_id: str) -> dict:
    result = get_dag_definition_json(create_user_id, dag_task_id)
    return result


def get_panel_definition_id(create_user_id: str, dag_task_id: str) -> Optional[str]:
    """查询任务当前生效版本的 definition_id，不存在时返回 None。"""
    return get_current_definition_id(create_user_id, dag_task_id)


def get_dag_json_by_message_id(create_user_id: str, message_id: str):
    dag_task_id = get_dag_task_id_by_message_id(message_id)
    if dag_task_id is None:
        return None
    return get_dag_definition_json(create_user_id, dag_task_id)

def get_skill_info_by_id(skill_id:str)->DagSkill:
    result = get_dag_skill(skill_id)
    return result


def _build_file_tree(dir_path: Path) -> dict:
    name = dir_path.name
    if dir_path.is_file():
        return {"name": name, "type": "file"}
    children = []
    for child in sorted(dir_path.iterdir(), key=lambda p: (p.is_file(), p.name)):
        children.append(_build_file_tree(child))
    return {"name": name, "type": "directory", "children": children}


def get_skill_info_detail(skill_id: str, with_skill_json: bool = False, with_file_tree: bool = False) -> dict:
    skill = get_dag_skill(skill_id)
    if skill is None:
        return {"success": False, "message": f"skill not found: {skill_id}"}

    result = skill.__dict__

    if with_skill_json and skill.skill_path:
        skill_json_path = WORKSPACE_ROOT / skill.skill_path / "skill.json"
        if skill_json_path.exists():
            result["skill_json"] = json.loads(skill_json_path.read_text(encoding="utf-8"))

    if with_file_tree and skill.skill_path:
        skill_dir = WORKSPACE_ROOT / skill.skill_path
        if skill_dir.exists() and skill_dir.is_dir():
            result["file_tree"] = _build_file_tree(skill_dir)

    return {"success": True, "data": result}


def get_skill_file_content(skill_id: str, path: str) -> dict:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT skill_name, skill_path
                    FROM dag_skills
                    WHERE skill_id = %s AND is_deleted = 0
                    """,
                    (skill_id,),
                )
                row = cursor.fetchone()

                if not row:
                    return {"success": False, "message": f"skill not found: {skill_id}"}

                skill_path = row["skill_path"]

    if not skill_path:
        return {"success": False, "message": f"skill has no skill_path: {skill_id}"}

    skill_dir = os.path.realpath(str(WORKSPACE_ROOT / skill_path))
    target = os.path.realpath(os.path.join(str(WORKSPACE_ROOT), path))

    try:
        if os.path.commonpath([skill_dir, target]) != skill_dir:
            return {"success": False, "message": f"file is outside skill directory: {path}"}
    except ValueError:
        return {"success": False, "message": f"file is outside skill directory: {path}"}

    if os.path.isdir(target):
        return {"success": False, "message": f"path is a directory, please pass a file path: {path}"}

    if not os.path.isfile(target):
        return {"success": False, "message": f"file not found: {path}"}

    try:
        with open(
            os.path.join(str(WORKSPACE_ROOT), path),
            "r",
            encoding="utf-8",
        ) as f:
            content = f.read()
    except (UnicodeDecodeError, OSError) as e:
        return {"success": False, "message": f"failed to read file: {e}"}

    return {
        "success": True,
        "file_name": os.path.basename(target),
        "file_suffix": os.path.splitext(target)[1],
        "content": content,
    }


def save_skill_file_content(skill_id: str, path: str, content: str) -> dict:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT skill_name, skill_path
                    FROM dag_skills
                    WHERE skill_id = %s AND is_deleted = 0
                    """,
                    (skill_id,),
                )
                row = cursor.fetchone()

                if not row:
                    return {"success": False, "message": f"skill not found: {skill_id}"}

                skill_path = row["skill_path"]

    if not skill_path:
        return {"success": False, "message": f"skill has no skill_path: {skill_id}"}

    skill_dir = os.path.realpath(str(WORKSPACE_ROOT / skill_path))
    target = os.path.realpath(os.path.join(str(WORKSPACE_ROOT), path))

    try:
        if os.path.commonpath([skill_dir, target]) != skill_dir:
            return {"success": False, "message": f"file is outside skill directory: {path}"}
    except ValueError:
        return {"success": False, "message": f"file is outside skill directory: {path}"}

    if not os.path.isfile(target):
        return {"success": False, "message": f"file not found: {path}"}

    try:
        with open(
            target,
            "w",
            encoding="utf-8",
        ) as f:
            f.write(content)
    except OSError as e:
        return {"success": False, "message": f"failed to write file: {e}"}

    return {
        "success": True,
        "file_name": os.path.basename(target),
        "file_suffix": os.path.splitext(target)[1],
    }

def get_dag_skills_by_condition(
    page: int = None,
    page_size: int = None,
    keyword: str = None,
    skill_type: str = None,
    version: str = None,
    disciplinary_field: str = None,
    publisher: str = None,
    publisher_id: str = None,
    is_type_filter = True,
    exclude_skill_types: list = None,
    exclude_skill_names: list = None,
) -> dict:
    result = list_dag_skills_by_type(
        page=page,
        page_size=page_size,
        keyword=keyword,
        skill_type=skill_type,
        version=version,
        disciplinary_field=disciplinary_field,
        publisher=publisher,
        publisher_id=publisher_id,
        is_type_filter=is_type_filter,
        exclude_skill_types=exclude_skill_types,
        exclude_skill_names=exclude_skill_names,
    )
    return result


def create_dag_task(
    create_user_id: str,
    description: str = None,
    message_id: str = None,
    task_name: str = None,
    thread_id: str = None,
) -> dict:
    with closing(get_connection()) as conn:
        with conn:
            task = {
                "dag_task_name": task_name,
                "description": description,
                "message_id": message_id,
                "thread_id": thread_id,
            }
            dag_task_id = create_or_update_task(
                conn,
                task,
                create_user_id
            )
            return {"dag_task_id" : dag_task_id}


def get_task_thread_id(dag_task_id: str) -> dict:
    """根据画板任务 id 查询其关联的智能会话 thread_id。"""
    return {"dag_task_id": dag_task_id, "thread_id": get_thread_id_by_dag_task(dag_task_id)}


def get_task_by_thread(thread_id: str):
    """根据智能会话 thread_id 查询其关联的画板任务全量信息，未关联返回 None。"""
    return get_dag_task_by_thread(thread_id)


def update_dag_task(
    create_user_id: str,
    dag_name: str = None,
    dag_task_id: str = None,
    description: str = None,
    message_id: str = None,
) -> dict:
    with closing(get_connection()) as conn:
        with conn:
            task = {
                "dag_task_id": dag_task_id,
                "dag_task_name": dag_name,
                "description": description,
                "message_id": message_id,
            }
            create_or_update_task(
                conn,
                task,
                create_user_id
            )
            return {}


def remove_dag_task(
    create_user_id: str,
    dag_task_id: str = None,
) -> dict:
    with closing(get_connection()) as conn:
        with conn:
            delete_dag_task(
                conn,
                dag_task_id,
                create_user_id
            )
            return {}


def remove_local_skill(skill_id: str) -> dict:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT skill_id, skill_name, version, publisher
                    FROM dag_skills
                    WHERE skill_id = %s AND is_deleted = 0
                    """,
                    (skill_id,),
                )
                row = cursor.fetchone()

                if not row:
                    return {
                        "success": False,
                        "message": f"skill not found: {skill_id}",
                    }

                skill_name = row["skill_name"]
                version = row["version"]
                publisher = row["publisher"]

                if publisher == "PRIVATE":
                    # PRIVATE 算子文件会被物理删除且无恢复入口，记录一并硬删，避免残留软删垃圾行
                    cursor.execute(
                        """
                        DELETE FROM dag_skills
                        WHERE skill_id = %s
                        """,
                        (skill_id,),
                    )
                else:
                    cursor.execute(
                        """
                        UPDATE dag_skills
                        SET is_deleted = 1, update_time = CURRENT_TIMESTAMP
                        WHERE skill_id = %s AND is_deleted = 0
                        """,
                        (skill_id,),
                    )

    if publisher == "PRIVATE":
        generated_dir = GENERATED_SKILLS_DIR / skill_name
        if generated_dir.exists() and generated_dir.is_dir():
            shutil.rmtree(generated_dir)
        else:
            fallback_dir = SKILLS_DIR / skill_name
            if fallback_dir.exists() and fallback_dir.is_dir():
                shutil.rmtree(fallback_dir)
    elif publisher == "COMMUNITY":
        skill_dir = SKILLS_DIR / skill_name
        if skill_dir.exists() and skill_dir.is_dir():
            dest = TEMP_COMMUNITY_SKILLS_DIR / skill_name
            TEMP_COMMUNITY_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
            shutil.move(str(skill_dir), str(dest))

    return {
        "success": True,
        "skill_name": skill_name,
        "version": version,
        "publisher": publisher,
    }


def enable_local_skill(skill_id: str) -> dict:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT skill_id, skill_name, version, publisher
                    FROM dag_skills
                    WHERE skill_id = %s AND is_deleted = 1
                    """,
                    (skill_id,),
                )
                row = cursor.fetchone()

                if not row:
                    return {
                        "success": False,
                        "message": f"skill not found or already enabled: {skill_id}",
                    }

                skill_name = row["skill_name"]
                version = row["version"]
                publisher = row["publisher"]

                if publisher != "COMMUNITY":
                    return {
                        "success": False,
                        "message": f"only COMMUNITY skills can be enabled, current publisher: {publisher}",
                    }

                cursor.execute(
                    """
                    UPDATE dag_skills
                    SET is_deleted = 0, update_time = CURRENT_TIMESTAMP
                    WHERE skill_id = %s AND is_deleted = 1
                    """,
                    (skill_id,),
                )

    temp_dir = TEMP_COMMUNITY_SKILLS_DIR / skill_name
    if temp_dir.exists() and temp_dir.is_dir():
        dest = SKILLS_DIR / skill_name
        shutil.move(str(temp_dir), str(dest))

    return {
        "success": True,
        "skill_name": skill_name,
        "version": version,
    }


def download_skill_package(skill_id: str) -> dict:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT skill_name, version, skill_path, publisher
                    FROM dag_skills
                    WHERE skill_id = %s AND is_deleted = 0
                    """,
                    (skill_id,),
                )
                row = cursor.fetchone()

                if not row:
                    return {"success": False, "message": f"skill not found: {skill_id}"}

                skill_name = row["skill_name"]
                version = row["version"]
                skill_path = row["skill_path"]

    zip_name = f"{skill_name}_{version}.zip"
    zip_path = TEMP_COMMUNITY_SKILLS_DIR / zip_name

    if zip_path.exists():
        return {"success": True, "zip_path": str(zip_path), "filename": zip_name}

    skill_dir = WORKSPACE_ROOT / skill_path
    if not skill_dir.exists() or not skill_dir.is_dir():
        return {"success": False, "message": f"skill directory not found: {skill_dir}"}

    TEMP_COMMUNITY_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    zip_stem = TEMP_COMMUNITY_SKILLS_DIR / f"{skill_name}_{version}"
    shutil.make_archive(str(zip_stem), "zip", str(skill_dir.parent), skill_dir.name)

    if not zip_path.exists():
        return {"success": False, "message": "failed to create zip package"}

    return {"success": True, "zip_path": str(zip_path), "filename": zip_name}


def upload_skill_package(file_bytes: bytes, filename: str, user_id: str = None) -> dict:
    TEMP_COMMUNITY_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = TEMP_COMMUNITY_SKILLS_DIR / filename
    zip_path.write_bytes(file_bytes)

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            has_skill_md = any(n.endswith("SKILL.md") for n in names)
            has_skill_json = any(n.endswith("skill.json") for n in names)

            if not has_skill_md or not has_skill_json:
                return {
                    "success": False,
                    "message": "zip must contain both SKILL.md and skill.json",
                }

            skill_json_name = next(n for n in names if n.endswith("skill.json"))
            skill_json_data = json.loads(zf.read(skill_json_name))
            skill_name = skill_json_data.get("name", "")
            version = skill_json_data.get("version", "1.0.0")

            if not skill_name:
                return {
                    "success": False,
                    "message": "skill.json missing 'name' field",
                }

            top_levels = set()
            for n in names:
                parts = n.split("/")
                if parts[0]:
                    top_levels.add(parts[0])

            has_folder_structure = len(top_levels) == 1 and skill_name in top_levels
            has_flat_structure = "SKILL.md" in names and "skill.json" in names

            if not has_folder_structure and not has_flat_structure:
                return {
                    "success": False,
                    "message": "zip structure must be either <skill_name>/SKILL.md or SKILL.md at root",
                }

            target_dir = GENERATED_SKILLS_DIR / skill_name
            if target_dir.exists():
                return {
                    "success": False,
                    "message": f"skill directory already exists: {skill_name}",
                }

            if has_flat_structure:
                target_dir.mkdir(parents=True, exist_ok=True)
                zf.extractall(target_dir)
            else:
                zf.extractall(GENERATED_SKILLS_DIR)

            icon_src = target_dir / "assets" / "icon.png"
            if icon_src.exists():
                STORAGE_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
                shutil.copy2(icon_src, STORAGE_SKILLS_DIR / f"{skill_name}.png")
    except zipfile.BadZipFile as e:
        return {
            "success": False,
            "message": f"invalid zip file: {e}",
        }
    except Exception as e:
        log.exception("upload_skill_package failed: %s", filename)
        return {
            "success": False,
            "message": f"failed to process zip: {e}",
        }
    finally:
        if zip_path.exists():
            try:
                _unlink_with_retry(zip_path)
            except PermissionError:
                log.warning("failed to remove temp zip after retries: %s", zip_path)

    result = init_skill_to_database(target_dir, version, path_prefix="skills/generated", publisher="PRIVATE", publisher_id=user_id)
    if not result:
        return {
            "success": False,
            "message": "failed to parse SKILL.md or init skill to database",
        }

    return {
        "success": True,
        "skill_name": skill_name,
        "version": version,
        "skill_id": result["skill_id"],
    }


# ---------------------------------------------------------------------------
# 简易版 DAG JSON <-> 画板 DSL JSON 互转
# ---------------------------------------------------------------------------

# 内置系统节点的 skill_id 在前端/执行引擎侧为写死的全限定类名，转 DSL 时必须使用该固定值
# 第二个值为 skill_type 的兜底（仅当 DB 查不到该 skill 时生效），与 SKILL.md 的 tag 字段口径一致
_BUILTIN_STOP_SKILLS = {
    "source_stop": ("piflow_engine.cn.piflow.engine.local.SourceFileStop", "输入"),
    "sink_stop": ("piflow_engine.cn.piflow.engine.local.FileSaveStop", "输出"),
}
# 值来源判断：按 skill_name 直接识别，避免 skill_type 中英文口径不一致导致静默误判
_LOCAL_FILE_NODE_NAMES = {"source_stop", "sink_stop", "dataset_stop"}


def _normalize_node_id(raw) -> str:
    """把 node-1 / node_1 / node1 统一成 node_N 格式。"""
    if raw is None:
        return ""
    text = str(raw)
    digits = "".join(ch for ch in text if ch.isdigit())
    return f"node_{digits}" if digits else text


def _stringify_param_value(value) -> str:
    """把参数值统一转成字符串（布尔按 true/false，其他 str 化）。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    return str(value)


def _restore_param_value(param_type, raw_value):
    """按 param_type 把 DSL 中的字符串参数值还原成简易版的原生类型。"""
    if raw_value is None:
        return ""
    if isinstance(raw_value, (dict, list)):
        return raw_value
    text = raw_value if isinstance(raw_value, str) else str(raw_value)
    if text == "":
        return ""
    ptype = (param_type or "").lower()
    if ptype in ("bool", "boolean"):
        return text.strip().lower() in ("true", "1", "yes")
    if ptype in ("int", "integer"):
        try:
            return int(text)
        except ValueError:
            return text
    if ptype in ("float", "double", "number"):
        try:
            return float(text)
        except ValueError:
            return text
    return text


def _skill_param_meta(skill: DagSkill, which: str) -> dict:
    """取 skill 的 input/output 参数元数据，返回 {param_name: meta}。"""
    container = getattr(skill, which, None) or {}
    params = container.get("params") if isinstance(container, dict) else None
    meta = {}
    for p in params or []:
        name = p.get("name")
        if name:
            meta[name] = p
    return meta


_OUTPUT_TYPE_SUFFIX = {
    "csv_file": ".csv",
    "csv": ".csv",
    "json_file": ".json",
    "json": ".json",
    "jsonl_file": ".jsonl",
    "jsonl": ".jsonl",
    "txt": ".txt",
    "text": ".txt",
    "text_file": ".txt",
    "xlsx": ".xlsx",
    "xls": ".xls",
    "excel": ".xlsx",
    "excel_file": ".xlsx",
    "pdf": ".pdf",
    "pdf_file": ".pdf",
    "markdown_file": ".md",
    "html": ".html",
    "html_file": ".html",
    "xml": ".xml",
    "xml_file": ".xml",
    "yaml": ".yaml",
    "yaml_file": ".yaml",
    "yml": ".yml",
    "parquet": ".parquet",
    "parquet_file": ".parquet",
}


def _default_output_value(param_name: str, param_type) -> str:
    """输出参数缺省值：按类型后缀生成确定性相对路径名。

    无已知后缀类型（如 directory / integer）时返回空串，由运行时兜底处理。
    """
    suffix = _OUTPUT_TYPE_SUFFIX.get(str(param_type or "").strip().lower(), "")
    return f"{param_name}{suffix}" if suffix else ""


def _build_name_id_maps(nodes: list):
    """构建 node_name / node_id 双向映射（node_id 统一成 node_N）。"""
    name_to_id, id_to_name = {}, {}
    for n in nodes:
        nid = _normalize_node_id(n.get("node_id"))
        name = n.get("node_name")
        if name:
            name_to_id[name] = nid
        if nid:
            id_to_name[nid] = name
    return name_to_id, id_to_name


def _resolve_node_id(ref, name_to_id: dict, id_to_name: dict):
    """把引用值（可能是 node_name 或 node_id）解析成规范 node_id。"""
    if ref in name_to_id:
        return name_to_id[ref]
    if ref in id_to_name:
        return ref
    normalized = _normalize_node_id(ref)
    return normalized if normalized in id_to_name else None


def dag_json_to_dsl(dag_json: dict, message_id: str = None, dag_task_id: str = None) -> dict:
    """简易版 DAG JSON -> 画板 DSL JSON。

    - 节点坐标、参数值（含输出参数值）均原样保留
    - 参数按数据库 skill 元数据拆分为 input_params / output_params；DAG 中未给出的参数不补齐（避免空值破坏类型），仅输出槽位缺失时按元数据补声明
    - 引用关系同时写入 binding，edges 由 binding 去重重建
    """
    # 防御性解包：兼容前端是否多包一层 {"dag_json": {...}, "dag_task_id": "..."} 的 Body 包装
    if dag_json.get("nodes") is None and isinstance(dag_json.get("dag_json"), dict):
        log.warning("dag_json_to_dsl: dag_json 外层有 dag_json 包装，自动解包")
        if dag_task_id is None:
            dag_task_id = dag_json.get("dag_task_id")
        if message_id is None:
            message_id = dag_json.get("message_id")
        dag_json = dag_json["dag_json"]

    task = dag_json.get("task") or {}
    nodes = dag_json.get("nodes") or []

    skill_names = []
    for n in nodes:
        sn = n.get("skill_name")
        if sn and sn not in skill_names:
            skill_names.append(sn)
    skill_map = get_dag_skills_by_names(skill_names)

    name_to_id, id_to_name = _build_name_id_maps(nodes)

    # 预先构建 "源 node_id → 有效输出参数名" 映射，供后续引用校验兜底使用。
    # 内置节点（source_stop / sink_stop）即使 DB 里查不到 skill 元数据，也有固定的输出定义。
    _BUILTIN_OUTPUTS = {
        "source_stop": ["output"],
        "sink_stop": [],       # sink_stop 是终端节点，没有输出
    }
    source_outputs_map = {}
    for n in nodes:
        nid = _normalize_node_id(n.get("node_id"))
        sn = n.get("skill_name")
        builtin_fallback = _BUILTIN_OUTPUTS.get(sn)
        if builtin_fallback is not None:
            source_outputs_map[nid] = list(builtin_fallback)
            continue
        skill = skill_map.get(sn)
        output_meta = _skill_param_meta(skill, "output_params") if skill else {}
        # 也把节点 params 里声明的 output value 算上，避免 DB 元数据缺失时校验失败
        declared = set(output_meta.keys())
        for k in (n.get("params") or {}).keys():
            if k in output_meta:
                declared.add(k)
        source_outputs_map[nid] = list(declared)

    def _resolve_source_param(src_id: str, source_param: str) -> str:
        """校验引用的 source_param 是否为源节点合法输出，不合法则兜底修正并打 warning。"""
        if src_id is None:
            return source_param
        valid = source_outputs_map.get(src_id, [])
        if not valid:
            log.warning("dag_json_to_dsl: 源节点 %s 没有任何输出参数，引用 %s 悬空", src_id, source_param)
            return source_param
        if source_param in valid:
            return source_param
        # 内置节点兜底：source_stop 永远兜底到 "output"
        src_node_name = id_to_name.get(src_id, src_id)
        log.warning(
            "dag_json_to_dsl: 引用源节点 [%s] 的输出参数 '%s' 不在其合法输出列表 %s 中，自动修正为第一个 '%s'",
            src_node_name, source_param, valid, valid[0],
        )
        return valid[0]

    dsl_nodes, bindings = [], []
    for n in nodes:
        nid = _normalize_node_id(n.get("node_id"))
        skill_name = n.get("skill_name")
        skill = skill_map.get(skill_name)

        input_meta = _skill_param_meta(skill, "input_params") if skill else {}
        output_meta = _skill_param_meta(skill, "output_params") if skill else {}
        builtin_id, builtin_type = _BUILTIN_STOP_SKILLS.get(skill_name, (None, None))
        skill_type = (skill.skill_type if skill else "") or builtin_type or ""
        # 按 skill_name 判断，避免 skill_type 中英文口径不一致
        value_source = "local_file" if skill_name in _LOCAL_FILE_NODE_NAMES else "user_input"

        input_list, output_list = [], []
        provided_outputs = set()
        for key, val in (n.get("params") or {}).items():
            if key in output_meta:
                om = output_meta[key]
                value = _stringify_param_value(val)
                if not value.strip():
                    value = _default_output_value(key, om.get("type"))
                output_list.append({
                    "param_name": key,
                    "param_type": om.get("type", "String"),
                    "param_value": value,
                    "role": om.get("role", ""),
                })
                provided_outputs.add(key)
                continue

            meta = input_meta.get(key, {})
            base = {
                "name": key,
                "required": bool(meta.get("required", False)),
                "param_name": key,
                "param_type": meta.get("type", "String"),
                "role": meta.get("role", ""),
            }
            if isinstance(val, dict) and "source_node" in val:
                src_id = _resolve_node_id(val.get("source_node"), name_to_id, id_to_name)
                original_source_param = val.get("source_param")
                fixed_source_param = _resolve_source_param(src_id, original_source_param)
                base["value_mode"] = "reference"
                base["param_value"] = {
                    "source_node": id_to_name.get(src_id),
                    "source_param": fixed_source_param,
                }
                base["value_source"] = value_source
                input_list.append(base)
                bindings.append({
                    "binding_id": uuid.uuid4().hex[:16],
                    "to_node_id": nid,
                    "from_node_id": src_id,
                    "to_param_name": key,
                    "from_param_name": fixed_source_param,
                })
            else:
                base["value_mode"] = "manual"
                base["param_value"] = _stringify_param_value(val)
                base["value_source"] = value_source
                input_list.append(base)

        # DAG 中未给出的输入参数不补齐；输出槽位缺失时按元数据补声明（作为 binding 引用目标与端口渲染）
        for pname, meta in output_meta.items():
            if pname in provided_outputs:
                continue
            output_list.append({
                "param_name": pname,
                "param_type": meta.get("type", "String"),
                "param_value": _default_output_value(pname, meta.get("type")),
                "role": meta.get("role", ""),
            })

        dsl_nodes.append({
            "skill": {
                "name_zh": (skill.name_zh if skill else "") or "",
                "skill_id": builtin_id or (skill.skill_id if skill else skill_name) or skill_name,
                "icon_path": (skill.icon_path if skill else "") or "",
                "skill_name": skill_name,
                "skill_type": skill_type,
                "description": (skill.description if skill else "") or "",
            },
            "node_id": nid,
            "position": n.get("position") or {"x": 0, "y": 0},
            "node_name": n.get("node_name"),
            "node_type": "operator",
            "input_params": input_list,
            "output_params": output_list,
        })

    edges, seen = [], set()
    for b in bindings:
        pair = (b["from_node_id"], b["to_node_id"])
        if pair in seen or None in pair:
            continue
        seen.add(pair)
        edges.append({
            "edge_id": f"edge-{b['from_node_id']}-{b['to_node_id']}",
            "to_node_id": b["to_node_id"],
            "from_node_id": b["from_node_id"],
            "to_port": b["to_param_name"],
            "from_port": b["from_param_name"],
        })

    return {
        "task": {
            "message_id": message_id or "",
            "dag_task_id": dag_task_id or uuid.uuid4().hex,
            "description": task.get("description", ""),
            "dag_task_name": task.get("name", ""),
        },
        "edges": edges,
        "nodes": dsl_nodes,
        "bindings": bindings,
        "dsl_version": "1.0",
    }


def dsl_json_to_dag(dsl_json: dict) -> dict:
    """画板 DSL JSON -> 简易版 DAG JSON。

    - 引用关系以 bindings（node_id）为准，回填为源节点的 node_name
    - input_params / output_params 合回扁平 params，空的可选输入参数省略
    """
    # 防御性解包：兼容前端是否多包一层 {"dsl_json": {...}} 的 Body 包装
    if dsl_json.get("nodes") is None and isinstance(dsl_json.get("dsl_json"), dict):
        log.warning("dsl_json_to_dag: dsl_json 外层有 dsl_json 包装，自动解包")
        dsl_json = dsl_json["dsl_json"]

    task = dsl_json.get("task") or {}
    nodes = dsl_json.get("nodes") or []
    bindings = dsl_json.get("bindings") or []

    name_to_id, id_to_name = _build_name_id_maps(nodes)

    binding_index = {}
    for b in bindings:
        key = (_normalize_node_id(b.get("to_node_id")), b.get("to_param_name"))
        binding_index[key] = b

    out_nodes = []
    for n in nodes:
        nid = _normalize_node_id(n.get("node_id"))
        skill = n.get("skill") or {}
        params = {}

        for p in (n.get("input_params") or []):
            pname = p.get("param_name") or p.get("name")
            if not pname:
                continue
            if p.get("value_mode") == "reference":
                b = binding_index.get((nid, pname))
                if b:
                    from_id = _normalize_node_id(b.get("from_node_id"))
                    params[pname] = {
                        "source_node": id_to_name.get(from_id),
                        "source_param": b.get("from_param_name"),
                    }
                else:
                    pv = p.get("param_value") or {}
                    params[pname] = {
                        "source_node": pv.get("source_node"),
                        "source_param": pv.get("source_param"),
                    }
            else:
                raw = p.get("param_value", "")
                if not p.get("required", False) and (raw is None or raw == ""):
                    continue
                params[pname] = _restore_param_value(p.get("param_type"), raw)

        for p in (n.get("output_params") or []):
            pname = p.get("name") or p.get("param_name")
            if pname:
                params[pname] = _stringify_param_value(p.get("param_value"))

        out_nodes.append({
            "node_id": nid,
            "node_name": n.get("node_name"),
            "skill_name": skill.get("skill_name"),
            "position": n.get("position") or {"x": 0, "y": 0},
            "params": params,
        })

    return {
        "task": {
            "name": task.get("dag_task_name", ""),
            "description": task.get("description", ""),
        },
        "nodes": out_nodes,
    }