"""IDAES-backed chemical-process operator model."""

from .core import OperatorError, PortDirection, StreamPort
from .flowsheet import IDAESFlowsheet, StreamConnection
from .operator_base import IDAESOperator
from .operators import Flash, Heater, Source
from .property_package import IDAESPropertyPackage
from .property_catalog import PropertyCatalog
from .property_selection import PropertySelection
from .property_assembler import PropertyAssembler
from .idaes_property_adapter import GenericIDAESPropertyAdapter
from .json_executor import ChemicalFlowsheetExecutor, execute_json
from .registry import OPERATOR_REGISTRY, get_operator_class, register_operator

__all__ = [
    "Flash", "Heater", "IDAESFlowsheet", "IDAESOperator", "IDAESPropertyPackage", "OPERATOR_REGISTRY",
    "ChemicalFlowsheetExecutor", "execute_json", "GenericIDAESPropertyAdapter", "OperatorError", "PortDirection", "PropertyAssembler", "PropertyCatalog",
    "PropertySelection", "Source", "StreamPort",
    "StreamConnection", "get_operator_class", "register_operator",
]
