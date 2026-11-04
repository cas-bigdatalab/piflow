from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from piflow_engine.cn.piflow.engine.datasource.mysql_client import (
    MysqlClient,
    MysqlError,
    validate_identifier,
)
from piflow_engine.cn.piflow.engine.datasource.mysql_source import MysqlSource
from repositories.mysql_source_repository import (
    delete_mysql_source as delete_mysql_source_record,
    get_mysql_source_by_id,
    insert_mysql_source,
    list_mysql_sources,
    update_mysql_source as update_mysql_source_record,
)


def create_mysql_source(
    *,
    name: str,
    host: str,
    port: int = 3306,
    username: str,
    password: str,
    database_name: str,
    address: str = "",
    charset: str = "utf8mb4",
    ssl_enabled: bool = False,
    logo: str | None = None,
) -> MysqlSource:
    resolved = validate_mysql_source_connection(
        name=name,
        host=host,
        port=port,
        username=username,
        password=password,
        database_name=database_name,
        address=address,
        charset=charset,
        ssl_enabled=ssl_enabled,
        logo=logo,
    )
    record = insert_mysql_source(**resolved)
    return _build_mysql_source(record)


def update_mysql_source(
    *,
    source_id: str,
    name: str,
    host: str,
    port: int = 3306,
    username: str,
    password: str,
    database_name: str,
    address: str = "",
    charset: str = "utf8mb4",
    ssl_enabled: bool = False,
    logo: str | None = None,
) -> MysqlSource:
    current = get_mysql_source(source_id)
    effective_password = password.strip() or current.password
    resolved = validate_mysql_source_connection(
        name=name,
        host=host,
        port=port,
        username=username,
        password=effective_password,
        database_name=database_name,
        address=address,
        charset=charset,
        ssl_enabled=ssl_enabled,
        logo=logo,
    )
    record = update_mysql_source_record(source_id=source_id, **resolved)
    if not record:
        raise MysqlError(f"mysql source not found: {source_id}")
    return _build_mysql_source(record)


def delete_mysql_source(source_id: str) -> None:
    if not delete_mysql_source_record(source_id):
        raise MysqlError(f"mysql source not found: {source_id}")


def validate_mysql_source_connection(
    *,
    name: str,
    host: str,
    port: int,
    username: str,
    password: str,
    database_name: str,
    address: str = "",
    charset: str = "utf8mb4",
    ssl_enabled: bool = False,
    logo: str | None = None,
) -> dict[str, Any]:
    normalized = _normalize_source_fields(
        name=name,
        host=host,
        port=port,
        username=username,
        password=password,
        database_name=database_name,
        address=address,
        charset=charset,
        ssl_enabled=ssl_enabled,
        logo=logo,
    )
    client = MysqlClient(
        host=normalized["host"],
        port=normalized["port"],
        username=normalized["username"],
        password=normalized["password"],
        database_name=normalized["database_name"],
        charset=normalized["charset"],
        ssl_enabled=normalized["ssl_enabled"],
    )
    client.validate_connection()
    return normalized


def validate_registered_mysql_source(source_id: str) -> dict[str, Any]:
    source = get_mysql_source(source_id)
    resolved = validate_mysql_source_connection(
        name=source.name,
        host=source.host,
        port=source.port,
        username=source.username,
        password=source.password,
        database_name=source.database_name,
        address=source.address,
        charset=source.charset,
        ssl_enabled=source.ssl_enabled,
        logo=source.logo,
    )
    return {"source_id": source.source_id, **resolved}


def get_mysql_source(source_id: str) -> MysqlSource:
    normalized_source_id = str(source_id or "").strip()
    if not normalized_source_id:
        raise ValueError("source_id is required")
    record = get_mysql_source_by_id(normalized_source_id)
    if not record:
        raise MysqlError(f"mysql source not found: {normalized_source_id}")
    return _build_mysql_source(record)


def list_registered_mysql_sources() -> list[MysqlSource]:
    return [_build_mysql_source(record) for record in list_mysql_sources()]


def list_mysql_source_tables(
    source_id: str,
    *,
    keyword: str = "",
) -> list[dict[str, Any]]:
    return get_mysql_source(source_id).to_client().list_tables(keyword=keyword)


def list_mysql_source_columns(
    source_id: str,
    *,
    table_name: str,
) -> list[dict[str, Any]]:
    normalized_table_name = validate_identifier(table_name, field_name="table_name")
    return get_mysql_source(source_id).to_client().list_columns(normalized_table_name)


def export_mysql_source_table(
    source_id: str,
    *,
    table_name: str,
    target_path: str | Path,
) -> dict[str, Any]:
    normalized_table_name = validate_identifier(table_name, field_name="table_name")
    source = get_mysql_source(source_id)
    exported = source.to_client().export_table(normalized_table_name, target_path)
    return {
        "source_id": source.source_id,
        "name": source.name,
        "database_name": source.database_name,
        "table_name": normalized_table_name,
        "local_path": str(exported),
    }


def _build_mysql_source(record: dict[str, Any]) -> MysqlSource:
    return MysqlSource(
        source_id=str(record["source_id"]),
        name=str(record.get("name", "") or ""),
        host=str(record["host"]),
        port=int(record.get("port", 3306) or 3306),
        username=str(record["username"]),
        password=str(record["password"]),
        database_name=str(record["database_name"]),
        address=str(record.get("address", "") or "") or _build_jdbc_address(
            host=str(record["host"]),
            port=int(record.get("port", 3306) or 3306),
            database_name=str(record["database_name"]),
        ),
        charset=str(record.get("charset", "utf8mb4") or "utf8mb4"),
        ssl_enabled=bool(record.get("ssl_enabled", False)),
        logo=str(record.get("logo", "") or ""),
        created_at=_as_datetime(record.get("created_at")),
        updated_at=_as_datetime(record.get("updated_at")),
    )


def _normalize_source_fields(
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
    logo: str | None,
) -> dict[str, Any]:
    normalized_port = int(port)
    if not 1 <= normalized_port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    normalized_password = str(password or "")
    if not normalized_password:
        raise ValueError("password is required")
    normalized_database = validate_identifier(database_name, field_name="database_name")
    normalized_host = _require_non_empty(host, "host")
    # JDBC address is a derived field. Keep the argument for backward
    # compatibility, but always generate it from the canonical connection
    # fields so the frontend does not need to provide it.
    normalized_address = _build_jdbc_address(
        host=normalized_host,
        port=normalized_port,
        database_name=normalized_database,
    )
    normalized_charset = str(charset or "utf8mb4").strip() or "utf8mb4"
    return {
        "name": _require_non_empty(name, "name"),
        "host": normalized_host,
        "port": normalized_port,
        "username": _require_non_empty(username, "username"),
        "password": normalized_password,
        "database_name": normalized_database,
        "address": normalized_address,
        "charset": normalized_charset,
        "ssl_enabled": bool(ssl_enabled),
        "logo": str(logo or "").strip(),
    }


def _require_non_empty(value: str, field_name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field_name} is required")
    return normalized


def _build_jdbc_address(*, host: str, port: int, database_name: str) -> str:
    return f"jdbc:mysql://{host}:{port}/{database_name}"


def _as_datetime(value: Any) -> datetime | None:
    return value if isinstance(value, datetime) else None
