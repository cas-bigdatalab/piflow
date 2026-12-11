from __future__ import annotations

from pathlib import Path
from datetime import datetime
from typing import Any, Mapping

from .mysql_client import MysqlClient, MysqlError, validate_identifier
from .mysql_source import MysqlSource

from ..contracts import DataSourceProvider, ResourceItem, ResourceListResult, ValidationResult
from ..errors import ProviderConfigurationError, ProviderOperationError


class MySQLProvider(DataSourceProvider):
    type_code = "mysql"
    type_name = "MySQL"
    category = "database"
    description = "MySQL 数据库表连接"
    capabilities = frozenset(
        {"validate", "list_resources", "list_columns", "read_to_file"}
    )
    source_skill = "mysql_source_stop"

    def config_schema(self) -> list[dict[str, Any]]:
        return [
            {"name": "name", "type": "string", "required": True, "secret": False},
            {"name": "host", "type": "string", "required": True, "secret": False},
            {"name": "port", "type": "integer", "required": True, "secret": False},
            {"name": "username", "type": "string", "required": True, "secret": False},
            {"name": "password", "type": "password", "required": True, "secret": True},
            {"name": "database_name", "type": "string", "required": True, "secret": False},
            {"name": "charset", "type": "string", "required": False, "secret": False},
            {"name": "ssl_enabled", "type": "boolean", "required": False, "secret": False},
            {"name": "logo", "type": "string", "required": False, "secret": False},
        ]

    def list_item(self, source: MysqlSource) -> dict[str, Any]:
        return {
            "source_id": source.source_id,
            "name": source.name,
            "type": self.type_name,
            "type_code": self.type_code,
            "address": f"{source.host}:{source.port}",
            "database": source.database_name,
            "logo": source.logo or self.logo,
            "created_at": source.created_at,
            "updated_at": source.updated_at,
            "status": "active",
        }

    def create(self, config: Mapping[str, Any]) -> MysqlSource:
        from repositories.mysql_source_repository import insert_mysql_source
        return self._build_source(insert_mysql_source(**self._validate_config(config)))

    def update(self, source_id: str, config: Mapping[str, Any], *, current: Any | None = None) -> MysqlSource:
        from repositories.mysql_source_repository import update_mysql_source as update_source_record
        values = dict(config)
        if not str(values.get("password") or "") and current is not None:
            values["password"] = getattr(current, "password", "")
        record = update_source_record(source_id=self._source_id(source_id), **self._validate_config(values))
        if not record:
            raise MysqlError(f"mysql source not found: {source_id}")
        return self._build_source(record)

    def delete(self, source_id: str) -> None:
        from repositories.mysql_source_repository import delete_mysql_source as delete_source_record
        if not delete_source_record(self._source_id(source_id)):
            raise MysqlError(f"mysql source not found: {source_id}")

    def get(self, source_id: str) -> MysqlSource:
        from repositories.mysql_source_repository import get_mysql_source_by_id
        record = get_mysql_source_by_id(self._source_id(source_id))
        if not record:
            raise MysqlError(f"mysql source not found: {source_id}")
        return self._build_source(record)

    def list_sources(self) -> list[MysqlSource]:
        from repositories.mysql_source_repository import list_mysql_sources
        return [self._build_source(record) for record in list_mysql_sources()]

    def normalize_config(self, config: Mapping[str, Any], *, current: Mapping[str, Any] | None = None) -> dict[str, Any]:
        result = dict(config)
        if current and not str(result.get("password") or ""):
            result["password"] = getattr(current, "password", current.get("password", "") if isinstance(current, Mapping) else "")
        return result

    def validate(
        self,
        config: Mapping[str, Any],
        *,
        source_id: str | None = None,
    ) -> ValidationResult:
        try:
            resolved = self._validate_config(config)
        except ProviderConfigurationError as exc:
            return ValidationResult(False, self.type_code, source_id, str(exc))
        except Exception as exc:
            return ValidationResult(False, self.type_code, source_id, str(exc))

        public_details = {key: value for key, value in resolved.items() if key != "password"}
        return ValidationResult(
            valid=True,
            type_code=self.type_code,
            source_id=source_id,
            details=public_details,
        )

    def list_resources(
        self,
        config: Mapping[str, Any],
        *,
        resource: str = "",
        keyword: str = "",
        source_id: str | None = None,
    ) -> ResourceListResult:
        source_id = self._source_id(source_id)
        try:
            tables = self.get(source_id).to_client().list_tables(keyword=keyword)
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to list MySQL tables: {exc}",
                type_code=self.type_code,
                source_id=source_id,
            ) from exc

        items = []
        for table in tables or []:
            if not isinstance(table, Mapping):
                continue
            name = str(table.get("table_name") or table.get("name") or "").strip()
            if name:
                items.append(
                    ResourceItem(
                        name=name,
                        resource=name,
                        kind="table",
                        metadata=dict(table),
                    )
                )
        return ResourceListResult(
            type_code=self.type_code,
            source_id=source_id,
            items=tuple(items),
        )

    def list_columns(
        self,
        config: Mapping[str, Any],
        *,
        table_name: str,
        source_id: str | None = None,
    ) -> tuple[Mapping[str, Any], ...]:
        source_id = self._source_id(source_id)
        try:
            return tuple(self.get(source_id).to_client().list_columns(validate_identifier(self._required_value(table_name, "table_name"), field_name="table_name")))
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to list MySQL columns: {exc}",
                type_code=self.type_code,
                source_id=source_id,
            ) from exc

    def read_to_file(
        self,
        config: Mapping[str, Any],
        *,
        resource: str,
        target_path: str | Path,
        source_id: str | None = None,
    ) -> Path:
        source_id = self._source_id(source_id)
        target = Path(target_path).expanduser().resolve()
        try:
            table = validate_identifier(self._required_value(resource, "table_name"), field_name="table_name")
            return Path(str(self.get(source_id).to_client().export_table(table, target))).expanduser().resolve()
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to export MySQL table: {exc}",
                type_code=self.type_code,
                source_id=source_id,
            ) from exc

    @staticmethod
    def _required(config: Mapping[str, Any], field_name: str) -> str:
        return MySQLProvider._required_value(config.get(field_name), field_name)

    @staticmethod
    def _required_value(value: Any, field_name: str) -> str:
        normalized = str(value or "").strip()
        if not normalized:
            raise ProviderConfigurationError(f"{field_name} is required")
        return normalized

    @staticmethod
    def _source_id(source_id: str | None) -> str:
        return MySQLProvider._required_value(source_id, "source_id")

    def _validate_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        port = int(config.get("port", 3306))
        if not 1 <= port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        host = self._required(config, "host")
        database = validate_identifier(self._required(config, "database_name"), field_name="database_name")
        password = self._required(config, "password")
        values = {"name": str(config.get("name") or "mysql validation").strip(), "host": host, "port": port, "username": self._required(config, "username"), "password": password, "database_name": database, "address": f"jdbc:mysql://{host}:{port}/{database}", "charset": str(config.get("charset") or "utf8mb4").strip() or "utf8mb4", "ssl_enabled": bool(config.get("ssl_enabled", False)), "logo": str(config.get("logo") or "").strip()}
        if not values["name"]:
            raise ValueError("name is required")
        MysqlClient(host=host, port=port, username=values["username"], password=password, database_name=database, charset=values["charset"], ssl_enabled=values["ssl_enabled"]).validate_connection()
        return values

    @staticmethod
    def _build_source(record: Mapping[str, Any]) -> MysqlSource:
        return MysqlSource(source_id=str(record["source_id"]), name=str(record.get("name", "") or ""), host=str(record["host"]), port=int(record.get("port", 3306) or 3306), username=str(record["username"]), password=str(record["password"]), database_name=str(record["database_name"]), address=str(record.get("address", "") or f"jdbc:mysql://{record['host']}:{int(record.get('port', 3306) or 3306)}/{record['database_name']}"), charset=str(record.get("charset", "utf8mb4") or "utf8mb4"), ssl_enabled=bool(record.get("ssl_enabled", False)), logo=str(record.get("logo", "") or ""), created_at=record.get("created_at") if isinstance(record.get("created_at"), datetime) else None, updated_at=record.get("updated_at") if isinstance(record.get("updated_at"), datetime) else None)
