from __future__ import annotations

import json
from contextlib import closing
from typing import Any

from database.postgres import get_connection
from psycopg2.extras import RealDictCursor


def register_cross_domain_run(
    *, remote_run_id: str, dag_task_id: str, main_execution_server: str,
    logical_definition_json: dict[str, Any],
) -> None:
    with closing(get_connection()) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """INSERT INTO piflow_cross_domain_run
                   (remote_run_id, dag_task_id, main_execution_server, logical_definition_json)
                   VALUES (%s, %s, %s, %s::jsonb)
                   ON CONFLICT (remote_run_id) DO UPDATE SET
                     dag_task_id = EXCLUDED.dag_task_id,
                     main_execution_server = EXCLUDED.main_execution_server,
                     logical_definition_json = EXCLUDED.logical_definition_json,
                     updated_at = now()""",
                (remote_run_id, dag_task_id, main_execution_server,
                 json.dumps(logical_definition_json, ensure_ascii=False)),
            )
        conn.commit()


def register_cross_domain_subdag(
    *, parent_remote_run_id: str, parent_stop_uuid: str,
    child_remote_run_id: str, remote_grpc_target: str,
    logical_stop_uuids: list[str],
) -> None:
    with closing(get_connection()) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """INSERT INTO piflow_cross_domain_subdag
                   (parent_remote_run_id, parent_stop_uuid, child_remote_run_id,
                    remote_grpc_target, logical_stop_uuids)
                   VALUES (%s, %s, %s, %s, %s::jsonb)
                   ON CONFLICT (parent_remote_run_id, parent_stop_uuid) DO UPDATE SET
                     child_remote_run_id = EXCLUDED.child_remote_run_id,
                     remote_grpc_target = EXCLUDED.remote_grpc_target,
                     logical_stop_uuids = EXCLUDED.logical_stop_uuids,
                     updated_at = now()""",
                (parent_remote_run_id, parent_stop_uuid, child_remote_run_id,
                 remote_grpc_target, json.dumps(logical_stop_uuids)),
            )
        conn.commit()


def get_cross_domain_run(remote_run_id: str) -> dict[str, Any] | None:
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """SELECT remote_run_id, dag_task_id, main_execution_server,
                          logical_definition_json, created_at, updated_at
                   FROM piflow_cross_domain_run WHERE remote_run_id = %s""",
                (remote_run_id,),
            )
            row = cursor.fetchone()
    return dict(row) if row else None


def list_cross_domain_subdags(parent_remote_run_id: str) -> list[dict[str, Any]]:
    with closing(get_connection()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """SELECT parent_stop_uuid, child_remote_run_id, remote_grpc_target,
                          logical_stop_uuids
                   FROM piflow_cross_domain_subdag
                   WHERE parent_remote_run_id = %s ORDER BY id""",
                (parent_remote_run_id,),
            )
            rows = cursor.fetchall()
    return [dict(row) for row in rows]
