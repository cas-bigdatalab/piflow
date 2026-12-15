import uuid
from contextlib import closing

from psycopg2.extras import RealDictCursor

from database.postgres import get_connection


def new_role_id() -> str:
    return uuid.uuid4().hex


def list_roles(*, include_disabled: bool = True):
    conditions = ["r.is_deleted = 0"]
    if not include_disabled:
        conditions.append("r.is_enabled = 1")

    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                f"""
                SELECT
                    r.role_id,
                    r.role_code,
                    r.role_name,
                    r.description,
                    r.is_builtin,
                    r.is_enabled,
                    r.create_time,
                    r.update_time,
                    (
                        SELECT COUNT(*) FROM sys_user_role ur WHERE ur.role_id = r.role_id
                    ) AS user_count
                FROM sys_role r
                WHERE {' AND '.join(conditions)}
                ORDER BY r.is_builtin DESC, r.id ASC
                """
            )
            return cursor.fetchall()


def get_role_by_id(role_id: str):
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT
                    role_id, role_code, role_name, description,
                    is_builtin, is_enabled, create_time, update_time
                FROM sys_role
                WHERE role_id = %s
                  AND is_deleted = 0
                """,
                (role_id,),
            )
            return cursor.fetchone()


def get_role_by_code(role_code: str):
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT
                    role_id, role_code, role_name, description,
                    is_builtin, is_enabled
                FROM sys_role
                WHERE role_code = %s
                  AND is_deleted = 0
                """,
                (role_code,),
            )
            return cursor.fetchone()


def get_role_permission_codes(role_id: str) -> list[str]:
    with closing(get_connection()) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT permission_code
                FROM sys_role_permission
                WHERE role_id = %s
                ORDER BY id ASC
                """,
                (role_id,),
            )
            return [row[0] for row in cursor.fetchall()]


def create_role(
    *,
    role_id: str,
    role_code: str,
    role_name: str,
    description: str | None,
    permission_codes: list[str],
):
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sys_role (role_id, role_code, role_name, description)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (role_id, role_code, role_name, description),
                )
                _insert_permissions(cursor, role_id, permission_codes)


def update_role(
    role_id: str,
    *,
    role_name: str | None = None,
    description: str | None = None,
    permission_codes: list[str] | None = None,
):
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                fields = []
                params: list = []
                if role_name is not None:
                    fields.append("role_name = %s")
                    params.append(role_name)
                if description is not None:
                    fields.append("description = %s")
                    params.append(description)

                if fields:
                    params.append(role_id)
                    cursor.execute(
                        f"""
                        UPDATE sys_role
                        SET {', '.join(fields)}, update_time = CURRENT_TIMESTAMP
                        WHERE role_id = %s
                          AND is_deleted = 0
                        """,
                        params,
                    )

                if permission_codes is not None:
                    cursor.execute(
                        "DELETE FROM sys_role_permission WHERE role_id = %s",
                        (role_id,),
                    )
                    _insert_permissions(cursor, role_id, permission_codes)


def _insert_permissions(cursor, role_id: str, permission_codes: list[str]) -> None:
    for code in permission_codes:
        cursor.execute(
            """
            INSERT INTO sys_role_permission (role_id, permission_code)
            VALUES (%s, %s)
            ON CONFLICT (role_id, permission_code) DO NOTHING
            """,
            (role_id, code),
        )


def set_role_enabled(role_id: str, enabled: bool) -> None:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sys_role
                    SET is_enabled = %s, update_time = CURRENT_TIMESTAMP
                    WHERE role_id = %s
                      AND is_deleted = 0
                    """,
                    (1 if enabled else 0, role_id),
                )


def soft_delete_role(role_id: str) -> None:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sys_role
                    SET is_deleted = 1, update_time = CURRENT_TIMESTAMP
                    WHERE role_id = %s
                      AND is_builtin = 0
                    """,
                    (role_id,),
                )


def count_users_by_role(role_id: str) -> int:
    with closing(get_connection()) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT COUNT(*) FROM sys_user_role WHERE role_id = %s",
                (role_id,),
            )
            return cursor.fetchone()[0]


def get_user_roles(user_id: str):
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT r.role_id, r.role_code, r.role_name
                FROM sys_user_role ur
                JOIN sys_role r ON r.role_id = ur.role_id
                WHERE ur.user_id = %s
                  AND r.is_deleted = 0
                ORDER BY r.id ASC
                """,
                (user_id,),
            )
            return cursor.fetchall()


def get_roles_for_users(user_ids: list[str]) -> dict[str, list[dict]]:
    if not user_ids:
        return {}

    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT ur.user_id, r.role_id, r.role_code, r.role_name
                FROM sys_user_role ur
                JOIN sys_role r ON r.role_id = ur.role_id
                WHERE ur.user_id = ANY(%s)
                  AND r.is_deleted = 0
                ORDER BY r.id ASC
                """,
                (list(user_ids),),
            )
            result: dict[str, list[dict]] = {}
            for row in cursor.fetchall():
                result.setdefault(row["user_id"], []).append(
                    {
                        "role_id": row["role_id"],
                        "role_code": row["role_code"],
                        "role_name": row["role_name"],
                    }
                )
            return result


def get_user_permission_codes(user_id: str) -> list[str]:
    """仅统计启用中角色授予的权限码。"""
    with closing(get_connection()) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT DISTINCT rp.permission_code
                FROM sys_user_role ur
                JOIN sys_role r
                  ON r.role_id = ur.role_id
                 AND r.is_deleted = 0
                 AND r.is_enabled = 1
                JOIN sys_role_permission rp ON rp.role_id = ur.role_id
                WHERE ur.user_id = %s
                ORDER BY rp.permission_code ASC
                """,
                (user_id,),
            )
            return [row[0] for row in cursor.fetchall()]


def replace_user_roles(user_id: str, role_ids: list[str]) -> None:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM sys_user_role WHERE user_id = %s",
                    (user_id,),
                )
                for role_id in role_ids:
                    cursor.execute(
                        """
                        INSERT INTO sys_user_role (user_id, role_id)
                        VALUES (%s, %s)
                        ON CONFLICT (user_id, role_id) DO NOTHING
                        """,
                        (user_id, role_id),
                    )


def bind_default_role(user_id: str, role_code: str) -> None:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO sys_user_role (user_id, role_id)
                    SELECT %s, role_id
                    FROM sys_role
                    WHERE role_code = %s
                      AND is_deleted = 0
                    ON CONFLICT (user_id, role_id) DO NOTHING
                    """,
                    (user_id, role_code),
                )
