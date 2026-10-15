"""JSON-to-IDAES execution boundary for chemical flowsheets."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from .core import OperatorError
from .flowsheet import IDAESFlowsheet
from .idaes_property_adapter import GenericIDAESPropertyAdapter
from .property_assembler import PropertyAssembler
from .property_catalog import PropertyCatalog
from .property_selection import PropertySelection
from .registry import get_operator_class


class ChemicalFlowsheetExecutor:
    """Load a v1 flow definition and execute its one global IDAES model."""

    def __init__(self, *, catalog: PropertyCatalog | None = None,
                 property_adapter: GenericIDAESPropertyAdapter | None = None):
        self.catalog = catalog or PropertyCatalog.bundled()
        self.property_adapter = property_adapter or GenericIDAESPropertyAdapter()

    def load(self, definition: dict[str, Any]) -> IDAESFlowsheet:
        """Convert JSON data into an assembled (not yet built) flowsheet."""
        self._validate_top_level(definition)
        property_data = definition["property_package"]
        if property_data.get("advanced", {}).get("enabled", False):
            raise OperatorError("advanced property overrides are not supported in schema v1")
        component_ids = [item["id"] for item in property_data["components"]]
        selection = PropertySelection(
            component_ids=component_ids,
            method=property_data["method"],
            database_version=property_data["database_version"],
        )
        snapshot = PropertyAssembler(self.catalog).build_snapshot(selection)
        package = self.property_adapter.to_property_package(
            snapshot, package_id=property_data["id"]
        )
        flowsheet = IDAESFlowsheet(
            property_package=package,
            dynamic=bool(definition.get("execution", {}).get("dynamic", False)),
        )
        records = {item["id"]: self.catalog.get_component(item["id"])
                   for item in property_data["components"]}
        component_names = {
            cas: self.property_adapter._component_name(records[cas], cas)
            for cas in component_ids
        }
        for item in definition["operators"]:
            operator_type = item["type"]
            try:
                operator_class = get_operator_class(operator_type)
            except ValueError as exc:
                raise OperatorError(str(exc)) from exc
            specifications = self._translate_specifications(
                item.get("specifications", {}), component_names
            )
            flowsheet.add_operator(operator_class(
                operator_id=item["id"],
                model_options=item.get("model_options", {}),
                specifications=specifications,
            ))
        for connection_id, endpoints in definition["connections"].items():
            if not isinstance(endpoints, list) or len(endpoints) != 2:
                raise OperatorError(
                    f"connection {connection_id!r} must be [source, target]"
                )
            source_operator, source_port = self._endpoint(endpoints[0])
            target_operator, target_port = self._endpoint(endpoints[1])
            flowsheet.connect(
                source_operator, source_port, target_operator, target_port,
                connection_id=connection_id,
            )
        if definition.get("stream_specifications"):
            raise OperatorError("stream_specifications are reserved for a later schema version")
        return flowsheet

    def execute(self, definition: dict[str, Any]) -> dict[str, Any]:
        """Load and execute a JSON flow definition."""
        flowsheet = self.load(definition)
        execution = definition.get("execution", {})
        result = flowsheet.execute(
            solver=execution.get("solver", "ipopt"),
            solver_options=execution.get("solver_options"),
            initialize=execution.get("initialize", True),
            tee=execution.get("tee", False),
        )
        result["flow_id"] = definition["id"]
        result["schema_version"] = definition["schema_version"]
        result["property_snapshot"] = flowsheet.property_package.describe()
        return result

    @staticmethod
    def from_file(path: str | Path, **kwargs) -> dict[str, Any]:
        path = Path(path)
        try:
            definition = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OperatorError(f"cannot load flow definition {str(path)!r}") from exc
        return ChemicalFlowsheetExecutor(**kwargs).execute(definition)

    @staticmethod
    def _endpoint(value: Any) -> tuple[str, str]:
        if not isinstance(value, str) or value.count(".") != 1:
            raise OperatorError("connection endpoint must use operator.port")
        operator, port = value.split(".")
        if not operator.isidentifier() or not port.isidentifier():
            raise OperatorError(f"invalid connection endpoint: {value!r}")
        return operator, port

    @staticmethod
    def _translate_specifications(specifications: dict[str, Any], component_names: dict[str, str]) -> dict[str, Any]:
        result = deepcopy(specifications)
        composition = result.get("composition")
        if composition is not None:
            if not isinstance(composition, dict):
                raise OperatorError("composition specification must be an object")
            value = composition.get("value")
            initial = composition.get("initial")
            for key in ("value", "initial"):
                mapping = composition.get(key)
                if mapping is None:
                    continue
                if not isinstance(mapping, dict):
                    raise OperatorError(f"composition.{key} must be an object")
                unknown = set(mapping) - set(component_names)
                if unknown:
                    raise OperatorError(f"composition contains unknown CAS: {sorted(unknown)}")
                composition[key] = {
                    component_names[cas]: amount for cas, amount in mapping.items()
                }
            if value is not None and abs(sum(value.values()) - 1.0) > 1e-8:
                raise OperatorError("fixed composition must sum to 1")
            if initial is not None and abs(sum(initial.values()) - 1.0) > 1e-8:
                raise OperatorError("initial composition must sum to 1")
        return result

    @staticmethod
    def _validate_top_level(definition: dict[str, Any]) -> None:
        if not isinstance(definition, dict):
            raise OperatorError("flow definition must be an object")
        if definition.get("schema_version") != 1:
            raise OperatorError("only chemical_flowsheet schema_version=1 is supported")
        if definition.get("kind") != "chemical_flowsheet":
            raise OperatorError("kind must be chemical_flowsheet")
        if not isinstance(definition.get("id"), str) or not definition["id"].isidentifier():
            raise OperatorError("flow id must be a valid identifier")
        for field in ("property_package", "operators", "connections"):
            if field not in definition:
                raise OperatorError(f"missing required flow field: {field}")
        package = definition["property_package"]
        required = ("id", "database", "database_version", "method", "components")
        if any(key not in package for key in required):
            raise OperatorError("property_package is missing a required field")
        if package["database"] != "bundled_property_catalog":
            raise OperatorError("schema v1 supports only bundled_property_catalog")
        if not isinstance(package["components"], list) or not package["components"]:
            raise OperatorError("property_package.components must be non-empty")
        if not isinstance(definition["operators"], list) or not definition["operators"]:
            raise OperatorError("operators must be a non-empty list")
        if not isinstance(definition["connections"], dict):
            raise OperatorError("connections must be an object")


def execute_json(definition_or_path: dict[str, Any] | str | Path, **kwargs) -> dict[str, Any]:
    """Convenience entry point for a dict or a JSON file path."""
    executor = ChemicalFlowsheetExecutor(**kwargs)
    if isinstance(definition_or_path, (str, Path)):
        return executor.from_file(definition_or_path, catalog=executor.catalog,
                                  property_adapter=executor.property_adapter)
    return executor.execute(definition_or_path)
