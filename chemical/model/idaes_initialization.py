"""IDAES 2.12 state-block initialization support used by ThermoLib packages."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from math import isfinite
from types import FunctionType

import idaes
from idaes.core import declare_process_block_class
from idaes.models.properties.modular_properties.base import generic_property as gp
from pyomo.environ import Constraint, Objective, Suffix, check_optimal_termination, value
from pyomo.core.expr.visitor import identify_mutable_parameters, identify_variables


_POLICY = ContextVar("thermolib_state_initialization", default=None)


@contextmanager
def initialization_policy(skip_duplicate_state_solves: bool = True):
    report = {"skipped_state_solves": []}
    token = _POLICY.set((skip_duplicate_state_solves, report))
    try:
        yield report
    finally:
        _POLICY.reset(token)


def _snapshot(blocks, solver, kwargs):
    try:
        constraints, variables, parameters, roots = [], {}, {}, {}
        for block in blocks:
            roots[id(block.model())] = block.model()
            for state in block.values() if block.is_indexed() else [block]:
                if next(state.component_data_objects(Objective, active=True), None) is not None:
                    return None, []
                for constraint in state.component_data_objects(Constraint, active=True):
                    constraints.append(constraint)
                    for variable in identify_variables(constraint.expr, include_fixed=True):
                        variables[id(variable)] = variable
                    for parameter in identify_mutable_parameters(constraint.expr):
                        parameters[id(parameter)] = parameter
        point = []
        for key, variable in sorted(variables.items()):
            number = value(variable, exception=False)
            if number is None or not isfinite(number):
                return None, constraints
            point.append((key, variable.fixed, number, variable.lb, variable.ub))
        parameter_values = []
        for key, parameter in sorted(parameters.items()):
            number = value(parameter)
            if not isfinite(number):
                return None, constraints
            parameter_values.append((key, number))
        equations = tuple((id(item), str(item.expr)) for item in constraints)
        suffixes = tuple(
            (id(suffix), tuple((id(key), repr(number)) for key, number in suffix.items()))
            for root in roots.values()
            for suffix in root.component_objects(Suffix, active=True)
        )
        return (
            equations,
            tuple(point),
            tuple(parameter_values),
            suffixes,
            id(solver),
            repr(dict(solver.options)),
            repr(kwargs),
        ), constraints
    except (TypeError, ValueError, AttributeError, OverflowError):
        return None, []


def _feasible(constraints, tolerance):
    for constraint in constraints:
        body = value(constraint.body, exception=False)
        if body is None or not isfinite(body):
            return False
        if constraint.has_lb() and value(constraint.lower) - body > tolerance:
            return False
        if constraint.has_ub() and body - value(constraint.upper) > tolerance:
            return False
        for variable in identify_variables(constraint.expr, include_fixed=True):
            number = value(variable, exception=False)
            if number is None:
                return False
            if ((variable.lb is not None and number < variable.lb - tolerance) or
                    (variable.ub is not None and number > variable.ub + tolerance)):
                return False
    return True


class _StateSolve:
    def __init__(self, original, report):
        self.original = original
        self.report = report
        self.signature = None
        self.result = None

    def __call__(self, solver, blocks, **kwargs):
        signature, constraints = _snapshot(blocks, solver, kwargs)
        tolerance = min(float(solver.options.get("constr_viol_tol", 1e-8)), 1e-8)
        if (signature is not None and signature == self.signature and self.result is not None
                and _feasible(constraints, tolerance)):
            self.report["skipped_state_solves"].append({
                "state_blocks": [block.name for block in blocks],
                "reason": "unchanged_converged_subproblem",
                "constraints": len(constraints),
            })
            return self.result
        self.signature, self.result = None, None
        result = self.original(solver, blocks, **kwargs)
        if check_optimal_termination(result):
            self.signature, _ = _snapshot(blocks, solver, kwargs)
            self.result = result
        return result


class _StateBlock(gp._GenericStateBlock):
    def initialize(self, *args, **kwargs):
        policy = _POLICY.get()
        if policy is None:
            return gp._GenericStateBlock.initialize(self, *args, **kwargs)
        enabled, report = policy
        if not enabled:
            return gp._GenericStateBlock.initialize(self, *args, **kwargs)
        if idaes.__version__ != "2.12.0":
            raise RuntimeError("ThermoLib state initialization is validated for IDAES 2.12.0 only")
        upstream = gp._GenericStateBlock.initialize
        namespace = dict(upstream.__globals__)
        namespace["solve_indexed_blocks"] = _StateSolve(
            namespace["solve_indexed_blocks"], report
        )
        initialize = FunctionType(
            upstream.__code__, namespace, upstream.__name__, upstream.__defaults__, upstream.__closure__
        )
        return initialize(self, *args, **kwargs)


@declare_process_block_class("ThermoLibPropertyStateBlock", block_class=_StateBlock)
class ThermoLibPropertyStateBlockData(gp.GenericStateBlockData):
    """Generic-property equations with a scoped duplicate-solve guard."""


@declare_process_block_class("ThermoLibPropertyParameterBlock")
class ThermoLibPropertyParameterBlockData(gp.GenericParameterData):
    def build(self):
        super().build()
        self._state_block_class = ThermoLibPropertyStateBlock
