from __future__ import annotations

from typing import Any

from psycopg2 import sql


_MASTER_TABLE = "piflow_data_source"


def insert_data_source_master(
    cursor: Any,
    *,
    source_id: str,
    name: str,
    type_code: str,
) -> None:
    """Register a source in the optional shared data-source master table.

    Older deployments do not have ``piflow_data_source`` and keep each source
    type in its own table. Newer deployments may add a foreign key from the
    type-specific table to the shared master row. The schema lookup keeps the
    repository compatible with both layouts while ensuring the parent row is
    inserted before the child row in the caller's transaction.
    """

    cursor.execute(
        """
        SELECT column_name, is_nullable, column_default, is_identity
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = %s
        ORDER BY ordinal_position
        """,
        (_MASTER_TABLE,),
    )
    rows = cursor.fetchall()
    if not rows:
        return

    def row_value(row: Any, key: str, index: int) -> Any:
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            return row[index]

    columns = {
        str(row_value(row, "column_name", 0)): {
            "nullable": row_value(row, "is_nullable", 1) == "YES",
            "default": row_value(row, "column_default", 2),
            "identity": row_value(row, "is_identity", 3) == "YES",
        }
        for row in rows
    }
    if "source_id" not in columns:
        raise RuntimeError(
            f"{_MASTER_TABLE} exists but does not contain source_id"
        )

    values: dict[str, Any] = {"source_id": source_id}
    if "name" in columns:
        values["name"] = name

    # Different deployments have used different names for the source-type
    # column. Use the first column present in the known compatibility set.
    for type_column in ("type_code", "source_type", "type"):
        if type_column in columns:
            values[type_column] = type_code
            break

    missing_required = [
        column
        for column, metadata in columns.items()
        if (
            column not in values
            and not metadata["nullable"]
            and metadata["default"] is None
            and not metadata["identity"]
        )
    ]
    if missing_required:
        raise RuntimeError(
            f"{_MASTER_TABLE} has required columns that are not supported: "
            + ", ".join(sorted(missing_required))
        )

    query = sql.SQL(
        "INSERT INTO {table} ({columns}) VALUES ({placeholders}) "
        "ON CONFLICT DO NOTHING"
    ).format(
        table=sql.Identifier(_MASTER_TABLE),
        columns=sql.SQL(", ").join(sql.Identifier(column) for column in values),
        placeholders=sql.SQL(", ").join(sql.Placeholder() for _ in values),
    )
    cursor.execute(query, tuple(values.values()))
