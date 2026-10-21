"""PostgreSQL persistence for process-simulation identity and revisions."""
from __future__ import annotations

import uuid
from contextlib import closing
from typing import Any

from psycopg2.extras import Json, RealDictCursor

from database.postgres import get_connection


def initialize_schema() -> None:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS piflow_process_simulation (
                        simulation_id TEXT PRIMARY KEY,
                        owner_user_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        description TEXT NOT NULL DEFAULT '',
                        current_revision INTEGER NOT NULL DEFAULT 1,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                        deleted_at TIMESTAMPTZ
                    )
                    """
                )
                cursor.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_piflow_process_simulation_owner_updated
                    ON piflow_process_simulation(owner_user_id, updated_at DESC)
                    WHERE deleted_at IS NULL
                    """
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS piflow_process_simulation_revision (
                        simulation_id TEXT NOT NULL REFERENCES piflow_process_simulation(simulation_id),
                        revision INTEGER NOT NULL,
                        configuration_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                        created_by_user_id TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                        PRIMARY KEY (simulation_id, revision)
                    )
                    """
                )


def _new_simulation_id() -> str:
    return f"PS-{uuid.uuid4().hex[:16].upper()}"


def create_simulation(*, owner_user_id: str, name: str, description: str,
                      configuration: dict[str, Any]) -> dict[str, Any]:
    simulation_id = _new_simulation_id()
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    INSERT INTO piflow_process_simulation
                        (simulation_id, owner_user_id, name, description, current_revision)
                    VALUES (%s, %s, %s, %s, 1)
                    RETURNING simulation_id, name, description, current_revision,
                              created_at, updated_at
                    """,
                    (simulation_id, owner_user_id, name.strip(), description.strip()),
                )
                row = dict(cursor.fetchone())
                cursor.execute(
                    """
                    INSERT INTO piflow_process_simulation_revision
                        (simulation_id, revision, configuration_json, created_by_user_id)
                    VALUES (%s, 1, %s, %s)
                    """,
                    (simulation_id, Json(configuration), owner_user_id),
                )
    return row


def get_latest_simulation(*, simulation_id: str, owner_user_id: str) -> dict[str, Any] | None:
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT s.simulation_id, s.name, s.description, s.current_revision,
                       s.created_at, s.updated_at, r.configuration_json, r.created_at AS revision_created_at
                FROM piflow_process_simulation s
                JOIN piflow_process_simulation_revision r
                  ON r.simulation_id = s.simulation_id AND r.revision = s.current_revision
                WHERE s.simulation_id = %s AND s.owner_user_id = %s AND s.deleted_at IS NULL
                """,
                (simulation_id, owner_user_id),
            )
            row = cursor.fetchone()
    return dict(row) if row else None


def list_simulations(*, owner_user_id: str, keyword: str | None,
                     page: int, page_size: int) -> dict[str, Any]:
    """Return the owner's drafts, newest first, with optional name/description search."""
    search = keyword.strip() if keyword else ""
    pattern = f"%{search}%"
    offset = (page - 1) * page_size
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT COUNT(*) AS total
                FROM piflow_process_simulation
                WHERE owner_user_id = %s
                  AND deleted_at IS NULL
                  AND (%s = '' OR name ILIKE %s OR description ILIKE %s)
                """,
                (owner_user_id, search, pattern, pattern),
            )
            total = int(cursor.fetchone()["total"])
            cursor.execute(
                """
                SELECT simulation_id, name, description, current_revision,
                       created_at, updated_at
                FROM piflow_process_simulation
                WHERE owner_user_id = %s
                  AND deleted_at IS NULL
                  AND (%s = '' OR name ILIKE %s OR description ILIKE %s)
                ORDER BY updated_at DESC, simulation_id DESC
                LIMIT %s OFFSET %s
                """,
                (owner_user_id, search, pattern, pattern, page_size, offset),
            )
            rows = [dict(row) for row in cursor.fetchall()]
    for row in rows:
        row["run_status"] = "not_run"
        row["last_run_at"] = None
        row["last_run_id"] = None
    return {"items": rows, "page": page, "page_size": page_size, "total": total}


def save_simulation(*, simulation_id: str, owner_user_id: str, base_revision: int,
                    name: str, description: str, configuration: dict[str, Any]) -> dict[str, Any] | None:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    UPDATE piflow_process_simulation
                    SET current_revision = current_revision + 1,
                        name = %s,
                        description = %s,
                        updated_at = now()
                    WHERE simulation_id = %s
                      AND owner_user_id = %s
                      AND current_revision = %s
                      AND deleted_at IS NULL
                    RETURNING simulation_id, name, description, current_revision,
                              created_at, updated_at
                    """,
                    (name.strip(), description.strip(), simulation_id, owner_user_id, base_revision),
                )
                row = cursor.fetchone()
                if row is None:
                    return None
                row = dict(row)
                cursor.execute(
                    """
                    INSERT INTO piflow_process_simulation_revision
                        (simulation_id, revision, configuration_json, created_by_user_id)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (simulation_id, row["current_revision"], Json(configuration), owner_user_id),
                )
    return row


__all__ = [
    "create_simulation",
    "get_latest_simulation",
    "initialize_schema",
    "list_simulations",
    "save_simulation",
]
