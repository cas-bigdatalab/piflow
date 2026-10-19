"""Assembly and solve lifecycle for an IDAES chemical flowsheet."""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from typing import Any

from .core import OperatorError, PortDirection
from .operator_base import IDAESOperator
from .property_package import IDAESPropertyPackage


@dataclass(frozen=True)
class StreamConnection:
    """A directed equality connection from one unit outlet to another inlet."""

    connection_id: str
    source_operator: str
    source_port: str
    target_operator: str
    target_port: str


class IDAESFlowsheet:
    """One global Pyomo/IDAES model composed from chemical unit operators.

    The object collects units and stream connections first.  :meth:`build`
    then creates one shared property package, constructs every unit, and
    expands every Pyomo ``Arc`` into equality constraints.  Units are *not*
    individually executed; :meth:`solve` solves the complete equation system.
    """

    def __init__(self, *, property_packages: dict[str, IDAESPropertyPackage], dynamic: bool = False):
        if not property_packages or any(
            not isinstance(package, IDAESPropertyPackage)
            or package_id != package.package_id
            for package_id, package in property_packages.items()
        ):
            raise OperatorError("property_packages must be a non-empty id-to-package mapping")
        self.property_packages = dict(property_packages)
        self.dynamic = dynamic
        self.operators: dict[str, IDAESOperator] = {}
        self.connections: list[StreamConnection] = []
        self.model: Any = None
        self.native: Any = None
        self._built = False
        self._initialized = False
        self._last_result: Any = None

    def add_operator(self, operator: IDAESOperator) -> IDAESOperator:
        if self._built:
            raise OperatorError("cannot add operators after build; create a new flowsheet")
        if not isinstance(operator, IDAESOperator):
            raise OperatorError("operator must inherit IDAESOperator")
        if operator.operator_id in self.operators:
            raise OperatorError(f"duplicate operator id: {operator.operator_id!r}")
        self.operators[operator.operator_id] = operator
        return operator

    def connect(
        self,
        source_operator: str,
        source_port: str,
        target_operator: str,
        target_port: str,
        *,
        connection_id: str | None = None,
    ) -> StreamConnection:
        if self._built:
            raise OperatorError("cannot add connections after build; create a new flowsheet")
        source = self._get_port(source_operator, source_port, PortDirection.OUTPUT)
        target = self._get_port(target_operator, target_port, PortDirection.INPUT)
        if connection_id is None:
            connection_id = f"{source_operator}_{source_port}_to_{target_operator}_{target_port}"
        if not connection_id.isidentifier():
            raise OperatorError(f"invalid connection id: {connection_id!r}")
        if any(c.connection_id == connection_id for c in self.connections):
            raise OperatorError(f"duplicate connection id: {connection_id!r}")
        if any(c.target_operator == target_operator and c.target_port == target_port for c in self.connections):
            raise OperatorError(f"input {target_operator}.{target_port} already has a stream connection")
        if any(c.source_operator == source_operator and c.source_port == source_port for c in self.connections):
            raise OperatorError(f"output {source_operator}.{source_port} already has a stream connection; use a splitter")
        # Port schemas may have specialised state sets, but common variables
        # must agree before an IDAES Arc is created.
        if set(source.variables) != set(target.variables):
            raise OperatorError(
                f"incompatible ports: {source_operator}.{source_port} and "
                f"{target_operator}.{target_port} expose different state variables"
            )
        connection = StreamConnection(
            connection_id, source_operator, source_port, target_operator, target_port
        )
        self.connections.append(connection)
        return connection

    def _get_port(self, operator_id: str, port_name: str, direction: PortDirection):
        try:
            operator = self.operators[operator_id]
        except KeyError as exc:
            raise OperatorError(f"unknown operator: {operator_id!r}") from exc
        try:
            port = operator.port_schema()[port_name]
        except KeyError as exc:
            raise OperatorError(f"unknown port: {operator_id}.{port_name}") from exc
        if port.direction != direction:
            raise OperatorError(
                f"{operator_id}.{port_name} is a {port.direction.value} port, "
                f"not a {direction.value} port"
            )
        return port

    def build(self) -> Any:
        """Construct the one global IDAES/Pyomo model and connection equations."""
        if self._built:
            return self.model
        if not self.operators:
            raise OperatorError("flowsheet needs at least one operator")
        try:
            from idaes.core import FlowsheetBlock
            from pyomo.environ import ConcreteModel, TransformationFactory
            from pyomo.network import Arc
        except ImportError as exc:
            raise RuntimeError("IDAESFlowsheet requires idaes-pse and pyomo") from exc

        self.model = ConcreteModel()
        self.model.fs = FlowsheetBlock(dynamic=self.dynamic)
        self.native = self.model.fs
        native_property_packages = {
            package_id: package.build_idaes(self.native)
            for package_id, package in self.property_packages.items()
        }
        for operator in self.operators.values():
            operator.build_idaes(
                self.native,
                native_property_packages[operator.property_package_id],
            )
        for connection in self.connections:
            source = getattr(self.operators[connection.source_operator].native, connection.source_port)
            target = getattr(self.operators[connection.target_operator].native, connection.target_port)
            self.native.add_component(
                connection.connection_id, Arc(source=source, destination=target)
            )
        TransformationFactory("network.expand_arcs").apply_to(self.model)
        self._built = True
        return self.model

    def degrees_of_freedom(self) -> int:
        """Return structural degrees of freedom for the assembled model."""
        if not self._built:
            self.build()
        from idaes.core.util.model_statistics import degrees_of_freedom
        return degrees_of_freedom(self.model)

    def check_structure(self) -> dict[str, Any]:
        """Run non-numerical structural checks before initialization/solve."""
        if not self._built:
            self.build()
        from idaes.core.util.model_statistics import (
            degrees_of_freedom,
            number_variables,
            number_total_constraints,
        )
        dof = degrees_of_freedom(self.model)
        return {
            "status": "passed" if dof == 0 else "incomplete",
            "degrees_of_freedom": dof,
            "variables": number_variables(self.model),
            "constraints": number_total_constraints(self.model),
            "operator_count": len(self.operators),
            "connection_count": len(self.connections),
        }

    def initialize(self, *, solver: str | None = None,
                   solver_options: dict[str, Any] | None = None,
                   outlvl: Any = None) -> dict[str, Any]:
        """Initialize every unit in topological insertion order.

        IDAES unit initializers are deliberately invoked after the global model
        has been assembled.  This preserves the equation-flow semantics: units
        share one property package and one set of connection constraints.
        """
        if not self._built:
            self.build()
        try:
            from idaes.core.util.initialization import propagate_state
            from pyomo.environ import Constraint, Var, value
        except ImportError as exc:
            raise RuntimeError("IDAESFlowsheet requires idaes-pse and a configured solver") from exc
        try:
            from .idaes_initialization import initialization_policy
        except ImportError:
            # Duplicate-state-solve suppression is an optimization copied from
            # the reference demo. The normal IDAES initializer remains correct
            # when that optional helper is not present in a deployment.
            @contextmanager
            def initialization_policy():
                yield {"skipped_state_solves": []}
        # IDAES unit ``initialize`` methods expect the solver name and solver
        # options (usually called ``optarg``), not the instantiated Pyomo
        # solver object returned by ``get_solver``.  The latter is reserved
        # for the final flowsheet-wide solve below.
        solver_name = solver or "ipopt"
        incoming = {operator_id: [] for operator_id in self.operators}
        successors = {operator_id: [] for operator_id in self.operators}
        indegree = {operator_id: 0 for operator_id in self.operators}
        for connection in self.connections:
            incoming[connection.target_operator].append(connection)
            successors[connection.source_operator].append(connection.target_operator)
            indegree[connection.target_operator] += 1

        # Arcs impose equations globally but do not copy numeric initial
        # values.  Match the demo's forward initialization: propagate each
        # upstream outlet into its downstream inlet before unit.initialize.
        # Without this, a Heater VLE state begins from GenericProperty's
        # default composition instead of the specified source composition.
        ready = [name for name in self.operators if indegree[name] == 0]
        initialization_order = []
        while ready:
            operator_id = ready.pop(0)
            initialization_order.append(operator_id)
            for target in successors[operator_id]:
                indegree[target] -= 1
                if indegree[target] == 0:
                    ready.append(target)
        if len(initialization_order) != len(self.operators):
            raise OperatorError("flowsheet initialization requires an acyclic connection graph")

        # Match the reference demo: a unit initializer solves a temporary,
        # forward-feasible problem.  Its final user-facing specifications are
        # restored before the one global flowsheet solve.
        variable_state = [
            (variable, variable.fixed, value(variable, exception=False))
            for variable in self.model.component_data_objects(Var)
        ]
        constraint_state = [
            (constraint, constraint.active)
            for constraint in self.model.component_data_objects(Constraint, active=None)
        ]
        initialized = []
        temporary_specifications = []

        def temporary_fix(variable, reason: str) -> None:
            number = value(variable, exception=False)
            if number is None:
                raise OperatorError(
                    f"{variable.name}: a finite initial value is required for {reason}"
                )
            was_fixed = variable.fixed
            variable.fix(number)
            if not was_fixed:
                temporary_specifications.append(
                    {"variable": variable.name, "reason": reason}
                )

        def prepare_unit(unit) -> None:
            # Feed has no control volume.  It is a boundary condition and its
            # state must be numerically complete during forward propagation.
            if not hasattr(unit, "control_volume"):
                for variables in unit.outlet.vars.values():
                    for variable in variables.values():
                        temporary_fix(variable, "source_state_guess")
                return

            for time in unit.flowsheet().time:
                outlet_temperature = unit.control_volume.properties_out[time].temperature
                heat_duty = getattr(unit, "heat_duty", None)
                if heat_duty is not None:
                    duty = heat_duty[time]
                    if outlet_temperature.fixed:
                        # A specified outlet temperature determines duty.
                        duty.unfix()
                    elif not duty.fixed:
                        # A specified/free duty needs a temporary temperature
                        # specification for a square initialization problem.
                        temporary_fix(outlet_temperature, "outlet_temperature_guess")
                delta_p = getattr(unit, "deltaP", None)
                if delta_p is not None:
                    temporary_fix(delta_p[time], "pressure_change_guess")

        try:
            with initialization_policy() as state_initialization:
                # Stream specifications are user-facing final conditions.  A
                # fixed downstream stream value can over-constrain a forward
                # unit initializer, so release stream-owned variables during
                # the temporary DAG initialization.  ``variable_state``
                # restores their original fixed/value state below.
                for variable, _, _ in getattr(self.model, "_stream_spec_owned", []):
                    variable.unfix()
                for operator_id in initialization_order:
                    operator = self.operators[operator_id]
                    for connection in incoming[operator_id]:
                        propagate_state(arc=getattr(self.native, connection.connection_id))
                    if not operator.initialize_with_idaes:
                        continue
                    unit = operator.native
                    initialize = getattr(unit, "initialize", None)
                    if initialize is None:
                        continue
                    prepare_unit(unit)
                    kwargs = {"solver": solver_name}
                    if solver_options:
                        kwargs["optarg"] = solver_options
                    if outlvl is not None:
                        kwargs["outlvl"] = outlvl
                    initialize(**kwargs)
                    initialized.append(operator.operator_id)
        finally:
            for variable, was_fixed, old_value in variable_state:
                if was_fixed:
                    variable.fix(old_value)
                else:
                    variable.unfix()
            for constraint, was_active in constraint_state:
                constraint.activate() if was_active else constraint.deactivate()
        self._initialized = True
        return {
            "status": "initialized",
            "operators": initialized,
            "temporary_specifications": temporary_specifications,
            "skipped_state_solves": state_initialization["skipped_state_solves"],
        }

    def solve(self, *, solver: str | None = None, solver_options: dict[str, Any] | None = None, tee: bool = False):
        """Solve the assembled global equation system once.

        Initialization is intentionally separate: callers should provide a
        feasible specification set and initialise specialised unit models when
        their selected property package requires it.
        """
        if not self._built:
            self.build()
        dof = self.degrees_of_freedom()
        if dof != 0:
            raise OperatorError(f"flowsheet degrees of freedom is {dof}, expected 0 before solve")
        try:
            from idaes.core.solvers import get_solver
        except ImportError as exc:
            raise RuntimeError("IDAESFlowsheet requires idaes-pse and a configured NLP solver") from exc
        active_solver = get_solver(solver=solver, options=solver_options)
        result = active_solver.solve(self.model, tee=tee)
        self._last_result = result
        return result

    def execute(self, *, solver: str | None = None,
                solver_options: dict[str, Any] | None = None,
                initialize: bool = True, tee: bool = False) -> dict[str, Any]:
        """Build, structurally validate, initialize and solve the flowsheet."""
        if not self._built:
            self.build()
        checks = self.check_structure()
        if checks["degrees_of_freedom"] != 0:
            raise OperatorError(
                f"flowsheet degrees of freedom is {checks['degrees_of_freedom']}; "
                "fix specifications before execution"
            )
        initialization = None
        if initialize:
            # ``tee`` previously affected only the final whole-flowsheet
            # solve.  Most property-package failures occur earlier, inside a
            # unit initializer.  Use IDAES' debug initialization logger so
            # its nested solver invocation emits the IPOPT diagnostic output.
            init_outlvl = None
            if tee:
                try:
                    import idaes.logger as idaeslog
                    init_outlvl = idaeslog.DEBUG
                except ImportError:
                    pass
            initialization = self.initialize(
                solver=solver, solver_options=solver_options, outlvl=init_outlvl
            )
        solve_result = self.solve(
            solver=solver, solver_options=solver_options, tee=tee
        )
        solver_status = self._solver_status(solve_result)
        converged = (
            solver_status["status"].lower() in {"ok", "optimal"}
            and solver_status["termination_condition"].lower()
            in {"optimal", "locallyoptimal"}
        )
        return {
            # Do not label an IPOPT max-iterations/infeasible result as a
            # solved process.  Results are retained for diagnostics, but the
            # status makes convergence explicit to callers.
            "status": "solved" if converged else "not_converged",
            "checks": checks,
            "initialization": initialization,
            "solver": solver_status,
            "results": self.results(),
        }

    @staticmethod
    def _solver_status(result: Any) -> dict[str, Any]:
        return {
            "status": str(getattr(result, "solver", result).status),
            "termination_condition": str(
                getattr(getattr(result, "solver", result), "termination_condition", "unknown")
            ),
        }

    def results(self) -> dict[str, Any]:
        """Extract solved scalar state and performance values by operator."""
        if not self._built:
            raise OperatorError("build flowsheet before extracting results")
        from pyomo.environ import value
        output: dict[str, Any] = {}
        for operator_id, operator in self.operators.items():
            unit = operator.native
            data: dict[str, Any] = {"type": operator.operator_type, "ports": {}}
            for port_name in operator.port_schema():
                port = getattr(unit, port_name, None)
                if port is None:
                    continue
                port_data: dict[str, Any] = {}
                for variable_name, variable in port.vars.items():
                    values = {}
                    for index, variable_data in variable.items():
                        try:
                            values[str(index)] = value(variable_data)
                        except (TypeError, ValueError):
                            values[str(index)] = None
                    port_data[variable_name] = values
                data["ports"][port_name] = port_data
            performance = {}
            for attr in ("heat_duty", "deltaP"):
                variable = getattr(unit, attr, None)
                if variable is not None:
                    performance[attr] = {
                        str(index): value(variable_data)
                        for index, variable_data in variable.items()
                    }
            if performance:
                data["performance"] = performance
            output[operator_id] = data
        return output

    def describe(self) -> dict[str, Any]:
        return {
            "property_packages": [
                package.describe() for package in self.property_packages.values()
            ],
            "operators": [operator.describe() for operator in self.operators.values()],
            "connections": [connection.__dict__.copy() for connection in self.connections],
            "built": self._built,
            "initialized": self._initialized,
        }
