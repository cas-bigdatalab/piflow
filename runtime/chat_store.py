import os
import uuid
from typing import List, Dict

import psycopg2
from psycopg2.extras import Json, RealDictCursor

from infra.config_loader import get_settings
from runtime.skill_manage import init_skills_to_database


def _get_connection():
    settings = get_settings()
    db = settings.database
    return psycopg2.connect(
        host=db.host,
        port=db.port,
        user=db.user,
        password=db.password,
        dbname=db.name,
        connect_timeout=10,
    )


def init_db():
    conn = _get_connection()
    cursor = conn.cursor()

    ddl_statements = [
        """
        CREATE TABLE IF NOT EXISTS chat_threads (
            id SERIAL PRIMARY KEY,
            thread_id TEXT UNIQUE,
            user_id TEXT,
            title TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            deleted BOOLEAN DEFAULT FALSE
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS messages (
            id SERIAL PRIMARY KEY,
            user_id TEXT,
            thread_id TEXT,
            role TEXT,
            content TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
        # """
        # CREATE TABLE IF NOT EXISTS skills (
        #     id SERIAL PRIMARY KEY,
        #     name TEXT UNIQUE,
        #     description TEXT,
        #     icon_path TEXT,
        #     type TEXT,
        #     version TEXT DEFAULT '1.0.0',
        #     update_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        #     deleted BOOLEAN DEFAULT FALSE
        # )
        # """,
        """
        CREATE TABLE IF NOT EXISTS chat_files (
            file_id SERIAL PRIMARY KEY,
            user_id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            message_id TEXT NOT NULL,
            virtual_path TEXT NOT NULL,
            original_filename TEXT NOT NULL,
            type_code TEXT NOT NULL DEFAULT 'local',
            source_id TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            deleted BOOLEAN DEFAULT FALSE
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_messages_thread_id ON messages(thread_id)",
        "CREATE INDEX IF NOT EXISTS idx_messages_user_id ON messages(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_chat_threads_user_id ON chat_threads(user_id)",
        """
        CREATE TABLE IF NOT EXISTS chat_message_payloads (
            message_id INTEGER PRIMARY KEY,
            thread_id TEXT NOT NULL,
            schema_version TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload JSONB NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_chat_message_payloads_thread_id "
        "ON chat_message_payloads(thread_id)",
        # "CREATE INDEX IF NOT EXISTS idx_skills_name ON skills(name)",
        "CREATE INDEX IF NOT EXISTS idx_chat_files_user_id ON chat_files(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_chat_files_thread_id ON chat_files(thread_id)",
        "CREATE INDEX IF NOT EXISTS idx_chat_files_message_id ON chat_files(message_id)",
        """
        CREATE TABLE IF NOT EXISTS generating_skills (
            thread_id   VARCHAR(64) PRIMARY KEY,
            skill_name  VARCHAR(255) NOT NULL,
            skill_path  TEXT NOT NULL,
            status      VARCHAR(32) NOT NULL DEFAULT 'SUCCESS',
            created_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
    ]

    for ddl in ddl_statements:
        cursor.execute(ddl)

    cursor.execute(
        "ALTER TABLE chat_files ADD COLUMN IF NOT EXISTS type_code TEXT NOT NULL DEFAULT 'local'"
    )
    cursor.execute(
        "ALTER TABLE chat_files ADD COLUMN IF NOT EXISTS source_id TEXT NOT NULL DEFAULT ''"
    )

    conn.commit()
    cursor.close()

    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT EXISTS (
            SELECT FROM information_schema.tables
            WHERE table_name = 'skills'
        )
        """
    )
    table_exists = cursor.fetchone()[0]
    cursor.close()

    if table_exists:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM skills")
        cursor.close()
        conn.commit()
        # init_skills_to_database()

    conn.close()


def create_thread(user_id: str, thread_id: str, title: str = "新对话"):
    conn = _get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
    INSERT INTO chat_threads (thread_id, user_id, title)
    VALUES (%s, %s, %s)
    ON CONFLICT (thread_id) DO NOTHING
    """,
        (thread_id, user_id, title),
    )

    conn.commit()
    cursor.close()
    conn.close()


def get_thread(thread_id: str) -> Dict | None:
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
        SELECT thread_id, user_id, title, created_at, updated_at, deleted
        FROM chat_threads
        WHERE thread_id = %s
        """,
        (thread_id,),
    )
    row = cursor.fetchone()
    cursor.close()
    conn.close()
    return dict(row) if row else None


def ensure_thread_access(user_id: str, thread_id: str, title: str = "新对话") -> bool:
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
        SELECT thread_id, user_id, title, deleted
        FROM chat_threads
        WHERE thread_id = %s
        """,
        (thread_id,),
    )
    row = cursor.fetchone()

    if row is None:
        cursor.execute(
            """
            INSERT INTO chat_threads (thread_id, user_id, title, deleted)
            VALUES (%s, %s, %s, FALSE)
            """,
            (thread_id, user_id, title),
        )
        conn.commit()
        cursor.close()
        conn.close()
        return True

    row = dict(row)
    if row["user_id"] != user_id:
        cursor.close()
        conn.close()
        return False

    if row.get("deleted"):
        cursor.execute(
            """
            UPDATE chat_threads
            SET deleted = FALSE,
                title = COALESCE(NULLIF(title, ''), %s),
                updated_at = CURRENT_TIMESTAMP
            WHERE thread_id = %s
            """,
            (title, thread_id),
        )
        conn.commit()

    cursor.close()
    conn.close()
    return True


def create_transient_thread(user_id: str, title: str = "临时对话") -> str:
    thread_id = f"tmp_{uuid.uuid4().hex[:12]}"
    create_thread(user_id, thread_id, title)
    return thread_id


def delete_transient_thread(user_id: str, thread_id: str):
    delete_thread(user_id, thread_id)


def update_thread_time(thread_id: str):
    conn = _get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
    UPDATE chat_threads
    SET updated_at = CURRENT_TIMESTAMP
    WHERE thread_id = %s
    """,
        (thread_id,),
    )

    conn.commit()
    cursor.close()
    conn.close()


def get_user_threads(user_id: str):
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
        SELECT thread_id, title, updated_at
        FROM chat_threads
        WHERE user_id=%s AND deleted=FALSE
        ORDER BY updated_at DESC
    """,
        (user_id,),
    )

    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    return [dict(r) for r in rows]


def delete_thread(user_id: str, thread_id: str):
    conn = _get_connection()
    cursor = conn.cursor()

    # 只允许删除自己的
    cursor.execute(
        """
        UPDATE chat_threads
        SET deleted = TRUE
        WHERE thread_id = %s AND user_id = %s
    """,
        (thread_id, user_id),
    )

    conn.commit()
    cursor.close()
    conn.close()


def save_message(user_id: str, thread_id: str, role: str, content: str):
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    # 写消息
    cursor.execute(
        """
        INSERT INTO messages (user_id, thread_id, role, content)
        VALUES (%s, %s, %s, %s)
        RETURNING id, user_id, thread_id, role, content, created_at
        """,
        (user_id, thread_id, role, content),
    )
    row = cursor.fetchone()

    # 🔥 更新会话时间（用于排序）
    cursor.execute(
        """
    UPDATE chat_threads
    SET updated_at = CURRENT_TIMESTAMP
    WHERE thread_id = %s
    """,
        (thread_id,),
    )

    conn.commit()
    cursor.close()
    conn.close()

    return dict(row) if row else None


def get_messages(thread_id: str, limit: int = 50) -> List[Dict]:
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
        SELECT id, role, content FROM (
            SELECT id, role, content FROM messages
            WHERE thread_id=%s
            ORDER BY id DESC
            LIMIT %s
        ) AS recent
        ORDER BY id ASC
        """,
        (thread_id, limit),
    )

    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    return [dict(r) for r in rows]

def get_content_messages(thread_id: str, limit: int = 50) -> List[Dict]:
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
        SELECT id, role, content FROM (
            SELECT id, role, content FROM messages
            WHERE thread_id=%s AND role != 'system'
            ORDER BY id DESC
            LIMIT %s
        ) AS recent
        ORDER BY id ASC
        """,
        (thread_id, limit),
    )

    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    return [dict(r) for r in rows]


def get_chat_files(thread_id: str) -> List[Dict]:
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
        SELECT file_id, user_id, thread_id, message_id, virtual_path, original_filename,
               type_code, source_id, created_at
        FROM chat_files
        WHERE thread_id = %s AND deleted = FALSE
        ORDER BY file_id ASC
        """,
        (thread_id,),
    )

    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    return [dict(r) for r in rows]


def get_chat_files_by_message(thread_id: str, message_id: str) -> List[Dict]:
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
        SELECT file_id, user_id, thread_id, message_id, virtual_path, original_filename,
               type_code, source_id, created_at
        FROM chat_files
        WHERE thread_id = %s AND message_id = %s AND deleted = FALSE
        ORDER BY file_id ASC
        """,
        (thread_id, message_id),
    )

    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    return [dict(r) for r in rows]


def save_message_payload(
    message_id: int | str | None,
    thread_id: str,
    payload: Dict | None,
) -> None:
    """把结构化 payload（如数据集卡片）挂到指定助手消息上。

    payload 为空或消息 id 不可用时直接返回，调用方无需额外判断。
    """
    if not isinstance(payload, dict) or not payload:
        return
    try:
        normalized_message_id = int(message_id)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return

    schema_version = str(payload.get("schema") or "unknown")
    kind = str(payload.get("kind") or "unknown")

    conn = _get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO chat_message_payloads (message_id, thread_id, schema_version, kind, payload)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (message_id) DO UPDATE
        SET thread_id = EXCLUDED.thread_id,
            schema_version = EXCLUDED.schema_version,
            kind = EXCLUDED.kind,
            payload = EXCLUDED.payload
        """,
        (normalized_message_id, thread_id, schema_version, kind, Json(payload)),
    )

    conn.commit()
    cursor.close()
    conn.close()


def get_message_payloads(thread_id: str) -> Dict[int, Dict]:
    """按消息 id 返回该会话的结构化 payload。"""
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
        SELECT message_id, payload
        FROM chat_message_payloads
        WHERE thread_id = %s
        ORDER BY message_id ASC
        """,
        (thread_id,),
    )

    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    payloads: Dict[int, Dict] = {}
    for row in rows:
        payload = row.get("payload")
        if not isinstance(payload, dict) or not payload:
            continue
        try:
            payloads[int(row.get("message_id"))] = payload
        except (TypeError, ValueError):
            continue
    return payloads


def search_threads(user_id: str, limit: int = 5) -> List[str]:
    conn = _get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
    SELECT thread_id
    FROM messages
    WHERE user_id=%s
    GROUP BY thread_id
    ORDER BY MAX(id) DESC
    LIMIT %s
    """,
        (user_id, limit),
    )

    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    return [r[0] for r in rows]


def list_threads(user_id: str, limit: int = 20):
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
    SELECT thread_id, title, created_at, updated_at
    FROM chat_threads
    WHERE user_id = %s
    ORDER BY updated_at DESC
    LIMIT %s
    """,
        (user_id, limit),
    )

    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    return [dict(r) for r in rows]


def update_thread_title(thread_id: str, title: str):
    conn = _get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
    UPDATE chat_threads
    SET title = %s
    WHERE thread_id = %s
    """,
        (title, thread_id),
    )

    conn.commit()
    cursor.close()
    conn.close()


def save_chat_file(
    user_id: str,
    thread_id: str,
    message_id: str,
    virtual_path: str,
    original_filename: str,
    type_code: str = "local",
    source_id: str = "",
):
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
        INSERT INTO chat_files (
            user_id, thread_id, message_id, virtual_path, original_filename, type_code, source_id
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING file_id, user_id, thread_id, message_id, virtual_path, original_filename,
                  type_code, source_id, created_at
        """,
        (user_id, thread_id, message_id, virtual_path, original_filename, type_code, source_id),
    )

    row = cursor.fetchone()
    conn.commit()
    cursor.close()
    conn.close()

    return dict(row) if row else None


def insert_skill(
    name: str,
    description: str,
    icon_path: str = None,
    type: str = None,
    version: str = "1.0.0",
):
    conn = _get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        INSERT INTO skills (name, description, icon_path, type, version)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (name) DO UPDATE SET
            description = EXCLUDED.description,
            icon_path = EXCLUDED.icon_path,
            type = EXCLUDED.type,
            version = EXCLUDED.version,
            update_time = CURRENT_TIMESTAMP,
            deleted = FALSE
        """,
        (name, description, icon_path, type, version),
    )

    conn.commit()
    cursor.close()
    conn.close()


def delete_skill(name: str):
    conn = _get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """
        UPDATE skills
        SET deleted = TRUE, update_time = CURRENT_TIMESTAMP
        WHERE name = %s
        """,
        (name,),
    )

    conn.commit()
    cursor.close()
    conn.close()


def get_skill_by_name(name: str) -> Dict:
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    cursor.execute(
        """
        SELECT id, name, description, icon_path, type, version, update_time
        FROM skills
        WHERE name = %s AND deleted = FALSE
        """,
        (name,),
    )

    row = cursor.fetchone()
    cursor.close()
    conn.close()

    return dict(row) if row else None


def list_skills(
    limit: int = 100, offset: int = 0, keyword: str = "", type: str = ""
) -> Dict:
    conn = _get_connection()
    cursor = conn.cursor(cursor_factory=RealDictCursor)

    conditions = ["deleted = FALSE"]
    params = []

    if keyword:
        conditions.append("(name LIKE %s OR description LIKE %s)")
        keyword_pattern = f"%{keyword}%"
        params.extend([keyword_pattern, keyword_pattern])

    if type:
        conditions.append("type = %s")
        params.append(type)

    where_clause = " AND ".join(conditions)
    params.extend([limit, offset])

    cursor.execute(
        f"""
        SELECT id, name, description, icon_path, type, version, update_time
        FROM skills
        WHERE {where_clause}
        ORDER BY name
        LIMIT %s OFFSET %s
        """,
        params,
    )
    rows = cursor.fetchall()

    count_params = [p for p in params[:-2]]
    cursor.execute(
        f"""
        SELECT COUNT(*) as total
        FROM skills
        WHERE {where_clause}
        """,
        count_params,
    )

    total_row = cursor.fetchone()
    cursor.close()
    conn.close()

    return {
        "data": [dict(r) for r in rows],
        "total": total_row["total"] if total_row else 0,
    }
