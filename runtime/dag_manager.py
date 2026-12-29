import json
import uuid
from contextlib import closing
from typing import List, Optional, Dict

import psycopg2
from psycopg2.extras import RealDictCursor
from database.postgres import get_connection
from runtime.skill_manage import init_dag_skills_to_database
from schemas.dag.dag_edge_schema import DagEdge
from schemas.dag.dag_node_input_param import DagNodeInputParamSet, DagNodeReferenceParam, DagNodeManualParam
from schemas.dag.dag_node_schema import DagNode
from schemas.dag.dag_obs import DagObs
from schemas.dag.dag_param_binding_schema import DagParamBinding
from schemas.dag.dag_skill_schema import DagSkill
from schemas.dag.dag_task_schema import DagTask, TaskStatus


def init_dag_db():
    conn = get_connection()
    cursor = conn.cursor()

    ddl_statements = [
        # dag_task
        """
        CREATE TABLE IF NOT EXISTS dag_task (
            id BIGSERIAL PRIMARY KEY,
            dag_task_id VARCHAR(128) NOT NULL,
            dag_task_name VARCHAR(255) NOT NULL,
            message_id VARCHAR(128),
            description TEXT,
            create_user_id VARCHAR(128) NOT NULL, 
            is_deleted INT NOT NULL DEFAULT 0,
            dag_task_type INT NOT NULL DEFAULT 0,
            create_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            update_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_dag_task_task_id ON dag_task(dag_task_id)",
        "CREATE INDEX IF NOT EXISTS idx_dag_task_message_id ON dag_task(message_id)",

        # dag_definition 用来存前端给的画板DSL Json
        """
        CREATE TABLE IF NOT EXISTS dag_definition (
            id BIGSERIAL PRIMARY KEY,
            definition_id VARCHAR(128) NOT NULL,
            dag_task_id VARCHAR(128) NOT NULL,
            revision INT NOT NULL DEFAULT 1,
            dsl_version VARCHAR(32) NOT NULL DEFAULT '1.0',
            definition_json JSONB NOT NULL,
            create_user_id VARCHAR(128) NOT NULL,
            is_current SMALLINT NOT NULL DEFAULT 1,
            create_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );""",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_dag_definition_definition_id ON dag_definition(definition_id)",
        "CREATE INDEX IF NOT EXISTS idx_dag_definition_task_id ON dag_definition(dag_task_id)",
        "CREATE INDEX IF NOT EXISTS idx_dag_definition_revision ON dag_definition(dag_task_id, revision)",
        "CREATE INDEX IF NOT EXISTS idx_dag_definition_current ON dag_definition(dag_task_id, is_current)",
        "CREATE INDEX IF NOT EXISTS idx_dag_definition_user ON dag_definition(create_user_id)",

        # Deprecated: legacy execution-node tracking. New DAG runs use
        # piflow_stop_job_run managed by piflow-python.
        """
        CREATE TABLE IF NOT EXISTS dag_execution_node (
            id BIGSERIAL PRIMARY KEY,
            execution_node_id VARCHAR(128) NOT NULL,
            execution_id VARCHAR(128) NOT NULL,
            dag_task_id VARCHAR(128) NOT NULL,
            node_id VARCHAR(128) NOT NULL,
            node_name VARCHAR(255) NOT NULL,
            skill_id VARCHAR(128),
            status VARCHAR(32) NOT NULL,
            input_snapshot JSONB,
            output_snapshot JSONB,
            error_message TEXT,
            start_time TIMESTAMP,
            end_time TIMESTAMP,
            created_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        
        CREATE UNIQUE INDEX IF NOT EXISTS
        idx_dag_execution_node_execution_node_id
        ON dag_execution_node(execution_node_id);
        
        CREATE INDEX IF NOT EXISTS
        idx_dag_execution_node_execution_id
        ON dag_execution_node(execution_id);
        
        CREATE INDEX IF NOT EXISTS
        idx_dag_execution_node_task_id
        ON dag_execution_node(dag_task_id);
        
        CREATE INDEX IF NOT EXISTS
        idx_dag_execution_node_node_id
        ON dag_execution_node(node_id);
        
        CREATE INDEX IF NOT EXISTS
        idx_dag_execution_node_status
        ON dag_execution_node(status);
        """


        # Deprecated: legacy task execution history. New DAG runs use
        # piflow_flow_run managed by piflow-python.
        """
        CREATE TABLE IF NOT EXISTS dag_task_execution_history (
            id BIGSERIAL PRIMARY KEY,
            execution_id VARCHAR(128) NOT NULL,
            execution_name VARCHAR(255) NOT NULL,
            dag_task_id VARCHAR(128) NOT NULL,
            dag_task_name VARCHAR(255) NOT NULL,
            status VARCHAR(32) NOT NULL,
            start_time TIMESTAMP,
            end_time TIMESTAMP,
            created_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_dag_task_execution_execution_id ON dag_task_execution_history(execution_id)",
        "CREATE INDEX IF NOT EXISTS idx_dag_task_execution_task_id ON dag_task_execution_history(dag_task_id)",
        "CREATE INDEX IF NOT EXISTS idx_dag_task_execution_status ON dag_task_execution_history(status)",

        # dag_skills
        """
        CREATE TABLE IF NOT EXISTS dag_skills (
            id BIGSERIAL PRIMARY KEY,
            skill_id VARCHAR(128) NOT NULL,
            skill_name VARCHAR(255) NOT NULL,
            name_zh TEXT,
            display_name_en VARCHAR(128),
            description TEXT,
            skill_path TEXT,
            file_path TEXT,
            input_params JSONB NOT NULL DEFAULT '{}'::jsonb,
            output_params JSONB NOT NULL DEFAULT '{}'::jsonb,
            dynamic_ports JSONB DEFAULT '{}'::jsonb,
            skill_type VARCHAR(128),
            language VARCHAR(64),
            command TEXT,
            icon_path TEXT,
            version VARCHAR(64),
            disciplinary_field VARCHAR(255),
            publisher VARCHAR(32) NOT NULL DEFAULT 'PRIVATE',
            publisher_id VARCHAR(64),
            create_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            update_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            is_deleted INT NOT NULL DEFAULT 0
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_dag_skills_skill_id ON dag_skills(skill_id)",
        "CREATE INDEX IF NOT EXISTS idx_dag_skills_skill_name ON dag_skills(skill_name)",
        "CREATE INDEX IF NOT EXISTS idx_dag_skills_skill_type ON dag_skills(skill_type)",
        "CREATE INDEX IF NOT EXISTS idx_dag_skills_language ON dag_skills(language)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_dag_skills_name_version ON dag_skills(skill_name, version)",
        "CREATE INDEX IF NOT EXISTS idx_dag_skills_publisher_id ON dag_skills(publisher_id)",

        # user
        """
        CREATE TABLE IF NOT EXISTS sys_user (
            id BIGSERIAL PRIMARY KEY,
            
            user_id VARCHAR(64) NOT NULL UNIQUE,
            
            username VARCHAR(128) NOT NULL UNIQUE,
            
            password_hash VARCHAR(255) NOT NULL,
            
            nickname VARCHAR(128),
            
            is_admin SMALLINT NOT NULL DEFAULT 0,
            
            is_deleted SMALLINT NOT NULL DEFAULT 0,
            
            create_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_sys_user_user_id ON sys_user(user_id)",
    ]

    for ddl in ddl_statements:
        cursor.execute(ddl)

    # init_schedule_tables(cursor)

    # 执行数据库迁移
    migrate_dag_skills(cursor)
    migrate_dag_task(cursor)

    conn.commit()
    cursor.close()
    conn.close()

def migrate_dag_skills(cursor):
    """
    对 dag_skills 表进行增量迁移。
    可重复执行，不会影响已迁移的数据库。
    """

    # 新增 disciplinary_field
    cursor.execute("""
        ALTER TABLE dag_skills
        ADD COLUMN IF NOT EXISTS disciplinary_field VARCHAR(255);
    """)

    # 新增 publisher
    cursor.execute("""
        ALTER TABLE dag_skills
        ADD COLUMN IF NOT EXISTS publisher VARCHAR(32)
        NOT NULL DEFAULT 'PRIVATE';
    """)

    # （可选）确保 publisher 默认值正确
    cursor.execute("""
        ALTER TABLE dag_skills
        ALTER COLUMN publisher SET DEFAULT 'PRIVATE';
    """)

    # 新增 dynamic_ports
    cursor.execute("""
        ALTER TABLE dag_skills
        ADD COLUMN IF NOT EXISTS dynamic_ports JSONB DEFAULT '{}'::jsonb;
    """)

    # 新增 display_name_en（展示用英文名，不参与 skill 逻辑）
    cursor.execute("""
        ALTER TABLE dag_skills
        ADD COLUMN IF NOT EXISTS display_name_en VARCHAR(128);
    """)

    # 新增 publisher_id（私有算子的创建人 user_id）
    cursor.execute("""
        ALTER TABLE dag_skills
        ADD COLUMN IF NOT EXISTS publisher_id VARCHAR(64);
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_dag_skills_publisher_id ON dag_skills(publisher_id);
    """)

def migrate_dag_task(cursor):
    """
    对 dag_task 表进行增量迁移。
    可重复执行，不会影响已迁移的数据库。
    """

    # 新增 thread_id：画板任务关联的智能会话（一对一）
    cursor.execute("""
        ALTER TABLE dag_task
        ADD COLUMN IF NOT EXISTS thread_id VARCHAR(128);
    """)

    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_dag_task_thread_id ON dag_task(thread_id);
    """)

def bind_thread_to_task(
    thread_id: str,
    dag_task_id: str,
    only_if_empty: bool = False,
) -> bool:
    """
    把会话 thread_id 绑定到画板任务 dag_task。

    仅按 dag_task_id 定位任务，不校验 create_user_id：
    创建任务走登录态（哈希 user_id），而对话接口的 user_id 来自请求体，两者可能不一致。

    only_if_empty=True 时仅在该任务尚未绑定会话时写入（用于对话时的自动补齐，避免抢占）；
    False 时直接覆盖（用于前端显式指定关联）。
    返回是否发生了写入。
    """
    if not thread_id or not dag_task_id:
        return False

    where = "dag_task_id=%s AND is_deleted=0"
    if only_if_empty:
        where += " AND (thread_id IS NULL OR thread_id='')"

    try:
        with closing(get_connection()) as conn:
            with conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        f"""
                        UPDATE dag_task
                        SET thread_id=%s, update_time=CURRENT_TIMESTAMP
                        WHERE {where}
                        """,
                        (thread_id, dag_task_id),
                    )
                    return cursor.rowcount > 0
    except Exception as e:
        raise RuntimeError("bind_thread_to_task failed") from e

def get_thread_id_by_dag_task(dag_task_id: str) -> Optional[str]:
    """根据画板任务 id 查询其关联的会话 thread_id，未关联返回 None。"""
    if not dag_task_id:
        return None

    try:
        with closing(get_connection()) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT thread_id
                    FROM dag_task
                    WHERE dag_task_id=%s AND is_deleted=0
                    """,
                    (dag_task_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    return None
                return row[0]
    except Exception as e:
        raise RuntimeError("get_thread_id_by_dag_task failed") from e

def get_dag_task_by_thread(thread_id: str) -> Optional[dict]:
    """根据会话 thread_id 查询其关联的画板任务全量信息，未关联返回 None。"""
    if not thread_id:
        return None

    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT dt.id, dt.dag_task_id, dt.dag_task_name, dt.message_id,
                           dt.description, dt.create_user_id, dt.is_deleted,
                           dt.dag_task_type, dt.create_time, dt.update_time,
                           dt.thread_id, pfr.status, pfr.finished_at
                    FROM dag_task dt
                    LEFT JOIN LATERAL (
                        SELECT status, started_at, finished_at
                        FROM piflow_flow_run
                        WHERE flow_uuid = dt.dag_task_id
                        ORDER BY started_at DESC NULLS LAST
                        LIMIT 1
                    ) pfr ON true
                    WHERE dt.thread_id=%s AND dt.is_deleted=0
                    ORDER BY dt.create_time DESC
                    LIMIT 1
                    """,
                    (thread_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    return None
                return dict(row)
    except Exception as e:
        raise RuntimeError("get_dag_task_by_thread failed") from e

def insert_dag_task(
    dag_task_name: str,
    message_id: str = None,
    description: str = None,
    create_user_id: str = None,
    dag_task_type: int = 0,
):
    dag_task_id = uuid.uuid4().hex

    try:
        with closing(get_connection()) as conn:
            with conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO dag_task (
                            dag_task_id, dag_task_name, message_id,
                            description, create_user_id, dag_task_type
                        )
                        VALUES (%s, %s, %s, %s, %s, %s)
                        RETURNING id, dag_task_id
                        """,
                        (dag_task_id, dag_task_name, message_id, description, create_user_id, dag_task_type),
                    )
                    row = cursor.fetchone()
                    if not row:
                        return None
                    return {"id": row[0], "dag_task_id": row[1]}
    except Exception as e:
        raise RuntimeError("insert_dag_task failed") from e

# 画板记录新增
def insert_dag_definition(
    conn,
    dag_task_id: str,
    create_user_id: str,
    revision: int = 1,
    definition_json: dict = None,
):
    definition_id = uuid.uuid4().hex

    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO dag_definition(
                    definition_id,
                    dag_task_id,
                    revision,
                    definition_json,
                    create_user_id,
                    is_current
                )
                VALUES(%s, %s, %s,  %s::jsonb, %s, 1)
                """,
                (definition_id, dag_task_id, revision,  psycopg2.extras.Json(definition_json), create_user_id,),
            )
            return definition_id
    except Exception as e:
        raise RuntimeError("insert_dag_definition failed") from e

def _parse_input_params_from_db(raw: Optional[dict]) -> DagNodeInputParamSet:
    param_set = DagNodeInputParamSet()
    if raw is None:
        return param_set
    items = raw.get("input_params") or []
    for item in items:
        if item.get("value_mode") == "reference":
            param_set.add_param(DagNodeReferenceParam(
                param_name=item["param_name"],
                binding_id=item["binding_id"],
            ))
        else:
            param_set.add_param(DagNodeManualParam(
                param_name=item["param_name"],
                param_type=item.get("param_type", "String"),
                param_value=item.get("param_value", ""),
                value_source=item.get("value_source", "local_file"),
            ))
    return param_set

def get_dag_task(dag_task_id: str) -> Optional[DagTask]:
    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT id, dag_task_id, dag_task_name, message_id,
                           description, create_user_id, is_deleted,
                           dag_task_type, create_time, update_time, thread_id
                    FROM dag_task
                    WHERE dag_task_id = %s AND is_deleted = 0
                    """,
                    (dag_task_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    return None
                return DagTask(
                    dag_task_id=row["dag_task_id"],
                    dag_task_name=row["dag_task_name"],
                    message_id=row.get("message_id"),
                    description=row.get("description"),
                    create_user_id=row.get("create_user_id"),
                    db_id=row["id"],
                    is_deleted=row["is_deleted"],
                    dag_task_type=row.get("dag_task_type", 0),
                    create_time=row.get("create_time"),
                    update_time=row.get("update_time"),
                    thread_id=row.get("thread_id"),
                )
    except Exception as e:
        raise RuntimeError("get_dag_task failed") from e

def list_dag_tasks(
    create_user_id: str,
    page: int = 1,
    page_size: int = 20,
    keyword: str = None,
) -> dict:
    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                conditions = ["dt.is_deleted = 0", "dt.create_user_id = %s"]
                params = [create_user_id]

                if keyword:
                    conditions.append("dt.dag_task_name LIKE %s")
                    params.append(f"%{keyword}%")

                where = " AND ".join(conditions)

                cursor.execute(
                    f"SELECT COUNT(*) AS total FROM dag_task dt WHERE {where}",
                    params,
                )
                total = cursor.fetchone()["total"]

                offset = (page - 1) * page_size
                cursor.execute(
                    f"""
                    SELECT dt.id, dt.dag_task_id, dt.dag_task_name, dt.message_id,
                           dt.description, dt.create_user_id, dt.is_deleted,
                           dt.dag_task_type, dt.create_time, dt.update_time, pfr.status, pfr.finished_at
                    FROM dag_task dt
                    LEFT JOIN LATERAL (
                        SELECT status, started_at, finished_at
                        FROM piflow_flow_run
                        WHERE flow_uuid = dt.dag_task_id
                        ORDER BY started_at DESC NULLS LAST
                        LIMIT 1
                    ) pfr ON true
                    WHERE {where}
                    ORDER BY update_time DESC
                    LIMIT %s OFFSET %s
                    """,
                    params + [page_size, offset],
                )
                rows = cursor.fetchall()

                tasks = [
                    DagTask(
                        dag_task_id=row["dag_task_id"],
                        dag_task_name=row["dag_task_name"],
                        message_id=row.get("message_id"),
                        description=row.get("description"),
                        # create_user_id=row.get("create_user_id"),
                        db_id=row["id"],
                        # is_deleted=row["is_deleted"],
                        dag_task_type=row.get("dag_task_type", 0),
                        create_time=row.get("create_time"),
                        update_time=row.get("update_time"),
                        task_status=TaskStatus(row.get("status") or TaskStatus.NOT_SUBMITTED, row.get("finished_at"))
                    )
                    for row in rows
                ]

                return {
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                    "data": tasks,
                }
    except Exception as e:
        raise RuntimeError("list_dag_tasks failed") from e

def get_dag_skill(skill_id: str) -> Optional[DagSkill]:
    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT id, skill_id, skill_name, name_zh, display_name_en, description, skill_path, file_path,
                           input_params, output_params, dynamic_ports, skill_type,
                           language, command, icon_path, version,
                           disciplinary_field, publisher,
                           create_time, update_time, is_deleted
                    FROM dag_skills
                    WHERE skill_id = %s AND (publisher = 'COMMUNITY' OR is_deleted = 0)
                    """,
                    (skill_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    return None
                return DagSkill(
                    skill_id=row["skill_id"],
                    skill_name=row["skill_name"],
                    name_zh=row.get("name_zh"),
                    display_name_en=row.get("display_name_en"),
                    version=row.get("version", "1.0.0"),
                    description=row.get("description"),
                    skill_path=row.get("skill_path"),
                    file_path=row.get("file_path"),
                    input_params=row.get("input_params"),
                    output_params=row.get("output_params"),
                    dynamic_ports=row.get("dynamic_ports"),
                    skill_type=row.get("skill_type"),
                    language=row.get("language"),
                    command=row.get("command"),
                    icon_path=row.get("icon_path"),
                    disciplinary_field=row.get("disciplinary_field"),
                    publisher=row.get("publisher"),
                    db_id=row["id"],
                    create_time=row.get("create_time"),
                    update_time=row.get("update_time"),
                    is_deleted=row["is_deleted"],
                )
    except Exception as e:
        raise RuntimeError("get_dag_skill failed") from e


def get_dag_skills_by_names(skill_names: List[str]) -> Dict[str, DagSkill]:
    """按 skill_name 批量查询 dag_skills，返回 {skill_name: DagSkill}。

    同名多版本时取版本号最大者；内置系统节点（source_stop/sink_stop 等）与普通算子
    统一按 skill_name 匹配，避免依赖 skill_id 的 <skill_name>_<version> 拼接规则。
    """
    names = [n for n in dict.fromkeys(skill_names or []) if n]
    if not names:
        return {}

    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT id, skill_id, skill_name, name_zh, display_name_en, description, skill_path, file_path,
                           input_params, output_params, dynamic_ports, skill_type,
                           language, command, icon_path, version,
                           disciplinary_field, publisher,
                           create_time, update_time, is_deleted
                    FROM dag_skills
                    WHERE skill_name = ANY(%s) AND (publisher = 'COMMUNITY' OR is_deleted = 0)
                    ORDER BY version DESC
                    """,
                    (names,),
                )
                rows = cursor.fetchall()

        result: Dict[str, DagSkill] = {}
        for row in rows:
            name = row["skill_name"]
            if name in result:
                continue
            result[name] = DagSkill(
                skill_id=row["skill_id"],
                skill_name=name,
                name_zh=row.get("name_zh"),
                display_name_en=row.get("display_name_en"),
                version=row.get("version", "1.0.0"),
                description=row.get("description"),
                skill_path=row.get("skill_path"),
                file_path=row.get("file_path"),
                input_params=row.get("input_params"),
                output_params=row.get("output_params"),
                dynamic_ports=row.get("dynamic_ports"),
                skill_type=row.get("skill_type"),
                language=row.get("language"),
                command=row.get("command"),
                icon_path=row.get("icon_path"),
                disciplinary_field=row.get("disciplinary_field"),
                publisher=row.get("publisher"),
                db_id=row["id"],
                create_time=row.get("create_time"),
                update_time=row.get("update_time"),
                is_deleted=row["is_deleted"],
            )
        return result
    except Exception as e:
        raise RuntimeError("get_dag_skills_by_names failed") from e


def list_dag_skills(
    page: int = 1,
    page_size: int = 20,
    keyword: str = None,
    skill_type: str = None,
    version: str = None,
) -> dict:
    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                conditions = ["is_deleted = 0"]
                params = []

                if keyword:
                    conditions.append("skill_name LIKE %s")
                    params.append(f"%{keyword}%")

                if skill_type:
                    conditions.append("skill_type = %s")
                    params.append(skill_type)

                if version:
                    conditions.append("version = %s")
                    params.append(version)

                where = " AND ".join(conditions)

                cursor.execute(
                    f"SELECT COUNT(*) AS total FROM dag_skills WHERE {where}",
                    params,
                )
                total = cursor.fetchone()["total"]

                offset = (page - 1) * page_size
                cursor.execute(
                    f"""
                    SELECT id, skill_id, skill_name, name_zh, display_name_en, description, skill_path, file_path,
                           input_params, output_params, dynamic_ports, skill_type,
                           language, command, icon_path, version,
                           disciplinary_field, publisher,
                           create_time, update_time, is_deleted
                    FROM dag_skills
                    WHERE {where}
                    ORDER BY skill_name
                    LIMIT %s OFFSET %s
                    """,
                    params + [page_size, offset],
                )
                rows = cursor.fetchall()

                skills = [
                    DagSkill(
                        skill_id=row["skill_id"],
                        skill_name=row["skill_name"],
                        name_zh=row.get("name_zh"),
                        display_name_en=row.get("display_name_en"),
                        version=row.get("version", "1.0.0"),
                        description=row.get("description"),
                        skill_path=row.get("skill_path"),
                        file_path=row.get("file_path"),
                        input_params=row.get("input_params"),
                        output_params=row.get("output_params"),
                        dynamic_ports=row.get("dynamic_ports"),
                        skill_type=row.get("skill_type"),
                        language=row.get("language"),
                        command=row.get("command"),
                        icon_path=row.get("icon_path"),
                        disciplinary_field=row.get("disciplinary_field"),
                        publisher=row.get("publisher"),
                        db_id=row["id"],
                        create_time=row.get("create_time"),
                        update_time=row.get("update_time"),
                        is_deleted=row["is_deleted"],
                    )
                    for row in rows
                ]

                return {
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                    "data": skills,
                }
    except Exception as e:
        raise RuntimeError("list_dag_skills failed") from e


def list_dag_skills_by_type(
    page: int = None,
    page_size: int = None,
    keyword: str = None,
    skill_type: str = None,
    version: str = None,
    disciplinary_field: str = None,
    publisher: str = None,
    publisher_id: str = None,
    is_type_filter: bool = True,
    exclude_skill_types: Optional[List[str]] = None,
    exclude_skill_names: Optional[List[str]] = None,
) -> dict:
    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                conditions = ["(publisher = 'COMMUNITY' OR is_deleted = 0)"]
                params = []

                if keyword:
                    conditions.append("(skill_name LIKE %s OR name_zh LIKE %s)")
                    params.append(f"%{keyword}%")
                    params.append(f"%{keyword}%")

                if skill_type:
                    conditions.append("skill_type = %s")
                    params.append(skill_type)

                if version:
                    conditions.append("version = %s")
                    params.append(version)

                if disciplinary_field:
                    conditions.append("disciplinary_field = %s")
                    params.append(disciplinary_field)

                if publisher:
                    conditions.append("publisher = %s")
                    params.append(publisher)

                if publisher_id:
                    # 私有算子按创建人隔离：历史 publisher_id 为空的记录保持对所有用户可见
                    conditions.append("(publisher_id = %s OR publisher_id IS NULL)")
                    params.append(publisher_id)

                if exclude_skill_types:
                    placeholders = ", ".join(["%s"] * len(exclude_skill_types))
                    conditions.append(f"COALESCE(skill_type, '') NOT IN ({placeholders})")
                    params.extend(exclude_skill_types)

                if exclude_skill_names:
                    placeholders = ", ".join(["%s"] * len(exclude_skill_names))
                    conditions.append(f"skill_name NOT IN ({placeholders})")
                    params.extend(exclude_skill_names)

                where = " AND ".join(conditions)

                cursor.execute(
                    f"SELECT COUNT(*) AS total FROM dag_skills WHERE {where}",
                    params,
                )
                total = cursor.fetchone()["total"]

                if is_type_filter:
                    order_by = "ORDER BY skill_type, skill_name"
                else:
                    order_by = "ORDER BY CASE WHEN disciplinary_field = '化工' THEN 0 ELSE 1 END, skill_name"

                select_cols = """
                    SELECT id, skill_id, skill_name, name_zh, display_name_en, description, skill_path, file_path,
                           input_params, output_params, dynamic_ports, skill_type,
                           language, command, icon_path, version,
                           disciplinary_field, publisher,
                           create_time, update_time, is_deleted
                """

                if page is not None and page_size is not None:
                    offset = (page - 1) * page_size
                    cursor.execute(
                        f"{select_cols} FROM dag_skills WHERE {where} {order_by} LIMIT %s OFFSET %s",
                        params + [page_size, offset],
                    )
                else:
                    cursor.execute(
                        f"{select_cols} FROM dag_skills WHERE {where} {order_by}",
                        params,
                    )
                rows = cursor.fetchall()

                def _row_to_dag_skill(row):
                    return DagSkill(
                        skill_id=row["skill_id"],
                        skill_name=row["skill_name"],
                        name_zh=row.get("name_zh"),
                        display_name_en=row.get("display_name_en"),
                        version=row.get("version", "1.0.0"),
                        description=row.get("description"),
                        skill_path=row.get("skill_path"),
                        file_path=row.get("file_path"),
                        input_params=row.get("input_params"),
                        output_params=row.get("output_params"),
                        dynamic_ports=row.get("dynamic_ports"),
                        skill_type=row["skill_type"],
                        language=row.get("language"),
                        command=row.get("command"),
                        icon_path=row.get("icon_path"),
                        disciplinary_field=row.get("disciplinary_field"),
                        publisher=row.get("publisher"),
                        db_id=row["id"],
                        create_time=row.get("create_time"),
                        update_time=row.get("update_time"),
                        is_deleted=row["is_deleted"],
                    )

                if not is_type_filter:
                    data = [_row_to_dag_skill(row) for row in rows]
                else:
                    groups = {}
                    for row in rows:
                        st = row["skill_type"] or "未分类"
                        if st not in groups:
                            groups[st] = []
                        groups[st].append(_row_to_dag_skill(row))

                    data = sorted(
                        [
                            {"groupName": t, "DagSkillInfoList": skills}
                            for t, skills in groups.items()
                        ],
                        key=lambda g: len(g["DagSkillInfoList"]),
                        reverse=True,
                    )

                result = {
                    "total": total,
                    "data": data,
                }
                if page is not None and page_size is not None:
                    result["page"] = page
                    result["page_size"] = page_size
                return result
    except Exception as e:
        raise RuntimeError("list_dag_skills_by_type failed") from e


def get_thread_id_by_message_id(conn, message_id: str) -> Optional[str]:
    """根据消息 id 反查其所属会话 thread_id，用于自动创建任务时补齐会话绑定。

    消息 id 通常是 messages 表主键（数字）；附件表以字符串记录消息 id，
    因此对非数字的前端自定义消息 id 再兜底查一次 chat_files。
    """
    raw = str(message_id or "").strip()
    if not raw:
        return None

    with conn.cursor() as cursor:
        if raw.isdigit():
            cursor.execute(
                "SELECT thread_id FROM messages WHERE id=%s AND thread_id IS NOT NULL",
                (int(raw),),
            )
            row = cursor.fetchone()
            if row and row[0]:
                return row[0]

        cursor.execute(
            """
            SELECT thread_id
            FROM chat_files
            WHERE message_id=%s AND deleted=FALSE
            ORDER BY file_id DESC
            LIMIT 1
            """,
            (raw,),
        )
        row = cursor.fetchone()
        return row[0] if row and row[0] else None


# 创建或更新任务信息
def create_or_update_task(
    conn,
    task: Dict,
    create_user_id: str,
) -> str:

    dag_task_id = task.get("dag_task_id")

    dag_task_name = task.get("dag_task_name")
    description = task.get("description")
    message_id = task.get("message_id")
    thread_id = task.get("thread_id")

    with conn.cursor(
            cursor_factory=RealDictCursor
    ) as cursor:

        # task不存在 → 新建
        if not dag_task_id:

            dag_task_id = uuid.uuid4().hex

            # 自动创建任务时若未显式传入 thread_id，则按 message_id 反查会话补齐
            if not thread_id and message_id:
                thread_id = get_thread_id_by_message_id(conn, message_id)

            cursor.execute(
                """
                INSERT INTO dag_task(
                    dag_task_id,
                    dag_task_name,
                    message_id,
                    description,
                    create_user_id,
                    thread_id
                )
                VALUES(
                    %s,%s,%s,%s,%s,%s
                )
                """,
                (
                    dag_task_id,
                    dag_task_name,
                    message_id,
                    description,
                    create_user_id,
                    thread_id,
                )
            )

            return dag_task_id

        # 查询task是否存在
        cursor.execute(
            """
            SELECT id
            FROM dag_task
            WHERE dag_task_id=%s
            AND create_user_id=%s
            AND is_deleted=0
            """,
            (
                dag_task_id,
                create_user_id,
            )
        )

        row = cursor.fetchone()

        if row is None:
            raise ValueError(
                f"task not found: {dag_task_id}"
            )

        # 更新任务信息
        # thread_id 仅在显式传入时更新，避免普通编辑任务时把已有会话关联清空
        if thread_id:
            cursor.execute(
                """
                UPDATE dag_task
                SET
                    dag_task_name=%s,
                    description=%s,
                    message_id=%s,
                    thread_id=%s,
                    update_time=CURRENT_TIMESTAMP
                WHERE
                    dag_task_id=%s
                """,
                (
                    dag_task_name,
                    description,
                    message_id,
                    thread_id,
                    dag_task_id,
                )
            )
        else:
            cursor.execute(
                """
                UPDATE dag_task
                SET
                    dag_task_name=%s,
                    description=%s,
                    message_id=%s,
                    update_time=CURRENT_TIMESTAMP
                WHERE
                    dag_task_id=%s
                """,
                (
                    dag_task_name,
                    description,
                    message_id,
                    dag_task_id,
                )
            )

        return dag_task_id

# 获取画板下一个版本号
def get_next_revision(
    conn,
    dag_task_id: str,
    create_user_id: str,
) -> int:

    with conn.cursor() as cursor:

        cursor.execute(
            """
            SELECT
                COALESCE(MAX(revision),0)
            FROM dag_definition
            WHERE
                dag_task_id=%s
            AND
                create_user_id=%s
            """,
            (
                dag_task_id,
                create_user_id,
            )
        )

        row = cursor.fetchone()

        current_revision = row[0]

        return current_revision + 1

# 画板旧版本失效
def disable_current_definition(
    conn,
    dag_task_id: str,
    create_user_id: str,
):

    with conn.cursor() as cursor:

        cursor.execute(
            """
            UPDATE dag_definition
            SET
                is_current=0
            WHERE
                dag_task_id=%s
            AND
                create_user_id=%s
            AND
                is_current=1
            """,
            (
                dag_task_id,
                create_user_id,
            )
        )


def get_dag_task_by_id(
    conn,
    dag_task_id: str,
) -> Optional[dict]:
    """根据 dag_task_id 查询 dag_task 元数据，用于 save 时把 definition_json.task 纠正为数据库真实值。"""
    with conn.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            """
            SELECT dag_task_id, dag_task_name, message_id, description, thread_id
            FROM dag_task
            WHERE dag_task_id = %s AND is_deleted = 0
            """,
            (dag_task_id,),
        )
        return cursor.fetchone()


def update_dag_task_name(
    conn,
    dag_task_id: str,
    dag_task_name: str,
) -> None:
    """仅在任务名称为空/占位名称时由 save 调用，把占位名称替换为真实名称。"""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            UPDATE dag_task
            SET dag_task_name = %s, update_time = CURRENT_TIMESTAMP
            WHERE dag_task_id = %s AND is_deleted = 0
            """,
            (dag_task_name, dag_task_id),
        )


def delete_dag_task(
    conn,
    dag_task_id: str,
    create_user_id: str,
):
    with conn.cursor() as cursor:
        cursor.execute(
            """
            UPDATE dag_task
            SET
                is_deleted=1,
                update_time=CURRENT_TIMESTAMP
            WHERE
                dag_task_id=%s
            AND
                create_user_id=%s
            AND
                is_deleted=0
            """,
            (
                dag_task_id,
                create_user_id,
            )
        )
        if cursor.rowcount == 0:
            raise ValueError(f"task not found or already deleted: {dag_task_id}")

# 根据用户id与任务id查询DSL Json
def get_dag_definition_json(create_user_id: str, dag_task_id: str):
    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT definition_json
                    FROM dag_definition
                    WHERE dag_task_id = %s AND create_user_id = %s AND is_current = 1
                    """,
                    (dag_task_id, create_user_id),
                )
                row = cursor.fetchone()
                if row is None:
                    return None
                return row["definition_json"]
    except Exception as e:
        raise RuntimeError("get_dag_definition_json failed") from e

def get_current_definition_id(create_user_id: str, dag_task_id: str) -> Optional[str]:
    """根据用户id与任务id查询当前生效版本（is_current=1）的 definition_id。"""
    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT definition_id
                    FROM dag_definition
                    WHERE dag_task_id = %s AND create_user_id = %s AND is_current = 1
                    """,
                    (dag_task_id, create_user_id),
                )
                row = cursor.fetchone()
                if row is None:
                    return None
                return row["definition_id"]
    except Exception as e:
        raise RuntimeError("get_current_definition_id failed") from e


def get_dag_task_id_by_message_id(message_id: str) -> Optional[str]:
    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT dag_task_id
                    FROM dag_task
                    WHERE message_id = %s AND is_deleted = 0
                    """,
                    (message_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    return None
                return row["dag_task_id"]
    except Exception as e:
        raise RuntimeError("get_dag_task_id_by_message_id failed") from e

def get_skill_type_counts(
    exclude_skill_types: Optional[List[str]] = None,
    exclude_skill_names: Optional[List[str]] = None,
    publisher: str = None,
    publisher_id: str = None,
) -> list:
    try:
        with closing(get_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                conditions = ["is_deleted = 0"]
                params = []
                if publisher:
                    conditions.append("publisher = %s")
                    params.append(publisher)
                if publisher_id:
                    # 私有算子按创建人隔离：历史 publisher_id 为空的记录保持对所有用户可见
                    conditions.append("(publisher_id = %s OR publisher_id IS NULL)")
                    params.append(publisher_id)
                if exclude_skill_types:
                    placeholders = ", ".join(["%s"] * len(exclude_skill_types))
                    conditions.append(f"COALESCE(skill_type, '') NOT IN ({placeholders})")
                    params.extend(exclude_skill_types)
                if exclude_skill_names:
                    placeholders = ", ".join(["%s"] * len(exclude_skill_names))
                    conditions.append(f"skill_name NOT IN ({placeholders})")
                    params.extend(exclude_skill_names)
                where = " AND ".join(conditions)
                cursor.execute(
                    f"""
                    SELECT skill_type, COUNT(*) AS count
                    FROM dag_skills
                    WHERE {where}
                    GROUP BY skill_type
                    ORDER BY count desc
                    """,
                    params,
                )
                rows = cursor.fetchall()
                return [
                    {
                        "type": row["skill_type"] or "未分类",
                        "count": row["count"],
                    }
                    for row in rows
                ]
    except Exception as e:
        raise RuntimeError("get_skill_type_counts failed") from e

if __name__ == '__main__':
    try:
        init_dag_db()
        init_dag_skills_to_database()
        print("DAG database initialized successfully.")
    except Exception as e:
        print(f"Error initializing DAG database: {str(e)}")
