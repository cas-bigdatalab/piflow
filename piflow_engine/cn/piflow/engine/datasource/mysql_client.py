from __future__ import annotations

import csv
import re
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator


DEFAULT_CONNECT_TIMEOUT_SECONDS = 10
DEFAULT_EXPORT_CHUNK_SIZE = 1000
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


class MysqlError(RuntimeError):
    """Raised when a MySQL source operation fails."""


@dataclass(frozen=True)
class MysqlClient:
    host: str
    port: int
    username: str
    password: str
    database_name: str
    charset: str = "utf8mb4"
    ssl_enabled: bool = False
    connect_timeout_seconds: int = DEFAULT_CONNECT_TIMEOUT_SECONDS

    def connect(self):
        try:
            import pymysql
        except ImportError as exc:  # pragma: no cover - depends on deployment
            raise MysqlError(
                "PyMySQL is required for MySQL sources; install the 'pymysql' package"
            ) from exc

        try:
            return pymysql.connect(
                host=self.host,
                port=self.port,
                user=self.username,
                password=self.password,
                database=self.database_name,
                charset=self.charset,
                connect_timeout=self.connect_timeout_seconds,
                read_timeout=self.connect_timeout_seconds,
                write_timeout=self.connect_timeout_seconds,
                ssl={} if self.ssl_enabled else None,
                autocommit=True,
            )
        except Exception as exc:
            raise MysqlError(
                f"failed to connect to MySQL host={self.host!r}, "
                f"port={self.port}, database={self.database_name!r}: {exc}"
            ) from exc

    def validate_connection(self) -> dict[str, Any]:
        with closing(self.connect()) as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT DATABASE(), VERSION()")
                    row = cursor.fetchone() or (None, None)
            except Exception as exc:
                raise MysqlError(f"failed to validate MySQL connection: {exc}") from exc

        return {
            "database_name": row[0] or self.database_name,
            "server_version": row[1] or "",
        }

    def list_tables(self, *, keyword: str = "") -> list[dict[str, Any]]:
        normalized_keyword = str(keyword or "").strip()
        query = (
            "SELECT TABLE_NAME, TABLE_TYPE "
            "FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA = %s"
        )
        params: list[Any] = [self.database_name]
        if normalized_keyword:
            query += " AND TABLE_NAME LIKE %s"
            params.append(f"%{normalized_keyword}%")
        query += " ORDER BY TABLE_NAME"

        with closing(self.connect()) as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.execute(query, params)
                    rows = cursor.fetchall()
            except Exception as exc:
                raise MysqlError(
                    f"failed to list MySQL tables in database={self.database_name!r}: {exc}"
                ) from exc

        return [
            {
                "table_name": str(row[0]),
                "table_type": str(row[1]),
            }
            for row in rows
        ]

    def list_columns(self, table_name: str) -> list[dict[str, Any]]:
        normalized_table_name = validate_identifier(table_name, field_name="table_name")
        query = (
            "SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, ORDINAL_POSITION "
            "FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
            "ORDER BY ORDINAL_POSITION"
        )
        with closing(self.connect()) as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.execute(query, (self.database_name, normalized_table_name))
                    rows = cursor.fetchall()
            except Exception as exc:
                raise MysqlError(
                    f"failed to list columns for MySQL table={normalized_table_name!r}: {exc}"
                ) from exc

        return [
            {
                "name": str(row[0]),
                "type": str(row[1]),
                "nullable": str(row[2]).upper() == "YES",
                "ordinal_position": int(row[3]),
            }
            for row in rows
        ]

    def export_table(
        self,
        table_name: str,
        target_path: str | Path,
        *,
        chunk_size: int = DEFAULT_EXPORT_CHUNK_SIZE,
    ) -> Path:
        normalized_table_name = validate_identifier(table_name, field_name="table_name")
        if chunk_size <= 0:
            raise ValueError("chunk_size must be greater than zero")

        target = Path(target_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        query = f"SELECT * FROM {quote_identifier(normalized_table_name)}"

        try:
            with closing(self.connect()) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(query)
                    field_names = [str(item[0]) for item in (cursor.description or [])]
                    with target.open("w", encoding="utf-8", newline="") as output:
                        writer = csv.writer(output)
                        writer.writerow(field_names)
                        while True:
                            rows = cursor.fetchmany(chunk_size)
                            if not rows:
                                break
                            writer.writerows(_csv_row(row) for row in rows)
        except MysqlError:
            raise
        except Exception as exc:
            raise MysqlError(
                f"failed to export MySQL table={normalized_table_name!r} "
                f"from database={self.database_name!r}: {exc}"
            ) from exc

        return target


def validate_identifier(value: str, *, field_name: str = "identifier") -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field_name} is required")
    if not _IDENTIFIER_RE.fullmatch(normalized):
        raise ValueError(
            f"{field_name} is invalid; only letters, digits, underscore, and '$' are allowed"
        )
    return normalized


def quote_identifier(value: str) -> str:
    normalized = validate_identifier(value)
    return f"`{normalized}`"


def _csv_row(row: Any) -> Iterator[Any]:
    for value in row:
        if isinstance(value, bytes):
            yield value.decode("utf-8", errors="replace")
        else:
            yield value
