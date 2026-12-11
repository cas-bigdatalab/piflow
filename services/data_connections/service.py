from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .contracts import DataSourceProvider, ValidationResult
from .errors import (
    DataSourceProviderError,
    ProviderOperationError,
    ProviderValidationError,
)
from .registry import DataSourceProviderRegistry, default_registry


_SECRET_FIELDS: dict[str, frozenset[str]] = {
    "dataspace": frozenset({"auth_code", "ftp_password"}),
    "mysql": frozenset({"password"}),
    "s3": frozenset({"access_key", "secret_key"}),
}


class DataSourceService:
    """Unified facade whose persistence and access are owned by Providers."""

    def __init__(self, registry: DataSourceProviderRegistry = default_registry) -> None:
        self.registry = registry

    def create(
        self,
        *,
        type_code: str,
        name: str,
        config: Mapping[str, Any],
    ) -> dict[str, Any]:
        provider = self.registry.get(type_code)
        normalized = provider.normalize_config(
            self._with_name(config, name),
        )
        self._validate(provider, normalized)
        try:
            source = self._legacy_create(provider.type_code, normalized)
        except DataSourceProviderError:
            raise
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to create data source: {exc}",
                type_code=provider.type_code,
            ) from exc
        return self.serialize(provider.type_code, source)

    def update(
        self,
        *,
        source_id: str,
        name: str,
        config: Mapping[str, Any],
    ) -> dict[str, Any]:
        source_id = self._required(source_id, "source_id")
        current_type, current = self._find_source(source_id)
        provider = self.registry.get(current_type)
        merged = self._merge_secret_fields(
            provider.type_code,
            self._with_name(config, name),
            current,
        )
        normalized = provider.normalize_config(merged, current=current)
        self._validate(provider, normalized, source_id=source_id)
        try:
            source = self._legacy_update(provider.type_code, source_id, normalized)
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to update data source: {exc}",
                type_code=provider.type_code,
                source_id=source_id,
            ) from exc
        return self.serialize(provider.type_code, source)

    def delete(self, *, source_id: str) -> None:
        source_id = self._required(source_id, "source_id")
        type_code, _ = self._find_source(source_id)
        try:
            self._legacy_delete(type_code, source_id)
        except Exception as exc:
            raise ProviderOperationError(
                f"failed to delete data source: {exc}",
                type_code=type_code,
                source_id=source_id,
            ) from exc

    def get(self, *, source_id: str) -> dict[str, Any]:
        source_id = self._required(source_id, "source_id")
        type_code, source = self._find_source(source_id)
        return self.serialize(type_code, source)

    def list(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for provider in self.registry.list():
            for source in self._legacy_list(provider.type_code):
                summary = provider.list_item(source)
                items.append(
                    {
                        key: self._json_value(value)
                        for key, value in summary.items()
                    }
                )
        return items

    def validate(
        self,
        *,
        type_code: str,
        config: Mapping[str, Any],
        source_id: str | None = None,
    ) -> ValidationResult:
        provider = self.registry.get(type_code)
        normalized = provider.normalize_config(dict(config))
        return self._validate(provider, normalized, source_id=source_id)

    def validate_by_id(self, *, source_id: str) -> ValidationResult:
        """Validate the persisted configuration for a registered source."""

        source_id = self._required(source_id, "source_id")
        type_code, source = self._find_source(source_id)
        provider = self.registry.get(type_code)
        normalized = provider.normalize_config(
            self._as_dict(source),
            current=source,
        )
        return self._validate(provider, normalized, source_id=source_id)

    def list_resources(
        self,
        *,
        source_id: str,
        resource: str = "",
        keyword: str = "",
    ):
        type_code, source = self._find_source(self._required(source_id, "source_id"))
        provider = self.registry.get(type_code)
        config = self._as_dict(source)
        return provider.list_resources(
            config,
            resource=resource,
            keyword=keyword,
            source_id=source_id,
        )

    def list_columns(self, *, source_id: str, table_name: str):
        type_code, source = self._find_source(self._required(source_id, "source_id"))
        provider = self.registry.get(type_code)
        return provider.list_columns(
            self._as_dict(source),
            table_name=table_name,
            source_id=source_id,
        )

    def read_to_file(
        self,
        *,
        source_id: str,
        resource: str,
        target_path: str | Path,
    ) -> Path:
        type_code, source = self._find_source(self._required(source_id, "source_id"))
        provider = self.registry.get(type_code)
        return provider.read_to_file(
            self._as_dict(source),
            resource=resource,
            target_path=target_path,
            source_id=source_id,
        )

    def serialize(self, type_code: str, source: Any) -> dict[str, Any]:
        data = self._as_dict(source)
        secret_fields = _SECRET_FIELDS.get(type_code, frozenset())
        result: dict[str, Any] = {
            "type_code": type_code,
            "status": "active",
        }
        for key, value in data.items():
            if key in secret_fields:
                result[key] = self._mask_secret(value)
            else:
                result[key] = self._json_value(value)
        return result

    def _validate(
        self,
        provider: DataSourceProvider,
        config: Mapping[str, Any],
        *,
        source_id: str | None = None,
    ) -> ValidationResult:
        try:
            result = provider.validate(config, source_id=source_id)
        except Exception as exc:
            raise ProviderValidationError(
                f"failed to validate data source: {exc}",
                type_code=provider.type_code,
                source_id=source_id,
            ) from exc
        if not result.valid:
            raise ProviderValidationError(
                result.message or "data source validation failed",
                type_code=provider.type_code,
                source_id=source_id,
            )
        return result

    def _find_source(self, source_id: str) -> tuple[str, Any]:
        matches: list[tuple[str, Any]] = []
        for provider in self.registry.list():
            for source in self._legacy_list(provider.type_code):
                if str(getattr(source, "source_id", "")) == source_id:
                    matches.append((provider.type_code, source))
        if not matches:
            raise ProviderOperationError(
                f"data source not found: {source_id}",
                source_id=source_id,
                code="source_not_found",
            )
        if len(matches) > 1:
            raise ProviderOperationError(
                f"data source id is ambiguous: {source_id}",
                source_id=source_id,
                code="ambiguous_source_id",
            )
        return matches[0]

    # Compatibility hook names retained for callers that customized the old
    # facade. These hooks are Provider-backed and contain no old-service code.
    def _legacy_create(self, type_code: str, config: Mapping[str, Any]) -> Any:
        return self.registry.get(type_code).create(config)

    def _legacy_update(self, type_code: str, source_id: str, config: Mapping[str, Any], *, current: Any | None = None) -> Any:
        return self.registry.get(type_code).update(source_id, config, current=current)

    def _legacy_delete(self, type_code: str, source_id: str) -> None:
        return self.registry.get(type_code).delete(source_id)

    def _legacy_list(self, type_code: str) -> list[Any]:
        return self.registry.get(type_code).list_sources()

    @staticmethod
    def _with_name(config: Mapping[str, Any], name: str) -> dict[str, Any]:
        result = dict(config)
        result["name"] = str(name or "").strip()
        return result

    @staticmethod
    def _merge_secret_fields(
        type_code: str,
        config: Mapping[str, Any],
        current: Any,
    ) -> dict[str, Any]:
        result = dict(config)
        for field_name in _SECRET_FIELDS.get(type_code, frozenset()):
            if not str(result.get(field_name) or ""):
                result[field_name] = getattr(current, field_name, "")
        return result

    @staticmethod
    def _as_dict(source: Any) -> dict[str, Any]:
        if isinstance(source, Mapping):
            return dict(source)
        if is_dataclass(source):
            return {field.name: getattr(source, field.name) for field in fields(source)}
        return dict(vars(source))

    @staticmethod
    def _mask_secret(value: Any) -> str:
        value = str(value or "")
        if not value:
            return ""
        if len(value) <= 6:
            return "*" * len(value)
        return f"{value[:3]}***{value[-2:]}"

    @staticmethod
    def _json_value(value: Any) -> Any:
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, Path):
            return str(value)
        return value

    @staticmethod
    def _required(value: Any, field_name: str) -> str:
        normalized = str(value or "").strip()
        if not normalized:
            raise ProviderOperationError(
                f"{field_name} is required",
                code="invalid_request",
            )
        return normalized


default_data_source_service = DataSourceService()
