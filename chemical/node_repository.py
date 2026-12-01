"""PostgreSQL repository for chemical node persistence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from psycopg2.extras import RealDictCursor

from database.postgres import get_connection


CHEMICAL_NODE_TABLE = "chemical_nodes"
CHEMICAL_NODE_SOFTWARE_TABLE = "chemical_node_software"
CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE = "chemical_node_software_instances"
CHEMICAL_NODE_RUNNING_JOB_TABLE = "chemical_node_running_jobs"


@dataclass(frozen=True)
class ChemicalNodeRecord:
    name: str
    ip: str
    port: int
    software: tuple[str, ...]
    cpu_cores: float | None = None
    memory_gb: float | None = None
    free_disk_gb: float | None = None
    used_disk_gb: float | None = None
    total_disk_gb: float | None = None
    hostname: str = ""
    status: str = "unknown"
    error_message: str = ""
    last_refreshed_at: str | None = None
    software_instances: dict[str, int] | None = None


def ensure_schema(connection=None) -> None:
    conn = connection or get_connection()
    should_close = connection is None
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {CHEMICAL_NODE_TABLE} (
                    id BIGSERIAL PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    ip TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    last_config_synced_at TIMESTAMPTZ,
                    retired_at TIMESTAMPTZ,
                    os_name TEXT NOT NULL DEFAULT '',
                    os_version TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    cpu_cores DOUBLE PRECISION,
                    cpu_usage_percent DOUBLE PRECISION,
                    memory_usage_percent DOUBLE PRECISION,
                    available_memory_gb DOUBLE PRECISION,
                    total_memory_gb DOUBLE PRECISION,
                    memory_gb DOUBLE PRECISION,
                    free_disk_gb DOUBLE PRECISION,
                    used_disk_gb DOUBLE PRECISION,
                    total_disk_gb DOUBLE PRECISION,
                    hostname TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'unknown',
                    error_message TEXT NOT NULL DEFAULT '',
                    last_refreshed_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS cpu_usage_percent DOUBLE PRECISION"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS memory_usage_percent DOUBLE PRECISION"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS available_memory_gb DOUBLE PRECISION"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS total_memory_gb DOUBLE PRECISION"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS used_disk_gb DOUBLE PRECISION"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS total_disk_gb DOUBLE PRECISION"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS enabled BOOLEAN NOT NULL DEFAULT TRUE"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS last_config_synced_at TIMESTAMPTZ"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS retired_at TIMESTAMPTZ"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS os_name TEXT NOT NULL DEFAULT ''"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS os_version TEXT NOT NULL DEFAULT ''"
            )
            cursor.execute(
                f"ALTER TABLE {CHEMICAL_NODE_TABLE} "
                "ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT ''"
            )
            cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {CHEMICAL_NODE_SOFTWARE_TABLE} (
                    id BIGSERIAL PRIMARY KEY,
                    node_name TEXT NOT NULL REFERENCES {CHEMICAL_NODE_TABLE}(name) ON DELETE CASCADE,
                    software_key TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (node_name, software_key)
                )
                """
            )
            cursor.execute(
                f"""
                CREATE INDEX IF NOT EXISTS idx_{CHEMICAL_NODE_SOFTWARE_TABLE}_node_name
                ON {CHEMICAL_NODE_SOFTWARE_TABLE}(node_name)
                """
            )
            cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} (
                    id BIGSERIAL PRIMARY KEY,
                    node_name TEXT NOT NULL REFERENCES {CHEMICAL_NODE_TABLE}(name) ON DELETE CASCADE,
                    software_key TEXT NOT NULL,
                    instance_name TEXT NOT NULL,
                    concurrency_limit INTEGER NOT NULL DEFAULT 1 CHECK (concurrency_limit > 0),
                    running_count INTEGER NOT NULL DEFAULT 0 CHECK (running_count >= 0),
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (node_name, instance_name),
                    UNIQUE (node_name, software_key, instance_name),
                    CHECK (running_count <= concurrency_limit),
                    FOREIGN KEY (node_name, software_key)
                        REFERENCES {CHEMICAL_NODE_SOFTWARE_TABLE}(node_name, software_key)
                        ON DELETE RESTRICT
                )
                """
            )
            cursor.execute(
                f"""
                CREATE INDEX IF NOT EXISTS idx_{CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}_node_name
                ON {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}(node_name)
                """
            )
            cursor.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {CHEMICAL_NODE_RUNNING_JOB_TABLE} (
                    id BIGSERIAL PRIMARY KEY,
                    process_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    node_name TEXT NOT NULL,
                    software_key TEXT NOT NULL,
                    instance_id BIGINT REFERENCES {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}(id)
                        ON DELETE RESTRICT,
                    stop_name TEXT NOT NULL DEFAULT '',
                    flow_name TEXT NOT NULL DEFAULT '',
                    user_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'RUNNING',
                    started_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    finished_at TIMESTAMPTZ,
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (process_id, job_id, node_name, software_key),
                    FOREIGN KEY (node_name, software_key)
                        REFERENCES {CHEMICAL_NODE_SOFTWARE_TABLE}(node_name, software_key)
                        ON DELETE RESTRICT
                )
                """
            )
            cursor.execute(
                f"""
                CREATE INDEX IF NOT EXISTS idx_{CHEMICAL_NODE_RUNNING_JOB_TABLE}_active
                ON {CHEMICAL_NODE_RUNNING_JOB_TABLE}(node_name, status)
                """
            )
    finally:
        if should_close:
            conn.commit()
            conn.close()


def sync_config_nodes(connection, nodes: Iterable[dict[str, Any]]) -> set[str]:
    config_nodes = list(nodes)
    configured_names = [node["name"] for node in config_nodes]
    inserted_names: set[str] = set()

    with connection.cursor() as cursor:
        for node in config_nodes:
            cursor.execute(
                f"""
                INSERT INTO {CHEMICAL_NODE_TABLE} (
                    name, ip, port, enabled,
                    last_config_synced_at, retired_at, updated_at
                )
                VALUES (%s, %s, %s, TRUE, CURRENT_TIMESTAMP, NULL, CURRENT_TIMESTAMP)
                ON CONFLICT (name) DO NOTHING
                RETURNING name
                """,
                (
                    node["name"],
                    node["ip"],
                    node["port"],
                ),
            )
            inserted = cursor.fetchone() is not None
            if inserted:
                inserted_names.add(node["name"])

            if not inserted:
                cursor.execute(
                    f"""
                    UPDATE {CHEMICAL_NODE_TABLE}
                    SET ip = %s,
                        port = %s,
                        enabled = TRUE,
                        last_config_synced_at = CURRENT_TIMESTAMP,
                        retired_at = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE name = %s
                    """,
                    (node["ip"], node["port"], node["name"]),
                )

        if configured_names:
            cursor.execute(
                f"""
                UPDATE {CHEMICAL_NODE_TABLE}
                SET enabled = FALSE,
                    retired_at = COALESCE(retired_at, CURRENT_TIMESTAMP),
                    updated_at = CURRENT_TIMESTAMP
                WHERE NOT (name = ANY(%s))
                  AND enabled = TRUE
                """,
                (configured_names,),
            )

    return inserted_names


def ensure_software_instances(connection, nodes: Iterable[dict[str, Any]]) -> None:
    with connection.cursor() as cursor:
        for node in nodes:
            node_name = node["name"]
            for software in node["software"]:
                software_key = str(software).strip()
                cursor.execute(
                    f"""
                    INSERT INTO {CHEMICAL_NODE_SOFTWARE_TABLE} (
                        node_name, software_key, display_name, updated_at
                    )
                    VALUES (%s, %s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (node_name, software_key) DO NOTHING
                    """,
                    (node_name, software_key, software_key),
                )
                cursor.execute(
                    f"""
                    INSERT INTO {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} (
                        node_name, software_key, instance_name,
                        concurrency_limit, running_count, enabled, updated_at
                    )
                    VALUES (%s, %s, %s, 1, 0, TRUE, CURRENT_TIMESTAMP)
                    ON CONFLICT (node_name, instance_name) DO NOTHING
                    """,
                    (node_name, software_key, f"{software_key}-01"),
                )


def fetch_node_records(connection) -> list[dict[str, Any]]:
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT
                n.name,
                n.ip,
                n.port,
                n.enabled,
                n.os_name,
                n.os_version,
                n.description,
                COALESCE(
                    (
                        SELECT jsonb_agg(ns.software_key ORDER BY ns.software_key)
                        FROM {CHEMICAL_NODE_SOFTWARE_TABLE} ns
                        WHERE ns.node_name = n.name
                          AND ns.enabled = TRUE
                    ),
                    '[]'::jsonb
                ) AS software,
                COALESCE(
                    (
                        SELECT jsonb_agg(
                            jsonb_build_object(
                                'id', si.id,
                                'software_key', si.software_key,
                                'display_name', ns.display_name,
                                'instance_name', si.instance_name,
                                'concurrency_limit', si.concurrency_limit,
                                'running_count', si.running_count,
                                'remaining_count', GREATEST(si.concurrency_limit - si.running_count, 0),
                                'enabled', si.enabled,
                                'capacity_status', CASE
                                    WHEN NOT si.enabled THEN 'paused'
                                    WHEN si.running_count >= si.concurrency_limit THEN 'full'
                                    ELSE 'available'
                                END,
                                'scheduling_status', CASE
                                    WHEN si.enabled THEN 'participating'
                                    ELSE 'not_participating'
                                END
                            ) ORDER BY si.software_key, si.instance_name
                        )
                        FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} si
                        JOIN {CHEMICAL_NODE_SOFTWARE_TABLE} ns
                          ON ns.node_name = si.node_name
                         AND ns.software_key = si.software_key
                        WHERE si.node_name = n.name
                    ),
                    '[]'::jsonb
                ) AS software_details,
                n.cpu_cores,
                n.cpu_usage_percent,
                n.memory_usage_percent,
                n.available_memory_gb,
                n.total_memory_gb,
                n.memory_gb,
                n.free_disk_gb,
                n.used_disk_gb,
                n.total_disk_gb,
                n.hostname,
                n.status,
                n.error_message,
                n.last_refreshed_at,
                COALESCE(
                    (
                        SELECT jsonb_object_agg(usage.software_key, usage.running_count)
                        FROM (
                            SELECT si.software_key, SUM(si.running_count) AS running_count
                            FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} si
                            WHERE si.node_name = n.name
                            GROUP BY si.software_key
                        ) usage
                    ),
                    '{{}}'::jsonb
                ) AS software_instances
            FROM {CHEMICAL_NODE_TABLE} n
            WHERE n.enabled = TRUE
            ORDER BY n.name
            """
        )
        return list(cursor.fetchall())


def fetch_node_record(connection, node_name: str) -> dict[str, Any] | None:
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT
                n.name,
                n.ip,
                n.port,
                n.enabled,
                n.os_name,
                n.os_version,
                n.description,
                COALESCE(
                    (
                        SELECT jsonb_agg(ns.software_key ORDER BY ns.software_key)
                        FROM {CHEMICAL_NODE_SOFTWARE_TABLE} ns
                        WHERE ns.node_name = n.name
                          AND ns.enabled = TRUE
                    ),
                    '[]'::jsonb
                ) AS software,
                COALESCE(
                    (
                        SELECT jsonb_agg(
                            jsonb_build_object(
                                'id', si.id,
                                'software_key', si.software_key,
                                'display_name', ns.display_name,
                                'instance_name', si.instance_name,
                                'concurrency_limit', si.concurrency_limit,
                                'running_count', si.running_count,
                                'remaining_count', GREATEST(si.concurrency_limit - si.running_count, 0),
                                'enabled', si.enabled,
                                'capacity_status', CASE
                                    WHEN NOT si.enabled THEN 'paused'
                                    WHEN si.running_count >= si.concurrency_limit THEN 'full'
                                    ELSE 'available'
                                END,
                                'scheduling_status', CASE
                                    WHEN si.enabled THEN 'participating'
                                    ELSE 'not_participating'
                                END
                            ) ORDER BY si.software_key, si.instance_name
                        )
                        FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} si
                        JOIN {CHEMICAL_NODE_SOFTWARE_TABLE} ns
                          ON ns.node_name = si.node_name
                         AND ns.software_key = si.software_key
                        WHERE si.node_name = n.name
                    ),
                    '[]'::jsonb
                ) AS software_details,
                n.cpu_cores,
                n.cpu_usage_percent,
                n.memory_usage_percent,
                n.available_memory_gb,
                n.total_memory_gb,
                n.memory_gb,
                n.free_disk_gb,
                n.used_disk_gb,
                n.total_disk_gb,
                n.hostname,
                n.status,
                n.error_message,
                n.last_refreshed_at,
                COALESCE(
                    (
                        SELECT jsonb_object_agg(usage.software_key, usage.running_count)
                        FROM (
                            SELECT si.software_key, SUM(si.running_count) AS running_count
                            FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} si
                            WHERE si.node_name = n.name
                            GROUP BY si.software_key
                        ) usage
                    ),
                    '{{}}'::jsonb
                ) AS software_instances
            FROM {CHEMICAL_NODE_TABLE} n
            WHERE n.name = %s
              AND n.enabled = TRUE
            LIMIT 1
            """,
            (node_name,),
        )
        return cursor.fetchone()


def update_node_resource(
    connection,
    *,
    node_name: str,
    cpu_cores: float | None,
    cpu_usage_percent: float | None,
    memory_usage_percent: float | None,
    available_memory_gb: float | None,
    total_memory_gb: float | None,
    memory_gb: float | None,
    free_disk_gb: float | None,
    used_disk_gb: float | None,
    total_disk_gb: float | None,
    hostname: str,
    os_name: str,
    os_version: str,
    status: str,
    error_message: str,
) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_TABLE}
            SET cpu_cores = %s,
                cpu_usage_percent = %s,
                memory_usage_percent = %s,
                available_memory_gb = %s,
                total_memory_gb = %s,
                memory_gb = %s,
                free_disk_gb = %s,
                used_disk_gb = %s,
                total_disk_gb = %s,
                hostname = %s,
                os_name = %s,
                os_version = %s,
                status = %s,
                error_message = %s,
                last_refreshed_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE name = %s
            """,
            (
                cpu_cores,
                cpu_usage_percent,
                memory_usage_percent,
                available_memory_gb,
                total_memory_gb,
                memory_gb,
                free_disk_gb,
                used_disk_gb,
                total_disk_gb,
                hostname,
                os_name,
                os_version,
                status,
                error_message,
                node_name,
            ),
        )


def update_node_description(connection, *, node_name: str, description: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_TABLE}
            SET description = %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE name = %s AND enabled = TRUE
            """,
            (description, node_name),
        )
        if cursor.rowcount == 0:
            raise KeyError(f"chemical node not found: {node_name}")

def has_software(connection, *, node_name: str, software: str) -> bool:
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT 1
            FROM {CHEMICAL_NODE_SOFTWARE_TABLE}
            WHERE node_name = %s
              AND software_key = %s
              AND enabled = TRUE
            LIMIT 1
            """,
            (node_name, str(software).strip()),
        )
        row = cursor.fetchone()
        if row is None:
            cursor.execute(
                f"SELECT 1 FROM {CHEMICAL_NODE_TABLE} WHERE name = %s AND enabled = TRUE",
                (node_name,),
            )
            if cursor.fetchone() is None:
                raise KeyError(f"chemical node not found: {node_name}")
            return False
        return True


def add_node_software(
    connection,
    *,
    node_name: str,
    software_key: str,
    display_name: str | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    software_key = str(software_key).strip()
    if not software_key:
        raise ValueError("software_key must not be empty")
    display_name = str(display_name or software_key).strip() or software_key

    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"SELECT 1 FROM {CHEMICAL_NODE_TABLE} WHERE name = %s AND enabled = TRUE",
            (node_name,),
        )
        if cursor.fetchone() is None:
            raise KeyError(f"chemical node not found: {node_name}")
        cursor.execute(
            f"""
            INSERT INTO {CHEMICAL_NODE_SOFTWARE_TABLE} (
                node_name, software_key, display_name, enabled, updated_at
            )
            VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
            RETURNING software_key, display_name, enabled
            """,
            (node_name, software_key, display_name, enabled),
        )
        result = cursor.fetchone()
        if result is None:
            raise RuntimeError("failed to create node software")
        cursor.execute(
            f"""
            INSERT INTO {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} (
                node_name, software_key, instance_name,
                concurrency_limit, running_count, enabled, updated_at
            )
            VALUES (%s, %s, %s, 1, 0, TRUE, CURRENT_TIMESTAMP)
            """,
            (node_name, software_key, f"{software_key}-01"),
        )
    return {**dict(result), "running_count": 0}


def update_node_software(
    connection,
    *,
    node_name: str,
    software_key: str,
    display_name: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    updates: list[str] = []
    values: list[Any] = []
    if display_name is not None:
        normalized_display_name = str(display_name).strip()
        if not normalized_display_name:
            raise ValueError("display_name must not be empty")
        updates.append("display_name = %s")
        values.append(normalized_display_name)
    if enabled is not None:
        updates.append("enabled = %s")
        values.append(bool(enabled))
    if not updates:
        raise ValueError("display_name or enabled is required")

    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        values.extend([node_name, software_key])
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_SOFTWARE_TABLE}
            SET {', '.join(updates)}, updated_at = CURRENT_TIMESTAMP
            WHERE node_name = %s AND software_key = %s
            RETURNING software_key, display_name, enabled
            """,
            values,
        )
        result = cursor.fetchone()
        if result is None:
            raise KeyError(
                f"software '{software_key}' not found on node '{node_name}'"
            )
        cursor.execute(
            f"""
            SELECT running_count
            FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
            WHERE node_name = %s AND software_key = %s
            """,
            (node_name, software_key),
        )
        instance = cursor.fetchone()
    return {**dict(result), "running_count": int(instance["running_count"] if instance else 0)}


def delete_node_software(connection, *, node_name: str, software_key: str) -> None:
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT running_count
            FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
            WHERE node_name = %s AND software_key = %s
            FOR UPDATE
            """,
            (node_name, software_key),
        )
        instances = cursor.fetchall()
        if not instances:
            raise KeyError(
                f"software '{software_key}' not found on node '{node_name}'"
            )
        if any(int(instance["running_count"]) > 0 for instance in instances):
            raise ValueError(
                f"software '{software_key}' has running instances and cannot be deleted"
            )
        # The locked rows are removed after the count check.
        cursor.execute(
            f"""
            DELETE FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
            WHERE node_name = %s AND software_key = %s
            """,
            (node_name, software_key),
        )
        cursor.execute(
            f"""
            DELETE FROM {CHEMICAL_NODE_SOFTWARE_TABLE}
            WHERE node_name = %s AND software_key = %s
            """,
            (node_name, software_key),
        )


def list_software_instances(
    connection,
    *,
    node_name: str | None = None,
    software_key: str | None = None,
) -> list[dict[str, Any]]:
    conditions = ["i.node_name = s.node_name", "i.software_key = s.software_key"]
    params: list[Any] = []
    if node_name is not None:
        conditions.append("i.node_name = %s")
        params.append(node_name)
    if software_key is not None:
        conditions.append("i.software_key = %s")
        params.append(software_key)
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT i.id, i.node_name, i.software_key, s.display_name,
                   i.instance_name, i.concurrency_limit, i.running_count,
                   GREATEST(i.concurrency_limit - i.running_count, 0) AS remaining_count,
                   i.enabled,
                   CASE
                       WHEN NOT i.enabled THEN 'paused'
                       WHEN i.running_count >= i.concurrency_limit THEN 'full'
                       ELSE 'available'
                   END AS capacity_status,
                   CASE WHEN i.enabled THEN 'participating' ELSE 'not_participating' END
                       AS scheduling_status,
                   i.created_at, i.updated_at
            FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} i
            JOIN {CHEMICAL_NODE_SOFTWARE_TABLE} s
              ON s.node_name = i.node_name
             AND s.software_key = i.software_key
            WHERE {' AND '.join(conditions)}
            ORDER BY i.node_name, i.software_key, i.instance_name
            """,
            params,
        )
        return list(cursor.fetchall())


def add_software_instance(
    connection,
    *,
    node_name: str,
    software_key: str,
    instance_name: str,
    concurrency_limit: int,
    enabled: bool = True,
) -> dict[str, Any]:
    instance_name = str(instance_name).strip()
    if not instance_name:
        raise ValueError("instance_name must not be empty")
    if concurrency_limit <= 0:
        raise ValueError("concurrency_limit must be positive")
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT 1
            FROM {CHEMICAL_NODE_SOFTWARE_TABLE}
            WHERE node_name = %s AND software_key = %s AND enabled = TRUE
            """,
            (node_name, software_key),
        )
        if cursor.fetchone() is None:
            raise KeyError(
                f"software '{software_key}' not found on node '{node_name}'"
            )
        cursor.execute(
            f"""
            INSERT INTO {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} (
                node_name, software_key, instance_name,
                concurrency_limit, running_count, enabled, updated_at
            )
            VALUES (%s, %s, %s, %s, 0, %s, CURRENT_TIMESTAMP)
            RETURNING id, node_name, software_key, instance_name,
                      concurrency_limit, running_count, enabled
            """,
            (node_name, software_key, instance_name, concurrency_limit, enabled),
        )
        result = cursor.fetchone()
    return dict(result)


def update_software_instance(
    connection,
    *,
    instance_id: int,
    node_name: str | None = None,
    instance_name: str | None = None,
    concurrency_limit: int | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    updates: list[str] = []
    values: list[Any] = []
    if instance_name is not None:
        instance_name = str(instance_name).strip()
        if not instance_name:
            raise ValueError("instance_name must not be empty")
        updates.append("instance_name = %s")
        values.append(instance_name)
    if concurrency_limit is not None:
        if concurrency_limit <= 0:
            raise ValueError("concurrency_limit must be positive")
        updates.append("concurrency_limit = %s")
        values.append(concurrency_limit)
    if enabled is not None:
        updates.append("enabled = %s")
        values.append(bool(enabled))
    if not updates:
        raise ValueError("instance_name, concurrency_limit, or enabled is required")

    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        lock_sql = (
            f"SELECT running_count FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} "
            "WHERE id = %s"
        )
        lock_params: list[Any] = [instance_id]
        if node_name is not None:
            lock_sql += " AND node_name = %s"
            lock_params.append(node_name)
        lock_sql += " FOR UPDATE"
        cursor.execute(lock_sql, lock_params)
        current = cursor.fetchone()
        if current is None:
            raise KeyError(f"software instance not found: {instance_id}")
        if concurrency_limit is not None and concurrency_limit < int(current["running_count"]):
            raise ValueError("concurrency_limit must not be less than running_count")
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
            SET {', '.join(updates)}, updated_at = CURRENT_TIMESTAMP
            WHERE id = %s
              AND (%s IS NULL OR node_name = %s)
            RETURNING id, node_name, software_key, instance_name,
                      concurrency_limit, running_count, enabled
            """,
            [*values, instance_id, node_name, node_name],
        )
        return dict(cursor.fetchone())


def delete_software_instance(
    connection, *, instance_id: int, node_name: str | None = None
) -> None:
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        lock_sql = (
            f"SELECT running_count FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} "
            "WHERE id = %s"
        )
        lock_params: list[Any] = [instance_id]
        if node_name is not None:
            lock_sql += " AND node_name = %s"
            lock_params.append(node_name)
        lock_sql += " FOR UPDATE"
        cursor.execute(lock_sql, lock_params)
        row = cursor.fetchone()
        if row is None:
            raise KeyError(f"software instance not found: {instance_id}")
        if int(row["running_count"]) > 0:
            raise ValueError("software instance has running jobs and cannot be deleted")
        delete_sql = f"DELETE FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} WHERE id = %s"
        delete_params: list[Any] = [instance_id]
        if node_name is not None:
            delete_sql += " AND node_name = %s"
            delete_params.append(node_name)
        cursor.execute(delete_sql, delete_params)


def try_reserve_software_instance(
    connection,
    *,
    node_name: str,
    software_key: str,
) -> dict[str, Any] | None:
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT si.id
            FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} si
            JOIN {CHEMICAL_NODE_TABLE} n
              ON n.name = si.node_name
            JOIN {CHEMICAL_NODE_SOFTWARE_TABLE} s
              ON s.node_name = si.node_name
             AND s.software_key = si.software_key
            WHERE si.node_name = %s
              AND si.software_key = %s
              AND n.enabled = TRUE
              AND s.enabled = TRUE
              AND si.enabled = TRUE
              AND si.running_count < si.concurrency_limit
            ORDER BY (si.concurrency_limit - si.running_count) DESC, si.id
            FOR UPDATE SKIP LOCKED
            LIMIT 1
            """,
            (node_name, software_key),
        )
        candidate = cursor.fetchone()
        if candidate is None:
            return None
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
            SET running_count = running_count + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = %s
            RETURNING id, node_name, software_key, instance_name,
                      concurrency_limit, running_count, enabled
            """,
            (candidate["id"],),
        )
        return dict(cursor.fetchone())


def try_reserve_software_instances(
    connection,
    *,
    bindings: Iterable[tuple[str, str]],
) -> tuple[dict[str, Any], ...] | None:
    """Atomically reserve one instance for every requested software binding.

    The bindings are locked in a stable order. If any binding has no capacity,
    reservations acquired earlier in this transaction are rolled back by this
    function before returning ``None``.
    """
    normalized = tuple(
        sorted(
            {
                (str(node_name).strip(), str(software_key).strip())
                for node_name, software_key in bindings
                if str(node_name).strip() and str(software_key).strip()
            }
        )
    )
    reserved: list[dict[str, Any]] = []
    for node_name, software_key in normalized:
        row = try_reserve_software_instance(
            connection,
            node_name=node_name,
            software_key=software_key,
        )
        if row is None:
            for item in reserved:
                release_software_instance(connection, instance_id=int(item["id"]))
            return None
        reserved.append(row)
    return tuple(reserved)


def release_software_instance(connection, *, instance_id: int) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
            SET running_count = GREATEST(running_count - 1, 0),
                updated_at = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (instance_id,),
        )


def create_waiting_jobs(
    connection,
    *,
    process_id: str,
    job_id: str,
    stop_name: str,
    flow_name: str,
    user_id: str,
    bindings: Iterable[tuple[str, str]],
) -> None:
    normalized = sorted(
        {
            (str(node_name).strip(), str(software_key).strip())
            for node_name, software_key in bindings
            if str(node_name).strip() and str(software_key).strip()
        }
    )
    with connection.cursor() as cursor:
        for node_name, software_key in normalized:
            cursor.execute(
                f"""
                INSERT INTO {CHEMICAL_NODE_RUNNING_JOB_TABLE} (
                    process_id, job_id, node_name, software_key,
                    stop_name, flow_name, user_id, status,
                    started_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'WAITING', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                ON CONFLICT (process_id, job_id, node_name, software_key)
                DO UPDATE SET status = 'WAITING', instance_id = NULL,
                              finished_at = NULL,
                              error_message = '', updated_at = CURRENT_TIMESTAMP
                """,
                (
                    process_id,
                    job_id,
                    node_name,
                    software_key,
                    stop_name,
                    flow_name,
                    user_id,
                ),
            )


def start_running_jobs(
    connection,
    *,
    process_id: str,
    job_id: str,
    bindings: Iterable[tuple[str, str, int]],
) -> bool:
    normalized = sorted(
        {
            (str(node_name).strip(), str(software_key).strip(), int(instance_id))
            for node_name, software_key, instance_id in bindings
            if str(node_name).strip() and str(software_key).strip()
        }
    )
    updated = 0
    with connection.cursor() as cursor:
        for node_name, software_key, instance_id in normalized:
            cursor.execute(
                f"""
                UPDATE {CHEMICAL_NODE_RUNNING_JOB_TABLE}
                SET instance_id = %s,
                    status = 'RUNNING',
                    finished_at = NULL,
                    error_message = '',
                    updated_at = CURRENT_TIMESTAMP
                WHERE process_id = %s
                  AND job_id = %s
                  AND node_name = %s
                  AND software_key = %s
                  AND status = 'WAITING'
                """,
                (instance_id, process_id, job_id, node_name, software_key),
            )
            updated += cursor.rowcount
    return updated == len(normalized)


def finish_running_job(
    connection,
    *,
    process_id: str,
    job_id: str,
    status: str,
    error_message: str = "",
) -> None:
    if status not in {"COMPLETED", "FAILED", "ABORTED"}:
        raise ValueError(f"unsupported running job status: {status}")
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT node_name, software_key, instance_id
            FROM {CHEMICAL_NODE_RUNNING_JOB_TABLE}
            WHERE process_id = %s AND job_id = %s AND status IN ('WAITING', 'RUNNING')
            FOR UPDATE
            """,
            (process_id, job_id),
        )
        bindings = cursor.fetchall()
        if not bindings:
            return
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_RUNNING_JOB_TABLE}
            SET status = %s,
                finished_at = CURRENT_TIMESTAMP,
                error_message = %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE process_id = %s AND job_id = %s AND status IN ('WAITING', 'RUNNING')
            """,
            (status, error_message, process_id, job_id),
        )
        for binding in bindings:
            if binding["instance_id"] is None:
                continue
            cursor.execute(
                f"""
                UPDATE {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
                SET running_count = GREATEST(running_count - 1, 0),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (binding["instance_id"],),
            )


def finish_process_running_jobs(
    connection,
    *,
    process_id: str,
    status: str,
    error_message: str = "",
) -> None:
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT job_id, node_name, software_key, instance_id
            FROM {CHEMICAL_NODE_RUNNING_JOB_TABLE}
            WHERE process_id = %s AND status IN ('WAITING', 'RUNNING')
            FOR UPDATE
            """,
            (process_id,),
        )
        jobs = cursor.fetchall()
        if not jobs:
            return
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_RUNNING_JOB_TABLE}
            SET status = %s,
                finished_at = CURRENT_TIMESTAMP,
                error_message = %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE process_id = %s AND status IN ('WAITING', 'RUNNING')
            """,
            (status, error_message, process_id),
        )
        for job in jobs:
            if job["instance_id"] is None:
                continue
            cursor.execute(
                f"""
                UPDATE {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
                SET running_count = GREATEST(running_count - 1, 0),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (job["instance_id"],),
            )


def list_running_jobs(connection, *, node_name: str | None = None) -> list[dict[str, Any]]:
    conditions = ["r.status IN ('WAITING', 'RUNNING')"]
    params: list[Any] = []
    if node_name is not None:
        conditions.append("r.node_name = %s")
        params.append(node_name)
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT r.process_id, r.job_id, r.node_name, r.software_key,
                   r.instance_id, i.instance_name, i.concurrency_limit,
                   i.running_count,
                   GREATEST(i.concurrency_limit - i.running_count, 0) AS remaining_count,
                   i.enabled AS instance_enabled, s.enabled AS software_enabled,
                   CASE
                       WHEN r.status = 'WAITING' THEN 'waiting'
                       WHEN NOT s.enabled OR NOT i.enabled THEN 'paused'
                       WHEN i.running_count >= i.concurrency_limit THEN 'full'
                       ELSE 'available'
                   END AS capacity_status,
                   CASE
                       WHEN s.enabled AND i.enabled THEN 'participating'
                       ELSE 'not_participating'
                   END AS scheduling_status,
                   s.display_name, s.enabled AS enabled, r.stop_name, r.flow_name,
                   r.user_id, r.status, r.started_at, r.finished_at,
                   r.error_message
            FROM {CHEMICAL_NODE_RUNNING_JOB_TABLE} r
            JOIN {CHEMICAL_NODE_SOFTWARE_TABLE} s
              ON s.node_name = r.node_name
             AND s.software_key = r.software_key
            LEFT JOIN {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE} i
              ON i.id = r.instance_id
            WHERE {' AND '.join(conditions)}
            ORDER BY r.started_at ASC, r.id ASC
            """,
            params,
        )
        return list(cursor.fetchall())


def recover_stale_running_jobs(connection) -> int:
    """Mark jobs left by a dead service as aborted and release their counts."""
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            SELECT instance_id, COUNT(*) AS job_count
            FROM {CHEMICAL_NODE_RUNNING_JOB_TABLE}
            WHERE status IN ('WAITING', 'RUNNING')
              AND instance_id IS NOT NULL
            GROUP BY instance_id
            """
        )
        bindings = cursor.fetchall()
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_RUNNING_JOB_TABLE}
            SET status = 'ABORTED',
                finished_at = CURRENT_TIMESTAMP,
                error_message = 'service restarted before job completion',
                updated_at = CURRENT_TIMESTAMP
            WHERE status IN ('WAITING', 'RUNNING')
            """
        )
        recovered = cursor.rowcount
        for binding in bindings:
            cursor.execute(
                f"""
                UPDATE {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
                SET running_count = GREATEST(running_count - %s, 0),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (
                    int(binding["job_count"]),
                    binding["instance_id"],
                ),
            )
    return recovered


def set_running_count(connection, *, node_name: str, software: str, count: int) -> None:
    if count < 0:
        raise ValueError("software instance count must not be negative")
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
            SET running_count = %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = (
                SELECT id
                FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
                WHERE node_name = %s AND software_key = %s
                ORDER BY id
                LIMIT 1
            )
              AND %s <= concurrency_limit
            """,
            (count, node_name, software, count),
        )
        if cursor.rowcount == 0:
            raise KeyError(f"software '{software}' is not configured on node '{node_name}'")


def change_running_count(connection, *, node_name: str, software: str, delta: int) -> None:
    if delta == 0:
        return
    with connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            f"""
            UPDATE {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
            SET running_count = running_count + %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = (
                SELECT id
                FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
                WHERE node_name = %s AND software_key = %s
                ORDER BY id
                LIMIT 1
            )
              AND running_count + %s >= 0
              AND running_count + %s <= concurrency_limit
            RETURNING running_count
            """,
            (delta, node_name, software, delta, delta),
        )
        row = cursor.fetchone()
        if row is None:
            with connection.cursor(cursor_factory=RealDictCursor) as check_cursor:
                check_cursor.execute(
                    f"""
                    SELECT running_count
                    FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
                    WHERE id = (
                        SELECT id
                        FROM {CHEMICAL_NODE_SOFTWARE_INSTANCE_TABLE}
                        WHERE node_name = %s AND software_key = %s
                        ORDER BY id
                        LIMIT 1
                    )
                    """,
                    (node_name, software),
                )
                existing = check_cursor.fetchone()
            if existing is None:
                raise KeyError(f"software '{software}' is not configured on node '{node_name}'")
            raise ValueError("software instance count must not be negative")


def change_running_counts(
    connection,
    *,
    node_name: str,
    software_names: Iterable[str],
    delta: int,
) -> None:
    """Change several software counters within the caller's transaction."""
    normalized_names = sorted(
        {str(name).strip() for name in software_names if str(name).strip()}
    )
    for software in normalized_names:
        change_running_count(
            connection,
            node_name=node_name,
            software=software,
            delta=delta,
        )


def change_running_bindings(
    connection,
    *,
    bindings: Iterable[tuple[str, str]],
    delta: int,
) -> None:
    """Change software counters for possibly different resource nodes."""
    normalized = sorted(
        {
            (str(node_name).strip(), str(software).strip())
            for node_name, software in bindings
            if str(node_name).strip() and str(software).strip()
        }
    )
    for node_name, software in normalized:
        change_running_count(
            connection,
            node_name=node_name,
            software=software,
            delta=delta,
        )
