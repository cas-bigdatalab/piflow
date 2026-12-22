import uuid

from contextlib import closing
from datetime import datetime
from email.utils import parseaddr

from psycopg2.extras import RealDictCursor

from database.postgres import get_connection

_USER_COLUMNS = """
    id,
    user_id,
    username,
    password_hash,
    nickname,
    is_admin,
    email,
    unit,
    is_enabled,
    closed_at,
    password_changed_at,
    token_version,
    agreement_version,
    agreed_at,
    remark,
    is_deleted,
    create_time,
    update_time
"""


def get_user_by_username(username: str):
    with closing(get_connection()) as conn:
        with conn.cursor(
            cursor_factory=RealDictCursor
        ) as cursor:

            cursor.execute(
                f"""
                SELECT {_USER_COLUMNS}
                FROM sys_user
                WHERE username = %s
                  AND is_deleted = 0
                """,
                (username,),
            )

            return cursor.fetchone()


def get_user_by_user_id(user_id: str):
    with closing(get_connection()) as conn:
        with conn.cursor(
            cursor_factory=RealDictCursor
        ) as cursor:

            cursor.execute(
                f"""
                SELECT {_USER_COLUMNS}
                FROM sys_user
                WHERE user_id = %s
                  AND is_deleted = 0
                """,
                (user_id,),
            )

            return cursor.fetchone()


def get_user_by_identifier(identifier: str):
    """用户名或邮箱登录：用户名优先，忽略大小写。"""
    with closing(get_connection()) as conn:
        with conn.cursor(
            cursor_factory=RealDictCursor
        ) as cursor:

            cursor.execute(
                f"""
                SELECT {_USER_COLUMNS}
                FROM sys_user
                WHERE is_deleted = 0
                  AND (
                        lower(username) = lower(%s)
                        OR (email IS NOT NULL AND lower(email) = lower(%s))
                  )
                ORDER BY (lower(username) = lower(%s)) DESC
                LIMIT 1
                """,
                (identifier, identifier, identifier),
            )

            return cursor.fetchone()


def username_exists(username: str) -> bool:
    """用户名忽略大小写判重，避免 abc / ABC 共存导致登录歧义。"""
    with closing(get_connection()) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT 1
                FROM sys_user
                WHERE lower(username) = lower(%s)
                  AND is_deleted = 0
                LIMIT 1
                """,
                (username,),
            )
            return cursor.fetchone() is not None


def get_user_by_email(email: str):
    with closing(get_connection()) as conn:
        with conn.cursor(
            cursor_factory=RealDictCursor
        ) as cursor:

            cursor.execute(
                f"""
                SELECT {_USER_COLUMNS}
                FROM sys_user
                WHERE email IS NOT NULL
                  AND lower(email) = lower(%s)
                  AND is_deleted = 0
                LIMIT 1
                """,
                (email,),
            )

            return cursor.fetchone()


def insert_user(
    username: str,
    password_hash: str,
    nickname: str | None = None,
    *,
    email: str | None = None,
    unit: str | None = None,
    is_admin: int = 0,
    agreement_version: str | None = None,
):
    user_id = uuid.uuid4().hex
    agreed_at = datetime.now() if agreement_version else None

    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(
                cursor_factory=RealDictCursor
            ) as cursor:

                cursor.execute(
                    """
                    INSERT INTO sys_user (
                        user_id,
                        username,
                        password_hash,
                        nickname,
                        email,
                        unit,
                        is_admin,
                        agreement_version,
                        agreed_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id, user_id
                    """,
                    (
                        user_id,
                        username,
                        password_hash,
                        nickname,
                        email,
                        unit,
                        is_admin,
                        agreement_version,
                        agreed_at,
                    ),
                )

                return cursor.fetchone()


def update_user_profile(
    user_id: str,
    *,
    nickname: str | None = None,
    unit: str | None = None,
    email: str | None = None,
    remark: str | None = None,
):
    fields = []
    params: list = []

    for column, value in (
        ("nickname", nickname),
        ("unit", unit),
        ("email", email),
        ("remark", remark),
    ):
        if value is not None:
            fields.append(f"{column} = %s")
            params.append(value)

    if not fields:
        return

    params.append(user_id)

    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    f"""
                    UPDATE sys_user
                    SET {', '.join(fields)}
                    WHERE user_id = %s
                      AND is_deleted = 0
                    """,
                    params,
                )


def update_user_password(user_id: str, password_hash: str):
    """改密/重置：提升 token_version，使旧 token 在新接口上失效。"""
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    UPDATE sys_user
                    SET password_hash = %s,
                        password_changed_at = CURRENT_TIMESTAMP,
                        token_version = token_version + 1
                    WHERE user_id = %s
                      AND is_deleted = 0
                    RETURNING token_version
                    """,
                    (password_hash, user_id),
                )
                row = cursor.fetchone()
                return row["token_version"] if row else None


def set_user_enabled(user_id: str, enabled: bool):
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sys_user
                    SET is_enabled = %s
                    WHERE user_id = %s
                      AND is_deleted = 0
                    """,
                    (1 if enabled else 0, user_id),
                )


def close_user(user_id: str):
    """注销账号：标记关闭时间、停用并提升 token_version。"""
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sys_user
                    SET closed_at = CURRENT_TIMESTAMP,
                        is_enabled = 0,
                        token_version = token_version + 1
                    WHERE user_id = %s
                      AND is_deleted = 0
                    """,
                    (user_id,),
                )


def list_users(
    *,
    keyword: str | None = None,
    status: str | None = None,
    role_id: str | None = None,
    page: int = 1,
    page_size: int = 20,
):
    conditions = ["u.is_deleted = 0"]
    params: list = []

    if keyword:
        like_value = f"%{keyword.strip()}%"
        conditions.append(
            "(u.username ILIKE %s OR u.nickname ILIKE %s OR u.email ILIKE %s)"
        )
        params.extend([like_value, like_value, like_value])

    if status == "active":
        conditions.append("u.closed_at IS NULL AND u.is_enabled = 1")
    elif status == "disabled":
        conditions.append("u.closed_at IS NULL AND u.is_enabled = 0")
    elif status == "closed":
        conditions.append("u.closed_at IS NOT NULL")

    if role_id:
        conditions.append(
            "EXISTS (SELECT 1 FROM sys_user_role ur WHERE ur.user_id = u.user_id AND ur.role_id = %s)"
        )
        params.append(role_id)

    where_clause = " AND ".join(conditions)
    offset = (page - 1) * page_size

    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                f"""
                SELECT COUNT(*) AS total
                FROM sys_user u
                WHERE {where_clause}
                """,
                params,
            )
            total = cursor.fetchone()["total"]

            cursor.execute(
                f"""
                SELECT {_USER_COLUMNS}
                FROM sys_user u
                WHERE {where_clause}
                ORDER BY u.id DESC
                LIMIT %s OFFSET %s
                """,
                [*params, page_size, offset],
            )
            items = cursor.fetchall()

            return {"total": total, "items": items}


def count_active_admins_excluding(user_id: str) -> int:
    """统计除指定用户外仍然可用的管理员数量（含超级管理员角色）。"""
    with closing(get_connection()) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT COUNT(DISTINCT u.user_id)
                FROM sys_user u
                WHERE u.is_deleted = 0
                  AND u.closed_at IS NULL
                  AND u.is_enabled = 1
                  AND u.user_id <> %s
                  AND (
                        u.is_admin = 1
                        OR EXISTS (
                            SELECT 1
                            FROM sys_user_role ur
                            JOIN sys_role r ON r.role_id = ur.role_id
                            WHERE ur.user_id = u.user_id
                              AND r.role_code = 'super_admin'
                              AND r.is_enabled = 1
                              AND r.is_deleted = 0
                        )
                  )
                """,
                (user_id,),
            )
            return cursor.fetchone()[0]


def count_running_flow_runs(user_id: str) -> int:
    """统计该用户下未结束（运行中/排队）的 DAG 运行记录。"""
    with closing(get_connection()) as conn:
        with conn.cursor() as cursor:
            try:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM piflow_flow_run fr
                    JOIN dag_task dt
                      ON dt.dag_task_id = fr.flow_uuid
                     AND dt.create_user_id = %s
                     AND dt.is_deleted = 0
                    WHERE fr.finished_at IS NULL
                    """,
                    (user_id,),
                )
                return cursor.fetchone()[0]
            except Exception:
                conn.rollback()
                return 0


def count_started_schedule_jobs(user_id: str) -> int:
    """统计该用户处于启用状态的定时任务。"""
    with closing(get_connection()) as conn:
        with conn.cursor() as cursor:
            try:
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM schedule_job
                    WHERE owner_id = %s
                      AND status = 'STARTED'
                    """,
                    (user_id,),
                )
                return cursor.fetchone()[0]
            except Exception:
                conn.rollback()
                return 0


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def is_valid_email(email: str) -> bool:
    if not email or len(email) > 254 or any(ch.isspace() for ch in email):
        return False
    address = parseaddr(email)[1]
    return address == email and "@" in email and "." in email.split("@")[-1]
