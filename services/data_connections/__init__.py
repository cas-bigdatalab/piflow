"""Provider contracts for registered data-source connections."""

from .contracts import (
    DataSourceProvider,
    FileUploader,
    ResourceItem,
    ResourceLister,
    ResourceListResult,
    TableColumnLister,
    ValidationResult,
)
from .errors import (
    DuplicateDataSourceProvider,
    DataSourceProviderError,
    ProviderCapabilityNotSupported,
    ProviderConfigurationError,
    ProviderOperationError,
    ProviderValidationError,
    UnknownDataSourceProvider,
)
from .registry import (
    DataSourceProviderRegistry,
    build_default_registry,
    default_registry,
)
from .service import DataSourceService, default_data_source_service

__all__ = [
    "DataSourceProvider",
    "DataSourceProviderError",
    "DataSourceProviderRegistry",
    "DataSourceService",
    "DuplicateDataSourceProvider",
    "FileUploader",
    "ProviderCapabilityNotSupported",
    "ProviderConfigurationError",
    "ProviderOperationError",
    "ProviderValidationError",
    "ResourceItem",
    "ResourceLister",
    "ResourceListResult",
    "TableColumnLister",
    "UnknownDataSourceProvider",
    "ValidationResult",
    "build_default_registry",
    "default_registry",
    "default_data_source_service",
]
