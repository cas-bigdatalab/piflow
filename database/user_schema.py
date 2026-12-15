"""用户账号与角色权限相关的增量建表/迁移。

sys_user 基础表在 runtime/dag_manager.py 中创建，这里只做增量列与
新增表（sys_role / sys_user_role / sys_role_permission），可重复执行。
"""

import logging
import uuid
from contextlib import closing

from psycopg2.extras import RealDictCursor

from database.postgres import get_connection
from infra.config_loader import get_settings
from security.permissions import (
    BUILTIN_ROLES,
    MEMBER_ROLE_CODE,
    SUPER_ADMIN_ROLE_CODE,
)

log = logging.getLogger("flow.user_schema")

USER_DDL_STATEMENTS = [
    # sys_user 增量列（存量库）
    "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS email VARCHAR(254)",
    "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS unit VARCHAR(120)",
    "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS is_enabled SMALLINT NOT NULL DEFAULT 1",
    "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS closed_at TIMESTAMP",
    "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMP",
    "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS agreement_version VARCHAR(32)",
    "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS agreed_at TIMESTAMP",
    "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS remark VARCHAR(500)",
    "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS update_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP",
    # 邮箱唯一：存量用户邮箱可为空，仅对非空且未删除的记录生效
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_sys_user_email_lower
    ON sys_user (lower(email))
    WHERE email IS NOT NULL AND is_deleted = 0
    """,
    # 角色
    """
    CREATE TABLE IF NOT EXISTS sys_role (
        id BIGSERIAL PRIMARY KEY,
        role_id VARCHAR(64) NOT NULL,
        role_code VARCHAR(64) NOT NULL,
        role_name VARCHAR(128) NOT NULL,
        description VARCHAR(500),
        is_builtin SMALLINT NOT NULL DEFAULT 0,
        is_enabled SMALLINT NOT NULL DEFAULT 1,
        is_deleted SMALLINT NOT NULL DEFAULT 0,
        create_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        update_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT uk_sys_role_id UNIQUE (role_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sys_role_enabled ON sys_role(is_deleted, is_enabled)",
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_sys_role_code
    ON sys_role (role_code)
    WHERE is_deleted = 0
    """,
    # 用户-角色
    """
    CREATE TABLE IF NOT EXISTS sys_user_role (
        id BIGSERIAL PRIMARY KEY,
        user_id VARCHAR(64) NOT NULL,
        role_id VARCHAR(64) NOT NULL,
        create_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT uk_sys_user_role UNIQUE (user_id, role_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sys_user_role_user ON sys_user_role(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_sys_user_role_role ON sys_user_role(role_id)",
    # 角色-权限
    """
    CREATE TABLE IF NOT EXISTS sys_role_permission (
        id BIGSERIAL PRIMARY KEY,
        role_id VARCHAR(64) NOT NULL,
        permission_code VARCHAR(128) NOT NULL,
        create_time TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT uk_sys_role_permission UNIQUE (role_id, permission_code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sys_role_permission_role ON sys_role_permission(role_id)",
]


def init_auth_db():
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                for ddl in USER_DDL_STATEMENTS:
                    cursor.execute(ddl)


def seed_auth_roles():
    """创建内置角色、补齐默认管理员标记、给无角色的存量用户绑定默认角色。"""
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                role_ids: dict[str, str] = {}

                for spec in BUILTIN_ROLES:
                    cursor.execute(
                        """
                        SELECT role_id
                        FROM sys_role
                        WHERE role_code = %s
                          AND is_deleted = 0
                        """,
                        (spec["role_code"],),
                    )
                    row = cursor.fetchone()

                    if row:
                        role_ids[spec["role_code"]] = row["role_id"]
                        continue

                    role_id = uuid.uuid4().hex
                    cursor.execute(
                        """
                        INSERT INTO sys_role (
                            role_id, role_code, role_name, description, is_builtin
                        )
                        VALUES (%s, %s, %s, %s, 1)
                        """,
                        (
                            role_id,
                            spec["role_code"],
                            spec["role_name"],
                            spec["description"],
                        ),
                    )
                    for code in spec["permissions"]:
                        cursor.execute(
                            """
                            INSERT INTO sys_role_permission (role_id, permission_code)
                            VALUES (%s, %s)
                            ON CONFLICT (role_id, permission_code) DO NOTHING
                            """,
                            (role_id, code),
                        )

                    role_ids[spec["role_code"]] = role_id

                # 默认账号作为超级管理员，保证兼容期内其权限不被收回
                default_name = get_settings().default_user.name
                cursor.execute(
                    """
                    UPDATE sys_user
                    SET is_admin = 1
                    WHERE username = %s
                      AND is_admin = 0
                      AND is_deleted = 0
                    """,
                    (default_name,),
                )

                super_admin_role_id = role_ids.get(SUPER_ADMIN_ROLE_CODE)
                member_role_id = role_ids.get(MEMBER_ROLE_CODE)

                if super_admin_role_id:
                    cursor.execute(
                        """
                        INSERT INTO sys_user_role (user_id, role_id)
                        SELECT u.user_id, %s
                        FROM sys_user u
                        WHERE u.is_deleted = 0
                          AND u.is_admin = 1
                          AND NOT EXISTS (
                              SELECT 1 FROM sys_user_role ur WHERE ur.user_id = u.user_id
                          )
                        ON CONFLICT (user_id, role_id) DO NOTHING
                        """,
                        (super_admin_role_id,),
                    )

                if member_role_id:
                    cursor.execute(
                        """
                        INSERT INTO sys_user_role (user_id, role_id)
                        SELECT u.user_id, %s
                        FROM sys_user u
                        WHERE u.is_deleted = 0
                          AND u.is_admin = 0
                          AND NOT EXISTS (
                              SELECT 1 FROM sys_user_role ur WHERE ur.user_id = u.user_id
                          )
                        ON CONFLICT (user_id, role_id) DO NOTHING
                        """,
                        (member_role_id,),
                    )

                # 默认账号必须始终持有超级管理员角色（即使已绑定过其他角色）
                if super_admin_role_id:
                    cursor.execute(
                        """
                        INSERT INTO sys_user_role (user_id, role_id)
                        SELECT user_id, %s
                        FROM sys_user
                        WHERE username = %s
                          AND is_deleted = 0
                        ON CONFLICT (user_id, role_id) DO NOTHING
                        """,
                        (super_admin_role_id, default_name),
                    )

    log.info("auth tables initialized and builtin roles seeded")
