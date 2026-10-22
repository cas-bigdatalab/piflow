"""Structural and numerical audits for assembled IDAES/Pyomo flowsheets."""
from __future__ import annotations

from math import isfinite
from typing import Any


def structure(model) -> dict[str, Any]:
    from pyomo.environ import Var
    from idaes.core.util.model_statistics import degrees_of_freedom
    from pyomo.environ import Constraint
    from pyomo.common.collections import ComponentSet

    active_variables = [v for v in model.component_data_objects(Var, active=True)
                        if not v.fixed]
    active_equalities = [c for c in model.component_data_objects(Constraint, active=True)
                         if c.equality]
    rank = variables = equalities = None
    outside = []
    perfect = None
    incidence_error = None
    try:
        from pyomo.contrib.incidence_analysis import IncidenceGraphInterface
        # Pyomo releases differ in accepted constructor keywords.  Keep the
        # demo's intended scope while supporting both signatures.
        try:
            graph = IncidenceGraphInterface(model, include_inequality=False,
                                            include_fixed=False)
        except TypeError:
            graph = IncidenceGraphInterface(model, include_inequality=False)
        graph_variables = list(getattr(graph, "variables", active_variables))
        graph_constraints = list(getattr(graph, "constraints", active_equalities))
        matching = graph.maximum_matching()
        rank = len(matching)
        variables = len(graph_variables)
        equalities = len(graph_constraints)
        # VarData is intentionally unhashable; ComponentSet compares Pyomo
        # components by identity and is the supported collection type here.
        participating = ComponentSet(graph_variables)
        outside = sorted(v.name for v in active_variables if v not in participating)
        perfect = rank == variables == equalities
    except Exception as exc:
        # A missing optional incidence backend must not become a misleading
        # null diagnostic. Return deterministic counts and an explicit reason.
        variables = len(active_variables)
        equalities = len(active_equalities)
        incidence_error = f"{type(exc).__name__}: {exc}"
    return {
        "degrees_of_freedom": degrees_of_freedom(model),
        "counts": {"variables": variables, "equalities": equalities,
                   "structural_rank": rank},
        "perfect_matching": perfect,
        "warnings": ([{"code": "free_variables_outside_equalities",
                        "variables": outside}] if outside else []),
        "incidence_diagnostics": ({"status": "passed" if incidence_error is None else "degraded",
                                   **({"error": incidence_error} if incidence_error else {})}),
        "scope": "active_equalities_structural_incidence",
        "numerical_rank_evaluated": False,
    }


def _state(unit, port_name, time=0):
    port = getattr(unit, port_name, None)
    if port is None:
        return None
    vars_ = port.vars
    try:
        return {name: variable[time] for name, variable in vars_.items()
                if name in {"flow_mol", "temperature", "pressure"}}
    except (KeyError, TypeError):
        return None


def _residuals(unit):
    from pyomo.environ import value
    components = list(unit.config.property_package.component_list)
    if hasattr(unit, "control_volume"):
        inlets = [unit.control_volume.properties_in[0]]
        outlets = [unit.control_volume.properties_out[0]]
    elif hasattr(unit, "mixed_state") and hasattr(unit, "inlet_list"):
        inlets = [getattr(unit, name + "_state")[0] for name in unit.create_inlet_list()]
        outlets = [unit.mixed_state[0]]
    elif hasattr(unit, "mixed_state") and hasattr(unit, "outlet_list"):
        inlets = [unit.mixed_state[0]]
        outlets = [getattr(unit, name + "_state")[0] for name in unit.create_outlet_list()]
    else:
        return None
    material = {}
    for component in components:
        material[component] = value(
            sum(state.flow_mol * state.mole_frac_comp[component] for state in inlets)
            - sum(state.flow_mol * state.mole_frac_comp[component] for state in outlets),
            exception=False,
        )
    heat = value(getattr(unit, "heat_duty", {0: 0})[0], exception=False) if hasattr(unit, "heat_duty") else 0
    work = value(getattr(unit, "work_mechanical", {0: 0})[0], exception=False) if hasattr(unit, "work_mechanical") else 0
    def hflow(state):
        return sum(state.get_enthalpy_flow_terms(phase) for phase in state.params.phase_list)
    energy = value(sum(hflow(state) for state in inlets) + heat + work - sum(hflow(state) for state in outlets), exception=False)
    return {"material": material, "energy": energy}


def _finite_or_none(value, path: str, non_finite: list[str]):
    if value is None:
        return None
    if not isfinite(value):
        non_finite.append(path)
        return None
    return value


def audit(model, operators) -> dict[str, Any]:
    from pyomo.environ import Constraint, value
    rows = {}
    material_max = energy_max = 0.0
    non_finite = []
    for name, operator in operators.items():
        residual = _residuals(operator.native)
        row = {}
        if residual is not None:
            material_values = {
                component: _finite_or_none(value_, f"units.{name}.material_residual.{component}", non_finite)
                for component, value_ in residual["material"].items()
            }
            energy_value = _finite_or_none(
                residual["energy"], f"units.{name}.energy_residual", non_finite
            )
            row["material_residual"] = {"unit": "mol/s", "value": material_values}
            row["energy_residual"] = {"unit": "W", "value": energy_value}
            finite_material = [abs(value_) for value_ in material_values.values() if value_ is not None]
            if finite_material:
                material_max = max(material_max, *finite_material)
            if energy_value is not None:
                energy_max = max(energy_max, abs(energy_value))
        rows[name] = row
    violations = []
    for constraint in model.component_data_objects(Constraint, active=True):
        body = value(constraint.body, exception=False)
        if body is None or not isfinite(body):
            non_finite.append(f"constraints.{constraint.name}.body")
            continue
        lower = value(constraint.lower, exception=False) if constraint.has_lb() else None
        upper = value(constraint.upper, exception=False) if constraint.has_ub() else None
        if (lower is not None and not isfinite(lower)) or (upper is not None and not isfinite(upper)):
            non_finite.append(f"constraints.{constraint.name}.bounds")
            continue
        violations.append(max(0.0, (lower - body) if lower is not None else 0.0,
                              (body - upper) if upper is not None else 0.0))
    return {"units": rows, "material_residual_max": material_max,
            "energy_residual_max": energy_max,
            "max_constraint_violation": max(violations, default=0.0),
            "non_finite_values": non_finite}
