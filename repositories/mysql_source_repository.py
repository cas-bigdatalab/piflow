from __future__ import annotations

import uuid
from contextlib import closing
from typing import Any

from psycopg2.extras import RealDictCursor

from database.postgres import get_connection
from repositories.data_source_master_repository import insert_data_source_master


def initialize_mysql_source_schema() -> None:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS piflow_mysql_source (
                        id BIGSERIAL PRIMARY KEY,
                        source_id TEXT NOT NULL UNIQUE,
                        name TEXT NOT NULL DEFAULT '',
                        host TEXT NOT NULL,
                        port INTEGER NOT NULL DEFAULT 3306,
                        username TEXT NOT NULL,
                        password TEXT NOT NULL,
                        database_name TEXT NOT NULL,
                        address TEXT NOT NULL DEFAULT '',
                        charset TEXT NOT NULL DEFAULT 'utf8mb4',
                        ssl_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                        logo TEXT NOT NULL DEFAULT '',
                        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                    """
                )
                cursor.execute(
                    """
                    ALTER TABLE piflow_mysql_source
                    ADD COLUMN IF NOT EXISTS address TEXT NOT NULL DEFAULT ''
                    """
                )
                cursor.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_piflow_mysql_source_database_name
                    ON piflow_mysql_source(database_name)
                    """
                )


def insert_mysql_source(
    *,
    name: str,
    host: str,
    port: int,
    username: str,
    password: str,
    database_name: str,
    address: str,
    charset: str,
    ssl_enabled: bool,
    logo: str,
) -> dict[str, Any]:
    initialize_mysql_source_schema()
    source_id = uuid.uuid4().hex
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                insert_data_source_master(
                    cursor,
                    source_id=source_id,
                    name=name,
                    type_code="mysql",
                )
                cursor.execute(
                    """
                    INSERT INTO piflow_mysql_source (
                        source_id, name, host, port, username, password,
                        database_name, address, charset, ssl_enabled, logo
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING source_id, name, host, port, username, password,
                              database_name, address, charset, ssl_enabled, logo,
                              created_at, updated_at
                    """,
                    (
                        source_id,
                        name,
                        host,
                        port,
                        username,
                        password,
                        database_name,
                        address,
                        charset,
                        ssl_enabled,
                        logo,
                    ),
                )
                return dict(cursor.fetchone())


def get_mysql_source_by_id(source_id: str) -> dict[str, Any] | None:
    initialize_mysql_source_schema()
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT source_id, name, host, port, username, password,
                       database_name, address, charset, ssl_enabled, logo,
                       created_at, updated_at
                FROM piflow_mysql_source
                WHERE source_id = %s
                """,
                (source_id,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None


def update_mysql_source(
    *,
    source_id: str,
    name: str,
    host: str,
    port: int,
    username: str,
    password: str,
    database_name: str,
    address: str,
    charset: str,
    ssl_enabled: bool,
    logo: str,
) -> dict[str, Any] | None:
    initialize_mysql_source_schema()
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    UPDATE piflow_mysql_source
                    SET name = %s, host = %s, port = %s, username = %s,
                        password = %s, database_name = %s, charset = %s,
                        address = %s, ssl_enabled = %s, logo = %s, updated_at = now()
                    WHERE source_id = %s
                    RETURNING source_id, name, host, port, username, password,
                              database_name, address, charset, ssl_enabled, logo,
                              created_at, updated_at
                    """,
                    (
                        name,
                        host,
                        port,
                        username,
                        password,
                        database_name,
                        charset,
                        address,
                        ssl_enabled,
                        logo,
                        source_id,
                    ),
                )
                row = cursor.fetchone()
                return dict(row) if row else None


def delete_mysql_source(source_id: str) -> bool:
    initialize_mysql_source_schema()
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM piflow_mysql_source WHERE source_id = %s",
                    (source_id,),
                )
                return cursor.rowcount > 0


def list_mysql_sources() -> list[dict[str, Any]]:
    initialize_mysql_source_schema()
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT source_id, name, host, port, username, password,
                       database_name, address, charset, ssl_enabled, logo,
                       created_at, updated_at
                FROM piflow_mysql_source
                ORDER BY created_at DESC
                """
            )
            return [dict(row) for row in cursor.fetchall()]
