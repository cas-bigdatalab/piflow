"""Common IDAES-backed operator interface."""
from __future__ import annotations
from collections.abc import Mapping
from typing import Any
from .core import OperatorError, StreamPort

def idaes_classes():
    try:
        from idaes.models.unit_models import Feed, Flash, Heater, Mixer, Separator, PressureChanger
        from pyomo.environ import Constraint, units
    except ImportError as exc:
        raise RuntimeError("IDAES-backed operators require idaes-pse and pyomo") from exc
    return Feed, Heater, Flash, Mixer, Separator, PressureChanger, Constraint, units

def resolve_idaes_options(options: dict[str, Any]) -> dict[str, Any]:
    try:
        from idaes.core import EnergyBalanceType, MaterialBalanceType, MomentumBalanceType
        from idaes.models.unit_models.separator import EnergySplittingType, SplittingType
        from idaes.models.unit_models.mixer import MixingType, MomentumMixingType
        from idaes.models.unit_models.pressure_changer import ThermodynamicAssumption
    except ImportError:
        return options
    enums = {c.__name__: c for c in (EnergyBalanceType, MaterialBalanceType,
        MomentumBalanceType, EnergySplittingType, SplittingType, MixingType,
        MomentumMixingType, ThermodynamicAssumption)}
    for name, value in list(options.items()):
        if isinstance(value, str) and "." in value:
            enum_name, member = value.split(".", 1)
            if enum_name in enums: options[name] = enums[enum_name][member]
    return options

class IDAESOperator:
    """Base class; subclasses declare ports, options and specification targets."""
    operator_type = "IDAESOperator"
    native_class_name = ""
    _port_schema: dict[str, StreamPort] = {}
    _option_defaults: dict[str, Any] = {}
    _spec_targets: dict[str, tuple[str, str]] = {}
    # Boundary units such as Feed already have all state variables specified
    # by the JSON.  Calling their full IDAES initializer can unnecessarily
    # solve a phase-equilibrium subproblem before the global flowsheet solve.
    initialize_with_idaes = True
    def __init__(self, *, operator_id: str, property_package_id: str,
                 model_options=None, specifications=None):
        if not operator_id or not operator_id.isidentifier(): raise OperatorError(f"invalid operator id: {operator_id!r}")
        self.operator_id = operator_id
        self.property_package_id = property_package_id
        self.model_options = dict(self._option_defaults)
        for name, value in (model_options or {}).items():
            if name not in self.model_options: raise OperatorError(f"unknown model option {name!r} for {self.operator_type}")
            self.model_options[name] = value
        self.specifications, self.native = dict(specifications or {}), None
    @classmethod
    def port_schema(cls): return dict(cls._port_schema)
    @classmethod
    def model_option_schema(cls): return dict(cls._option_defaults)
    @classmethod
    def specification_schema(cls): return {n: {"variable": t, "unit": u} for n, (t, u) in cls._spec_targets.items()}
    def build_idaes(self, flowsheet, property_package, *, apply_specifications=True):
        Feed, Heater, Flash, Mixer, Separator, PressureChanger, _, _ = idaes_classes()
        native = {"Feed": Feed, "Heater": Heater, "Flash": Flash,
                  "Mixer": Mixer, "Separator": Separator,
                  "PressureChanger": PressureChanger}[self.native_class_name]
        options = resolve_idaes_options(dict(self.model_options)); options["property_package"] = property_package
        if self.native_class_name == "Mixer":
            options["inlet_list"] = [name for name in self.port_schema() if name.startswith("inlet_")]
        if self.native_class_name == "Separator":
            options["outlet_list"] = [name for name in self.port_schema() if name.startswith("outlet_")]
        if hasattr(flowsheet, self.operator_id): raise OperatorError(f"flowsheet already contains component {self.operator_id!r}")
        self.native = native(**options); flowsheet.add_component(self.operator_id, self.native)
        self.add_custom_constraints()
        if apply_specifications: self.apply_specifications()
        return self.native
    def add_custom_constraints(self): pass
    def resolve_specification_target(self, target):
        result = []
        for time in self.native.flowsheet().time:
            if target == "outlet.flow_mol": result.append((self.native.outlet.flow_mol[time], None))
            elif target == "outlet.temperature": result.append((self.native.control_volume.properties_out[time].temperature, None))
            elif target == "outlet.pressure": result.append((self.native.control_volume.properties_out[time].pressure, None))
            elif target == "outlet.mole_frac": result.extend((self.native.outlet.mole_frac_comp[time, c], c) for c in self.native.config.property_package.component_list)
            elif target == "heat_duty": result.append((self.native.heat_duty[time], None))
            elif target == "delta_pressure": result.append((self.native.deltaP[time], None))
            else: raise OperatorError(f"unsupported IDAES target {target!r}")
        return result
    @staticmethod
    def _parse_spec(raw):
        if raw is None: return False, None, None
        if isinstance(raw, Mapping): return bool(raw.get("fixed", False)), raw.get("value"), raw.get("initial")
        return True, raw, None
    @staticmethod
    def convert_quantity(value, unit_name, variable, units):
        aliases = {"mol/s": units.mol / units.s, "Pa": units.Pa, "K": units.K, "W": units.W, "1": units.dimensionless, "dimensionless": units.dimensionless}
        if isinstance(value, Mapping) and "value" in value: number, source_name = value["value"], value.get("unit", unit_name)
        else: number, source_name = value, unit_name
        source, target = aliases.get(source_name, getattr(units, source_name, None)), units.get_units(variable)
        return number if source is None or target is None else units.convert_value(number, from_units=source, to_units=target)
    def apply_specifications(self):
        if self.native is None: raise OperatorError("build_idaes must be called first")
        *_, units = idaes_classes()
        for name, raw in self.specifications.items():
            if name not in self._spec_targets: raise OperatorError(f"unknown specification {name!r}")
            target, unit = self._spec_targets[name]; fixed, value, initial = self._parse_spec(raw)
            pairs = self.resolve_specification_target(target)
            if target == "outlet.mole_frac" and (value is not None or initial is not None):
                mapping = value if fixed else initial
                if not isinstance(mapping, Mapping): raise OperatorError("composition needs component mapping")
                pairs = [(var, mapping.get(component)) for var, component in pairs]
            else: pairs = [(var, value if fixed else initial) for var, _ in pairs]
            for variable, number in pairs:
                if number is not None: variable.set_value(self.convert_quantity(number, unit, variable, units))
                if fixed: variable.fix()
                else: variable.unfix()
    def describe(self):
        return {"type": self.operator_type, "id": self.operator_id,
                "property_package": self.property_package_id,
                "native_idaes_class": self.native_class_name,
                "ports": {n: {"direction": p.direction.value, "variables": dict(p.variables)}
                          for n, p in self._port_schema.items()},
                "model_options": dict(self._option_defaults),
                "specifications": self.specification_schema(),
                "initialize_with_idaes": self.initialize_with_idaes}
