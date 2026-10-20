"""Schema-5 stream specification binding and conflict validation."""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy

from .core import OperatorError


def _convert_quantity(raw, variable):
    if not isinstance(raw, Mapping) or set(raw) != {"value", "unit"}:
        raise OperatorError("stream specification quantity must provide value and unit")
    from pyomo.environ import units
    aliases = {"1": units.dimensionless, "dimensionless": units.dimensionless,
               "mol/s": units.mol / units.s, "Pa": units.Pa, "K": units.K,
               "W": units.W}
    source = aliases.get(raw["unit"], getattr(units, raw["unit"], None))
    target = units.get_units(variable)
    return raw["value"] if source is None or target is None else units.convert_value(raw["value"], from_units=source, to_units=target)


def apply_stream_specifications(flowsheet, items, component_maps):
    """Apply port-level fixed/initial values and reject conflicts."""
    if not isinstance(items, list):
        raise OperatorError("stream_specifications must be a list")
    model = flowsheet.model
    owned, documents, seen, ids = [], [], set(), set()
    from pyomo.network import Port
    for item in items:
        if not isinstance(item, Mapping):
            raise OperatorError("stream specification must be an object")
        identifier = item.get("id")
        if (set(item) - {"id", "target", "fixed", "quantity", "initial"}
                or not isinstance(identifier, str) or not identifier):
            raise OperatorError("stream specification fields are invalid")
        if identifier in ids:
            raise OperatorError(f"duplicate stream specification id: {identifier!r}")
        ids.add(identifier)
        target = item.get("target")
        if (not isinstance(target, Mapping) or
                not {"unit", "port", "variable"}.issubset(target) or
                set(target) - {"unit", "port", "variable", "component"}):
            raise OperatorError(f"{identifier}: invalid target")
        try:
            unit = flowsheet.operators[target["unit"]].native
            port = getattr(unit, target["port"])
        except (KeyError, AttributeError) as exc:
            raise OperatorError(f"{identifier}: unknown unit or port") from exc
        if not isinstance(port, Port):
            raise OperatorError(f"{identifier}: target is not a Pyomo Port")
        name = "mole_frac_comp" if target["variable"] == "composition" else target["variable"]
        if name not in port.vars:
            raise OperatorError(f"{identifier}: variable is not exposed by the port")
        fixed = item.get("fixed")
        if type(fixed) is not bool or (fixed and "quantity" not in item) or (not fixed and "quantity" in item):
            raise OperatorError(f"{identifier}: fixed/quantity mismatch")
        if fixed and "initial" in item:
            raise OperatorError(f"{identifier}: initial is only valid for fixed=false")
        component = target.get("component")
        if component is not None:
            component = component_maps[flowsheet.operators[target["unit"]].property_package_id].get(component, component)
        elif name == "mole_frac_comp":
            raise OperatorError(f"{identifier}: composition target requires component")
        for time in flowsheet.native.time:
            index = (time, component) if component is not None else time
            try:
                var = port.vars[name][index]
            except (KeyError, TypeError) as exc:
                raise OperatorError(f"{identifier}: invalid port variable index") from exc
            if not var.is_variable_type() or id(var) in seen or var.fixed:
                raise OperatorError(f"{identifier}: variable specification conflict")
            raw = item.get("quantity") if fixed else item.get("initial")
            value = _convert_quantity(raw, var) if raw is not None else None
            owned.append((var, value, fixed)); seen.add(id(var))
        documents.append(deepcopy(item))
    for var, value, fixed in owned:
        if value is not None: var.set_value(value)
        var.fix() if fixed else var.unfix()
    model._stream_spec_owned = owned
    model._stream_spec_documents = documents
