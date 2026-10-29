"""PostgreSQL persistence for process-simulation identity and revisions."""
from __future__ import annotations

import uuid
from contextlib import closing
from datetime import date
from math import isfinite
from typing import Any

from psycopg2.extras import Json, RealDictCursor

from database.postgres import get_connection


def _json_safe(value: Any) -> Any:
    """Convert Python values to strict JSON-compatible values for JSONB."""
    if isinstance(value, float) and not isfinite(value):
        return None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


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
                        name TEXT NOT NULL DEFAULT '',
                        description TEXT NOT NULL DEFAULT '',
                        editor_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                        property_config_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                        executable_json JSONB,
                        conversion_status TEXT NOT NULL DEFAULT 'pending',
                        conversion_error JSONB,
                        converter_version TEXT,
                        configuration_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                        created_by_user_id TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                        PRIMARY KEY (simulation_id, revision)
                    )
                    """
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS piflow_process_simulation_run (
                        run_id TEXT PRIMARY KEY,
                        simulation_id TEXT NOT NULL,
                        revision INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                        started_at TIMESTAMPTZ,
                        finished_at TIMESTAMPTZ,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                        result_json JSONB,
                        error_message TEXT,
                        solver_diagnostics_json JSONB,
                        CONSTRAINT fk_process_simulation_run_revision
                            FOREIGN KEY (simulation_id, revision)
                            REFERENCES piflow_process_simulation_revision(simulation_id, revision),
                        CONSTRAINT ck_process_simulation_run_status
                            CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled'))
                    )
                    """
                )
                cursor.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_process_simulation_run_lookup
                    ON piflow_process_simulation_run(simulation_id, revision, submitted_at DESC)
                    """
                )
                cursor.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_process_simulation_run_status
                    ON piflow_process_simulation_run(status, updated_at)
                    """
                )
                cursor.execute(
                    """
                    ALTER TABLE piflow_process_simulation_revision
                        ADD COLUMN IF NOT EXISTS name TEXT NOT NULL DEFAULT '',
                        ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '',
                        ADD COLUMN IF NOT EXISTS editor_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                        ADD COLUMN IF NOT EXISTS property_config_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                        ADD COLUMN IF NOT EXISTS executable_json JSONB,
                        ADD COLUMN IF NOT EXISTS conversion_status TEXT NOT NULL DEFAULT 'pending',
                        ADD COLUMN IF NOT EXISTS conversion_error JSONB,
                        ADD COLUMN IF NOT EXISTS converter_version TEXT
                    """
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS piflow_process_simulation_schema_migration (
                        version INTEGER PRIMARY KEY,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                    """
                )
                cursor.execute(
                    "INSERT INTO piflow_process_simulation_schema_migration (version) VALUES (1) "
                    "ON CONFLICT (version) DO NOTHING RETURNING version"
                )
                if cursor.fetchone() is not None:
                    cursor.execute(
                        """
                    UPDATE piflow_process_simulation_revision AS r
                    SET name = COALESCE(NULLIF(r.name, ''), s.name),
                        description = CASE WHEN r.description = '' THEN s.description ELSE r.description END,
                        editor_json = CASE
                            WHEN r.editor_json = '{}'::jsonb
                                 AND r.configuration_json->>'editor_schema' = 'process-simulation-v1'
                            THEN jsonb_build_object(
                                'editor_schema', 'piflow-process-editor-v3',
                                'canvas', jsonb_build_object(
                                    'nodes', COALESCE(r.configuration_json->'flow'->'nodes', '[]'::jsonb),
                                    'edges', COALESCE(r.configuration_json->'flow'->'edges', '[]'::jsonb),
                                    'edgeSeq', COALESCE(
                                        r.configuration_json->'flow'->'edgeSeq',
                                        to_jsonb(CASE
                                            WHEN jsonb_typeof(r.configuration_json->'flow'->'edges') = 'array'
                                            THEN jsonb_array_length(r.configuration_json->'flow'->'edges')
                                            ELSE 0
                                        END)
                                    )
                                ),
                                'view', jsonb_build_object(
                                    'zoom', 1, 'scroll_left', 0, 'scroll_top', 0,
                                    'selected_id', NULL, 'show_terminal_streams', true
                                )
                            )
                            ELSE r.editor_json
                        END,
                        property_config_json = CASE
                            WHEN r.property_config_json = '{}'::jsonb
                                 AND r.configuration_json->>'editor_schema' = 'process-simulation-v1'
                            THEN jsonb_build_object(
                                'components', COALESCE(r.configuration_json->'flow'->'components', '[]'::jsonb),
                                'method', COALESCE(r.configuration_json->'flow'->'method', '""'::jsonb),
                                'database', COALESCE(r.configuration_json->'flow'->'property_configuration'->'database', '{}'::jsonb),
                                'overrides', COALESCE(r.configuration_json->'flow'->'property_configuration'->'overrides', '{}'::jsonb),
                                'schema_version', COALESCE(r.configuration_json->'flow'->'property_configuration'->'schema_version', '2'::jsonb),
                                'simulation', jsonb_build_object(
                                    'units', COALESCE(r.configuration_json->'flow'->'units', '"SI"'::jsonb),
                                    'solver', COALESCE(r.configuration_json->'flow'->'solver', '"默认求解设置"'::jsonb),
                                    'tol', COALESCE(r.configuration_json->'flow'->'tol', '1e-6'::jsonb),
                                    'maxIter', COALESCE(r.configuration_json->'flow'->'maxIter', '300'::jsonb)
                                )
                            )
                            ELSE r.property_config_json
                        END,
                        executable_json = CASE
                            WHEN r.executable_json IS NULL
                                 AND r.configuration_json->>'schema_version' = '5'
                                 AND r.configuration_json->>'kind' = 'flowsheet_definition'
                            THEN r.configuration_json
                            ELSE r.executable_json
                        END,
                        conversion_status = CASE
                            WHEN r.conversion_status = 'pending'
                                 AND r.configuration_json->>'schema_version' = '5'
                                 AND r.configuration_json->>'kind' = 'flowsheet_definition'
                            THEN 'converted'
                            WHEN r.conversion_status = 'pending'
                            THEN 'failed'
                            ELSE r.conversion_status
                        END,
                        conversion_error = CASE
                            WHEN r.conversion_status = 'pending'
                                 AND r.configuration_json->>'schema_version' = '5'
                                 AND r.configuration_json->>'kind' = 'flowsheet_definition'
                            THEN NULL
                            WHEN r.conversion_status = 'pending'
                            THEN jsonb_build_object(
                                'code', 'legacy_revision_requires_resave',
                                'message', '该历史版本尚无可执行快照，请重新保存画板以完成转换',
                                'path', 'editor_json'
                            )
                            ELSE r.conversion_error
                        END,
                        converter_version = CASE
                            WHEN r.converter_version IS NOT NULL THEN r.converter_version
                            WHEN r.configuration_json->>'schema_version' = '5'
                                 AND r.configuration_json->>'kind' = 'flowsheet_definition'
                            THEN 'legacy-v5'
                            ELSE 'migration'
                        END
                    FROM piflow_process_simulation AS s
                    WHERE r.simulation_id = s.simulation_id
                      AND (
                          r.name = '' OR r.description = ''
                          OR (r.editor_json = '{}'::jsonb
                              AND r.configuration_json->>'editor_schema' = 'process-simulation-v1')
                          OR (r.property_config_json = '{}'::jsonb
                              AND r.configuration_json->>'editor_schema' = 'process-simulation-v1')
                          OR (r.executable_json IS NULL
                              AND r.configuration_json->>'schema_version' = '5'
                              AND r.configuration_json->>'kind' = 'flowsheet_definition')
                          OR r.conversion_status = 'pending'
                          OR r.converter_version IS NULL
                      )
                    """
                    )


def _new_simulation_id() -> str:
    return f"PS-{uuid.uuid4().hex[:16].upper()}"


def create_simulation(*, owner_user_id: str, name: str, description: str,
                      editor_json: dict[str, Any], property_config_json: dict[str, Any],
                      executable_json: dict[str, Any] | None,
                      conversion_status: str, conversion_error: dict[str, Any] | None,
                      converter_version: str,
                      legacy_configuration: dict[str, Any] | None = None) -> dict[str, Any]:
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
                        (simulation_id, revision, name, description, editor_json,
                         property_config_json, executable_json, conversion_status,
                         conversion_error, converter_version, configuration_json, created_by_user_id)
                    VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (simulation_id, name.strip(), description.strip(), Json(editor_json),
                     Json(property_config_json), Json(executable_json) if executable_json is not None else None,
                     conversion_status, Json(conversion_error) if conversion_error is not None else None,
                     converter_version, Json(legacy_configuration or {}), owner_user_id),
                )
    return row


def get_latest_simulation(*, simulation_id: str, owner_user_id: str) -> dict[str, Any] | None:
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT s.simulation_id, s.name, s.description, s.current_revision,
                       s.created_at, s.updated_at, r.name AS revision_name,
                       r.description AS revision_description, r.editor_json, r.property_config_json,
                       r.executable_json, r.conversion_status, r.conversion_error,
                       r.converter_version, r.configuration_json, r.created_at AS revision_created_at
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
                SELECT s.simulation_id, s.name, s.description, s.current_revision,
                       s.created_at, s.updated_at, r.conversion_status,
                       r.editor_json, r.property_config_json,
                       COALESCE(latest_run.status, 'not_run') AS run_status,
                       latest_run.run_id AS last_run_id,
                       latest_run.submitted_at AS last_run_at
                FROM piflow_process_simulation s
                LEFT JOIN piflow_process_simulation_revision r
                  ON r.simulation_id = s.simulation_id AND r.revision = s.current_revision
                LEFT JOIN LATERAL (
                    SELECT run_id, status, submitted_at
                    FROM piflow_process_simulation_run
                    WHERE simulation_id = s.simulation_id
                      AND revision = s.current_revision
                    ORDER BY submitted_at DESC, run_id DESC
                    LIMIT 1
                ) latest_run ON TRUE
                WHERE s.owner_user_id = %s
                  AND s.deleted_at IS NULL
                  AND (%s = '' OR s.name ILIKE %s OR s.description ILIKE %s)
                ORDER BY s.updated_at DESC, s.simulation_id DESC
                LIMIT %s OFFSET %s
                """,
                (owner_user_id, search, pattern, pattern, page_size, offset),
            )
            rows = [dict(row) for row in cursor.fetchall()]
    return {"items": rows, "page": page, "page_size": page_size, "total": total}


def save_simulation(*, simulation_id: str, owner_user_id: str, base_revision: int,
                    name: str, description: str, editor_json: dict[str, Any],
                    property_config_json: dict[str, Any], executable_json: dict[str, Any] | None,
                    conversion_status: str, conversion_error: dict[str, Any] | None,
                    converter_version: str,
                    legacy_configuration: dict[str, Any] | None = None) -> dict[str, Any] | None:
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
                        (simulation_id, revision, name, description, editor_json,
                         property_config_json, executable_json, conversion_status,
                         conversion_error, converter_version, configuration_json, created_by_user_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (simulation_id, row["current_revision"], name.strip(), description.strip(),
                     Json(editor_json), Json(property_config_json),
                     Json(executable_json) if executable_json is not None else None,
                     conversion_status, Json(conversion_error) if conversion_error is not None else None,
                     converter_version, Json(legacy_configuration or {}), owner_user_id),
                )
                row.update({
                    "name": name.strip(),
                    "description": description.strip(),
                    "editor_json": editor_json,
                    "property_config_json": property_config_json,
                    "executable_json": executable_json,
                    "conversion_status": conversion_status,
                    "conversion_error": conversion_error,
                    "converter_version": converter_version,
                })
    return row


def create_simulation_run(*, run_id: str, simulation_id: str, revision: int) -> dict[str, Any]:
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    INSERT INTO piflow_process_simulation_run
                        (run_id, simulation_id, revision, status)
                    VALUES (%s, %s, %s, 'queued')
                    RETURNING run_id, simulation_id, revision, status,
                              submitted_at, started_at, finished_at, updated_at,
                              result_json, error_message, solver_diagnostics_json
                    """,
                    (run_id, simulation_id, revision),
                )
                return dict(cursor.fetchone())


def update_simulation_run(*, run_id: str, status: str, started: bool = False,
                          finished: bool = False, result_json: dict[str, Any] | None = None,
                          error_message: str | None = None,
                          solver_diagnostics_json: dict[str, Any] | None = None) -> dict[str, Any] | None:
    assignments = ["status = %s", "updated_at = now()"]
    values: list[Any] = [status]
    if started:
        assignments.append("started_at = COALESCE(started_at, now())")
    if finished:
        assignments.append("finished_at = now()")
    if result_json is not None:
        assignments.append("result_json = %s")
        values.append(Json(_json_safe(result_json)))
    if error_message is not None:
        assignments.append("error_message = %s")
        values.append(error_message)
    if solver_diagnostics_json is not None:
        assignments.append("solver_diagnostics_json = %s")
        values.append(Json(_json_safe(solver_diagnostics_json)))
    values.append(run_id)
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    f"""
                    UPDATE piflow_process_simulation_run
                    SET {', '.join(assignments)}
                    WHERE run_id = %s
                    RETURNING run_id, simulation_id, revision, status,
                              submitted_at, started_at, finished_at, updated_at,
                              result_json, error_message, solver_diagnostics_json
                    """,
                    values,
                )
                row = cursor.fetchone()
    return dict(row) if row else None


def get_simulation_run(*, run_id: str, simulation_id: str,
                       owner_user_id: str) -> dict[str, Any] | None:
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT r.run_id, r.simulation_id, r.revision, r.status,
                       r.submitted_at, r.started_at, r.finished_at, r.updated_at,
                       r.result_json, r.error_message, r.solver_diagnostics_json,
                       rev.name, rev.description, rev.editor_json, rev.property_config_json
                FROM piflow_process_simulation_run r
                JOIN piflow_process_simulation s ON s.simulation_id = r.simulation_id
                JOIN piflow_process_simulation_revision rev
                  ON rev.simulation_id = r.simulation_id AND rev.revision = r.revision
                WHERE r.run_id = %s AND r.simulation_id = %s
                  AND s.owner_user_id = %s AND s.deleted_at IS NULL
                """,
                (run_id, simulation_id, owner_user_id),
            )
            row = cursor.fetchone()
    return dict(row) if row else None


def list_simulation_runs(*, simulation_id: str, owner_user_id: str,
                         limit: int = 20) -> list[dict[str, Any]]:
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT r.run_id, r.simulation_id, r.revision, r.status,
                       r.submitted_at, r.started_at, r.finished_at, r.updated_at,
                       r.result_json, r.error_message, r.solver_diagnostics_json
                FROM piflow_process_simulation_run r
                JOIN piflow_process_simulation s ON s.simulation_id = r.simulation_id
                WHERE r.simulation_id = %s AND s.owner_user_id = %s
                  AND s.deleted_at IS NULL
                ORDER BY r.submitted_at DESC
                LIMIT %s
                """,
                (simulation_id, owner_user_id, limit),
            )
            rows = cursor.fetchall()
    return [dict(row) for row in rows]


def list_run_history(*, owner_user_id: str, page: int, page_size: int,
                     keyword: str | None = None, status: str | None = None,
                     simulation_id: str | None = None, from_date: date | None = None,
                     to_date: date | None = None) -> dict[str, Any]:
    """Return paginated runs across the owner's simulations, newest first."""
    offset = (page - 1) * page_size
    search = keyword.strip() if keyword else ""
    pattern = f"%{search}%"
    conditions = ["s.owner_user_id = %s", "s.deleted_at IS NULL"]
    filter_params: list[Any] = [owner_user_id]
    if search:
        conditions.append(
            "(r.run_id ILIKE %s OR s.name ILIKE %s OR s.description ILIKE %s "
            "OR rev.name ILIKE %s OR rev.description ILIKE %s)"
        )
        filter_params.extend([pattern] * 5)
    if status:
        conditions.append("r.status = %s")
        filter_params.append(status)
    if simulation_id:
        conditions.append("r.simulation_id = %s")
        filter_params.append(simulation_id)
    if from_date:
        conditions.append("r.submitted_at >= %s")
        filter_params.append(from_date)
    if to_date:
        conditions.append("r.submitted_at < %s + interval '1 day'")
        filter_params.append(to_date)
    where_clause = " AND ".join(conditions)
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                f"""
                SELECT COUNT(*) AS total
                FROM piflow_process_simulation_run r
                JOIN piflow_process_simulation s ON s.simulation_id = r.simulation_id
                LEFT JOIN piflow_process_simulation_revision rev
                  ON rev.simulation_id = r.simulation_id AND rev.revision = r.revision
                WHERE {where_clause}
                """,
                filter_params,
            )
            total = int(cursor.fetchone()["total"])
            cursor.execute(
                f"""
                SELECT r.run_id, r.simulation_id, r.revision, r.status,
                       r.submitted_at, r.started_at, r.finished_at, r.updated_at,
                       r.result_json, r.error_message, r.solver_diagnostics_json,
                       COALESCE(NULLIF(rev.name, ''), s.name) AS simulation_name,
                       COALESCE(NULLIF(rev.description, ''), s.description) AS simulation_description
                FROM piflow_process_simulation_run r
                JOIN piflow_process_simulation s ON s.simulation_id = r.simulation_id
                LEFT JOIN piflow_process_simulation_revision rev
                  ON rev.simulation_id = r.simulation_id AND rev.revision = r.revision
                WHERE {where_clause}
                ORDER BY r.submitted_at DESC, r.run_id DESC
                LIMIT %s OFFSET %s
                """,
                [*filter_params, page_size, offset],
            )
            rows = [dict(row) for row in cursor.fetchall()]
    return {"items": rows, "page": page, "page_size": page_size, "total": total}


def delete_simulation(*, simulation_id: str, owner_user_id: str) -> bool:
    """Soft-delete a simulation and remove all persisted run instances."""
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    DELETE FROM piflow_process_simulation_run AS r
                    USING piflow_process_simulation AS s
                    WHERE r.simulation_id = %s
                      AND s.simulation_id = r.simulation_id
                      AND s.owner_user_id = %s
                      AND s.deleted_at IS NULL
                    """,
                    (simulation_id, owner_user_id),
                )
                cursor.execute(
                    """
                    UPDATE piflow_process_simulation
                    SET deleted_at = COALESCE(deleted_at, now()),
                        updated_at = now()
                    WHERE simulation_id = %s
                      AND owner_user_id = %s
                      AND deleted_at IS NULL
                    """,
                    (simulation_id, owner_user_id),
                )
                return cursor.rowcount == 1


def delete_simulation_run(*, simulation_id: str, run_id: str,
                          owner_user_id: str) -> bool:
    """Delete one run instance after checking its owning active simulation."""
    with closing(get_connection()) as conn:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    DELETE FROM piflow_process_simulation_run AS r
                    USING piflow_process_simulation AS s
                    WHERE r.run_id = %s
                      AND r.simulation_id = %s
                      AND s.simulation_id = r.simulation_id
                      AND s.owner_user_id = %s
                      AND s.deleted_at IS NULL
                    """,
                    (run_id, simulation_id, owner_user_id),
                )
                return cursor.rowcount == 1


__all__ = [
    "create_simulation",
    "get_latest_simulation",
    "initialize_schema",
    "list_simulations",
    "save_simulation",
    "create_simulation_run",
    "update_simulation_run",
    "get_simulation_run",
    "list_simulation_runs",
    "list_run_history",
    "delete_simulation",
    "delete_simulation_run",
]
