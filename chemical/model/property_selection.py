"""User selection of components and a thermodynamic method for one flow."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .core import OperatorError
from .thermolib_manifest import SUPPORTED_FRONTEND_METHODS


@dataclass
class PropertySelection:
    component_ids: list[str]
    method: str
    database_version: str
    overrides: dict[str, Any] = field(default_factory=dict)

    def validate(self, catalog) -> None:
        if not self.component_ids:
            raise OperatorError("at least one process component is required")
        if len(set(self.component_ids)) != len(self.component_ids):
            raise OperatorError("process component list contains duplicates")
        if self.database_version != catalog.version:
            raise OperatorError(
                f"property database version {self.database_version!r} does not match "
                f"catalog version {catalog.version!r}"
            )
        if self.method not in catalog.binary_data.get("methods", {}):
            raise OperatorError(f"unsupported property method: {self.method!r}")
        if self.method not in SUPPORTED_FRONTEND_METHODS:
            raise OperatorError(
                f"property method {self.method!r} is not enabled by the ThermoLib frontend contract"
            )
        for cas in self.component_ids:
            catalog.get_component(cas)
