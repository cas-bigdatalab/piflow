"""Schema-5 flowsheet definition to one global IDAES/Pyomo model."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from .core import OperatorError
from .flowsheet import IDAESFlowsheet
from .idaes_property_adapter import ThermoLibPropertyAdapter
from .property_assembler import PropertyAssembler
from .property_catalog import PropertyCatalog
from .property_selection import PropertySelection
from .registry import get_operator_class


class ChemicalFlowsheetExecutor:
    """Build and execute the single supported ``flowsheet_definition`` schema."""

    def __init__(self, *, catalog: PropertyCatalog | None = None,
                 property_adapter: ThermoLibPropertyAdapter | None = None):
        self.catalog = catalog or PropertyCatalog.bundled()
        self.property_adapter = property_adapter or ThermoLibPropertyAdapter()

    def load(self, definition: dict[str, Any]) -> IDAESFlowsheet:
        self._validate_top_level(definition)
        packages: dict[str, Any] = {}
        package_components: dict[str, dict[str, str]] = {}
        for item in definition["property_packages"]:
            package_id = item["id"]
            configuration = item["configuration"]
            component_ids, method, database_version, overrides = self._property_selection(configuration)
            snapshot = PropertyAssembler(self.catalog).build_snapshot(
                PropertySelection(component_ids=component_ids, method=method,
                                  database_version=database_version, overrides=overrides)
            )
            packages[package_id] = self.property_adapter.to_property_package(
                snapshot, package_id=package_id
            )
            package_components[package_id] = {
                cas: self.property_adapter._backend_name(
                    self.catalog.get_component(cas), cas
                ) for cas in component_ids
            }

        flowsheet = IDAESFlowsheet(property_packages=packages, dynamic=False)
        for item in definition["units"]:
            package_id = item["property_package"]
            operator_class = get_operator_class(item["type"])
            specifications = self._normalize_specifications(
                item.get("specifications", {}), package_components[package_id]
            )
            flowsheet.add_operator(operator_class(
                operator_id=item["id"], property_package_id=package_id,
                model_options=item.get("model_options", {}),
                specifications=specifications,
            ))
        for connection_id, endpoints in definition["connections"].items():
            source_operator, source_port = self._endpoint(endpoints[0])
            target_operator, target_port = self._endpoint(endpoints[1])
            source_package = flowsheet.operators[source_operator].property_package_id
            target_package = flowsheet.operators[target_operator].property_package_id
            if source_package != target_package:
                raise OperatorError(
                    f"connection {connection_id!r} links different property packages"
                )
            flowsheet.connect(source_operator, source_port, target_operator,
                              target_port, connection_id=connection_id)
        flowsheet._schema5_component_maps = package_components
        return flowsheet

    def execute(self, definition: dict[str, Any], *, solver: str = "ipopt",
                solver_options: dict[str, Any] | None = None,
                initialize: bool = True, tee: bool = False) -> dict[str, Any]:
        flowsheet = self.load(definition)
        flowsheet.build()
        from .stream_specifications import apply_stream_specifications
        apply_stream_specifications(
            flowsheet, definition["stream_specifications"],
            flowsheet._schema5_component_maps,
        )
        # Keep the schema-5 backend defaults aligned with the reference demo.
        # In particular, gradient-based IPOPT scaling can destabilize the
        # ThermoLib external-function state subproblem during initialization.
        if solver_options is None and solver == "ipopt":
            solver_options = {
                "hessian_approximation": "limited-memory",
                "tol": 1e-8,
                "constr_viol_tol": 1e-8,
                "nlp_scaling_method": "none",
                "max_iter": 500,
                "bound_relax_factor": 0,
                "bound_push": 1e-10,
                "bound_frac": 1e-10,
                "bound_mult_init_val": 1e-10,
            }
        result = flowsheet.execute(solver=solver, solver_options=solver_options,
                                   initialize=initialize, tee=tee)
        result["flow_id"] = definition.get("id", "flowsheet")
        result["schema_version"] = definition["schema_version"]
        result["property_packages"] = [
            package.describe() for package in flowsheet.property_packages.values()
        ]
        return result

    @staticmethod
    def from_file(path: str | Path, **kwargs) -> dict[str, Any]:
        try:
            definition = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OperatorError(f"cannot load flowsheet definition {path!r}") from exc
        constructor_keys = {"catalog", "property_adapter"}
        constructor_kwargs = {key: value for key, value in kwargs.items()
                              if key in constructor_keys}
        execute_kwargs = {key: value for key, value in kwargs.items()
                          if key not in constructor_keys}
        return ChemicalFlowsheetExecutor(**constructor_kwargs).execute(
            definition, **execute_kwargs
        )

    @staticmethod
    def _property_selection(configuration: dict[str, Any]):
        if not isinstance(configuration, dict):
            raise OperatorError("property package configuration must be an object")
        components = configuration.get("components", [])
        ids = [item.get("cas", item.get("id")) for item in components]
        if not ids or any(not isinstance(item, str) for item in ids):
            raise OperatorError("property package components must provide CAS identifiers")
        overrides = configuration.get("overrides", {})
        if not isinstance(overrides, dict):
            raise OperatorError("property package overrides must be an object")
        return (ids, configuration.get("method", "PR"),
                configuration.get("database_version", "20260924"), overrides)

    @staticmethod
    def _normalize_specifications(specifications: dict[str, Any], component_names):
        result = deepcopy(specifications)
        for name, entry in result.items():
            if not isinstance(entry, dict):
                continue
            quantity = entry.get("quantity")
            if quantity is not None:
                entry["value"] = quantity.get("value")
                entry["unit"] = quantity.get("unit")
                entry.pop("quantity", None)
            if name == "composition" and isinstance(entry.get("value"), dict):
                entry["value"] = {
                    component_names.get(cas, cas): value
                    for cas, value in entry["value"].items()
                }
        return result

    @staticmethod
    def _endpoint(value: Any) -> tuple[str, str]:
        if not isinstance(value, str) or value.count(".") != 1:
            raise OperatorError("connection endpoint must use unit.port")
        unit, port = value.split(".")
        if not unit.isidentifier() or not port.isidentifier():
            raise OperatorError(f"invalid connection endpoint: {value!r}")
        return unit, port

    @staticmethod
    def _validate_top_level(definition: dict[str, Any]) -> None:
        if not isinstance(definition, dict):
            raise OperatorError("flowsheet definition must be an object")
        if definition.get("schema_version") != 5 or definition.get("kind") != "flowsheet_definition":
            raise OperatorError("only schema_version=5 / kind=flowsheet_definition is supported")
        required = {"schema_version", "kind", "property_packages", "units", "connections", "stream_specifications"}
        if set(definition) != required:
            raise OperatorError(f"flowsheet definition fields must be {sorted(required)}")
        if not isinstance(definition["property_packages"], list) or not definition["property_packages"]:
            raise OperatorError("property_packages must be a non-empty list")
        package_ids = set()
        for package in definition["property_packages"]:
            if set(package) != {"id", "phases", "configuration"}:
                raise OperatorError("property package fields must be id/phases/configuration")
            if not isinstance(package["id"], str) or not package["id"].isidentifier() or package["id"] in package_ids:
                raise OperatorError("property package ids must be unique identifiers")
            if package["phases"] != ["Liq", "Vap"]:
                raise OperatorError("only phases ['Liq', 'Vap'] are supported in phase 1")
            package_ids.add(package["id"])
        if not isinstance(definition["units"], list) or not definition["units"]:
            raise OperatorError("units must be a non-empty list")
        unit_ids = set()
        for unit in definition["units"]:
            required_unit = {"id", "type", "property_package", "model_options", "specifications"}
            if set(unit) != required_unit:
                raise OperatorError("unit fields must be id/type/property_package/model_options/specifications")
            if not isinstance(unit["id"], str) or not unit["id"].isidentifier() or unit["id"] in unit_ids:
                raise OperatorError("unit ids must be unique identifiers")
            if unit["property_package"] not in package_ids:
                raise OperatorError(f"unknown property package: {unit['property_package']!r}")
            unit_ids.add(unit["id"])
        if not isinstance(definition["connections"], dict):
            raise OperatorError("connections must be an object")
        if not isinstance(definition["stream_specifications"], list):
            raise OperatorError("stream_specifications must be a list")


def execute_json(definition_or_path: dict[str, Any] | str | Path, **kwargs) -> dict[str, Any]:
    constructor_keys = {"catalog", "property_adapter"}
    constructor_kwargs = {key: value for key, value in kwargs.items()
                          if key in constructor_keys}
    execute_kwargs = {key: value for key, value in kwargs.items()
                      if key not in constructor_keys}
    executor = ChemicalFlowsheetExecutor(**constructor_kwargs)
    if isinstance(definition_or_path, (str, Path)):
        return executor.from_file(definition_or_path, **execute_kwargs)
    return executor.execute(definition_or_path, **execute_kwargs)
