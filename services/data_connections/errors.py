from __future__ import annotations


class DataSourceProviderError(RuntimeError):
    """Base error for Provider operations."""

    def __init__(
        self,
        message: str,
        *,
        type_code: str | None = None,
        source_id: str | None = None,
        code: str = "provider_error",
    ) -> None:
        super().__init__(message)
        self.type_code = type_code
        self.source_id = source_id
        self.code = code


class ProviderConfigurationError(DataSourceProviderError):
    """The Provider configuration is missing or invalid."""

    def __init__(self, message: str, **kwargs: object) -> None:
        super().__init__(
            message,
            code=str(kwargs.pop("code", "invalid_configuration")),
            **kwargs,
        )


class ProviderOperationError(DataSourceProviderError):
    """A remote or local Provider operation failed."""

    def __init__(self, message: str, **kwargs: object) -> None:
        super().__init__(
            message,
            code=str(kwargs.pop("code", "operation_failed")),
            **kwargs,
        )


class ProviderValidationError(DataSourceProviderError):
    """The Provider rejected a configuration during validation."""

    def __init__(self, message: str, **kwargs: object) -> None:
        super().__init__(
            message,
            code=str(kwargs.pop("code", "validation_failed")),
            **kwargs,
        )


class ProviderCapabilityNotSupported(DataSourceProviderError):
    """The selected Provider does not implement an optional capability."""

    def __init__(
        self,
        capability: str,
        *,
        type_code: str | None = None,
    ) -> None:
        super().__init__(
            f"data-source provider does not support capability: {capability}",
            type_code=type_code,
            code="capability_not_supported",
        )
        self.capability = capability


class UnknownDataSourceProvider(DataSourceProviderError):
    """No Provider is registered for a type code."""

    def __init__(self, type_code: str) -> None:
        super().__init__(
            f"no data-source provider is registered for type_code={type_code!r}",
            type_code=type_code,
            code="unknown_provider",
        )


class DuplicateDataSourceProvider(DataSourceProviderError):
    """A type code is registered more than once."""

    def __init__(self, type_code: str) -> None:
        super().__init__(
            f"data-source provider already registered for type_code={type_code!r}",
            type_code=type_code,
            code="duplicate_provider",
        )
