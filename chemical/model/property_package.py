"""Flowsheet-scoped IDAES thermodynamic-property package wrapper."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from .core import OperatorError


@dataclass
class IDAESPropertyPackage:
    """Definition of one thermodynamic model shared by a flowsheet.

    ``factory`` is normally an IDAES parameter-block class, such as
    :class:`idaes.models.properties.modular_properties.base.generic_property.GenericParameterBlock`.
    ``configuration`` contains the component, phase and thermodynamic-method
    data required by that class.  It deliberately does not contain stream
    state (flow, temperature, pressure or composition).
    """

    package_id: str
    factory: Callable[..., Any]
    configuration: Mapping[str, Any]
    description: str = ""
    native: Any = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.package_id or not self.package_id.isidentifier():
            raise OperatorError(f"invalid property-package id: {self.package_id!r}")
        if not callable(self.factory):
            raise OperatorError("property-package factory must be callable")
        if not isinstance(self.configuration, Mapping):
            raise OperatorError("property-package configuration must be a mapping")

    def build_idaes(self, flowsheet: Any) -> Any:
        """Create and attach the IDAES parameter block to ``flowsheet`` once."""
        if self.native is not None:
            raise OperatorError(
                f"property package {self.package_id!r} is already attached to a flowsheet"
            )
        if hasattr(flowsheet, self.package_id):
            raise OperatorError(
                f"flowsheet already contains component {self.package_id!r}"
            )
        # Parameter-block factories may consume nested dictionaries while they
        # construct Pyomo components. Keep the reusable definition immutable.
        self.native = self.factory(**deepcopy(dict(self.configuration)))
        flowsheet.add_component(self.package_id, self.native)
        return self.native

    def describe(self) -> dict[str, Any]:
        """Return metadata safe to show in a process-model editor."""
        if self.native is not None:
            components = sorted(str(component) for component in self.native.component_list)
            phases = sorted(str(phase) for phase in self.native.phase_list)
        else:
            components = sorted(self.configuration.get("components", {}))
            phases = sorted(self.configuration.get("phases", {}))
        return {
            "id": self.package_id,
            "factory": (
                f"{getattr(self.factory, '__module__', type(self.factory).__module__)}."
                f"{getattr(self.factory, '__name__', type(self.factory).__name__)}"
            ),
            "description": self.description,
            "components": components,
            "phases": phases,
            "built": self.native is not None,
        }
