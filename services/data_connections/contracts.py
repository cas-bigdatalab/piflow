from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol

from .errors import ProviderCapabilityNotSupported


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    type_code: str
    source_id: str | None = None
    message: str = ""
    details: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResourceItem:
    name: str
    resource: str
    kind: str
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResourceListResult:
    type_code: str
    source_id: str
    items: tuple[ResourceItem, ...] = ()
    parent: str = ""
    next_cursor: str | None = None


class ResourceLister(Protocol):
    def list_resources(
        self,
        config: Mapping[str, Any],
        *,
        resource: str = "",
        keyword: str = "",
    ) -> ResourceListResult:
        ...


class TableColumnLister(Protocol):
    def list_columns(
        self,
        config: Mapping[str, Any],
        *,
        table_name: str,
    ) -> tuple[Mapping[str, Any], ...]:
        ...


class FileUploader(Protocol):
    def upload_file(
        self,
        config: Mapping[str, Any],
        *,
        local_path: str | Path,
        resource: str,
    ) -> Mapping[str, Any]:
        ...


class DataSourceProvider(ABC):
    type_code: str
    type_name: str = ""
    category: str = ""
    description: str = ""
    logo: str = ""
    enabled: bool = True
    sort_order: int = 0
    capabilities: frozenset[str] = frozenset()
    source_skill: str = ""

    def metadata(self) -> dict[str, Any]:
        """Return the Provider-owned type metadata for API consumers."""

        return {
            "type_code": self.type_code,
            "type_name": self.type_name or self.type_code,
            "category": self.category,
            "description": self.description,
            "logo": self.logo,
            "enabled": self.enabled,
            "sort_order": self.sort_order,
            "capabilities": sorted(self.capabilities),
            "init_fields": self.config_schema(),
            "extra_meta": {
                "builtin": True,
                "operator_skill": self.source_skill,
                "provider": self.__class__.__name__,
            },
        }

    def config_schema(self) -> list[dict[str, Any]]:
        """Return the Provider-owned configuration form schema."""

        return []

    def normalize_config(
        self,
        config: Mapping[str, Any],
        *,
        current: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Normalize provider configuration before validation.

        Providers may override this for type-specific normalization. Secret
        reuse is handled by DataSourceService before this hook is called.
        """

        return dict(config)

    def create(self, config: Mapping[str, Any]) -> Any:
        """Validate, persist, and return a provider-owned source model."""
        raise ProviderCapabilityNotSupported("create", type_code=self.type_code)

    def update(
        self,
        source_id: str,
        config: Mapping[str, Any],
        *,
        current: Any | None = None,
    ) -> Any:
        """Validate, persist, and return an updated source model."""
        raise ProviderCapabilityNotSupported("update", type_code=self.type_code)

    def delete(self, source_id: str) -> None:
        raise ProviderCapabilityNotSupported("delete", type_code=self.type_code)

    def get(self, source_id: str) -> Any:
        raise ProviderCapabilityNotSupported("get", type_code=self.type_code)

    def list_sources(self) -> list[Any]:
        raise ProviderCapabilityNotSupported("list_sources", type_code=self.type_code)

    @abstractmethod
    def validate(
        self,
        config: Mapping[str, Any],
        *,
        source_id: str | None = None,
    ) -> ValidationResult:
        ...

    @abstractmethod
    def read_to_file(
        self,
        config: Mapping[str, Any],
        *,
        resource: str,
        target_path: str | Path,
        source_id: str | None = None,
    ) -> Path:
        ...

    def list_resources(
        self,
        config: Mapping[str, Any],
        *,
        resource: str = "",
        keyword: str = "",
        source_id: str | None = None,
    ) -> ResourceListResult:
        raise ProviderCapabilityNotSupported(
            "list_resources",
            type_code=self.type_code,
        )

    def list_columns(
        self,
        config: Mapping[str, Any],
        *,
        table_name: str,
        source_id: str | None = None,
    ) -> tuple[Mapping[str, Any], ...]:
        raise ProviderCapabilityNotSupported(
            "list_columns",
            type_code=self.type_code,
        )

    def upload_file(
        self,
        config: Mapping[str, Any],
        *,
        local_path: str | Path,
        resource: str,
        source_id: str | None = None,
    ) -> Mapping[str, Any]:
        raise ProviderCapabilityNotSupported(
            "upload_file",
            type_code=self.type_code,
        )
