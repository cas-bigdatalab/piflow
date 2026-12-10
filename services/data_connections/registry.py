from __future__ import annotations

from collections.abc import Iterable

from .contracts import DataSourceProvider
from .errors import DuplicateDataSourceProvider, UnknownDataSourceProvider


class DataSourceProviderRegistry:
    """Maps a stable type_code to exactly one Provider."""

    def __init__(
        self,
        providers: Iterable[DataSourceProvider] = (),
    ) -> None:
        self._providers: dict[str, DataSourceProvider] = {}
        for provider in providers:
            self.register(provider)

    def register(self, provider: DataSourceProvider) -> None:
        type_code = str(getattr(provider, "type_code", "") or "").strip()
        if not type_code:
            raise ValueError("data-source provider type_code is required")
        if type_code in self._providers:
            raise DuplicateDataSourceProvider(type_code)
        self._providers[type_code] = provider

    def get(self, type_code: str) -> DataSourceProvider:
        normalized = str(type_code or "").strip()
        try:
            return self._providers[normalized]
        except KeyError as exc:
            raise UnknownDataSourceProvider(normalized) from exc

    def has(self, type_code: str) -> bool:
        return str(type_code or "").strip() in self._providers

    def list(self) -> tuple[DataSourceProvider, ...]:
        return tuple(self._providers.values())


def build_default_registry() -> DataSourceProviderRegistry:
    """Create the registry containing the built-in source Providers."""

    from .providers import DataSpaceProvider, MySQLProvider, S3Provider

    return DataSourceProviderRegistry(
        (
            DataSpaceProvider(),
            MySQLProvider(),
            S3Provider(),
        )
    )


default_registry = build_default_registry()
