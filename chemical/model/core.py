"""Small solver-independent value objects shared by chemical operators."""
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping

class OperatorError(ValueError):
    """Invalid operator definition, option, or specification."""

class PortDirection(str, Enum):
    INPUT = "input"
    OUTPUT = "output"

@dataclass(frozen=True)
class StreamPort:
    name: str
    direction: PortDirection
    variables: Mapping[str, str] = field(default_factory=lambda: {
        "flow_mol": "mol/s", "temperature": "K", "pressure": "Pa", "mole_frac": "1",
    })
    def __post_init__(self):
        if not self.name or not self.name.isidentifier():
            raise OperatorError(f"invalid port name: {self.name!r}")
        if not self.variables:
            raise OperatorError(f"port {self.name!r} must expose variables")
