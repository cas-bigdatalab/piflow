"""IDAES Feed-backed source operator."""
from ..core import PortDirection, StreamPort
from ..operator_base import IDAESOperator
from ..registry import register_operator

@register_operator
class Source(IDAESOperator):
    operator_type, native_class_name = "Source", "Feed"
    _port_schema = {"outlet": StreamPort("outlet", PortDirection.OUTPUT)}
    _option_defaults = {"dynamic": False, "has_holdup": False, "property_package_args": {}}
    # Source is a boundary condition.  Its outlet state is fixed by the
    # flowsheet specifications and is propagated into the first downstream
    # control volume.  Calling Feed.initialize() here launches an additional
    # standalone property-state solve (``fs.source.properties``), which is
    # unnecessary and can fail before the downstream initialization has a
    # chance to establish a feasible phase state.
    initialize_with_idaes = False
    _spec_targets = {"flow_mol": ("outlet.flow_mol", "mol/s"), "temperature": ("outlet.temperature", "K"), "pressure": ("outlet.pressure", "Pa"), "composition": ("outlet.mole_frac", "1")}

    def resolve_specification_target(self, target):
        """Resolve Feed outlet state variables.

        IDAES ``Feed`` is not a control-volume unit: unlike ``Heater`` and
        most other unit models it has no ``control_volume.properties_out``.
        Its state is exposed directly on the ``outlet`` port.
        """
        if target == "outlet.temperature":
            return [
                (self.native.outlet.temperature[t], None)
                for t in self.native.flowsheet().time
            ]
        if target == "outlet.pressure":
            return [
                (self.native.outlet.pressure[t], None)
                for t in self.native.flowsheet().time
            ]
        return super().resolve_specification_target(target)

    def add_custom_constraints(self):
        """Match the demo Source contract when composition is only partly fixed."""
        from pyomo.environ import Constraint

        self.native.composition_normalization = Constraint(
            self.native.flowsheet().time,
            rule=lambda block, time: sum(
                block.outlet.mole_frac_comp[time, component]
                for component in block.config.property_package.component_list
            ) == 1,
        )

    def _refresh_composition_normalization(self):
        from pyomo.environ import value

        for time in self.native.flowsheet().time:
            fractions = [
                self.native.outlet.mole_frac_comp[time, component]
                for component in self.native.config.property_package.component_list
            ]
            fixed = [variable for variable in fractions if variable.fixed]
            if any((value(variable, exception=False) is None or value(variable) < 0 or value(variable) > 1)
                   for variable in fixed):
                raise ValueError("Source fixed composition must be in [0, 1]")
            if len(fixed) == len(fractions):
                if abs(sum(value(variable) for variable in fixed) - 1) > 1e-8:
                    raise ValueError("Source fixed composition must sum to 1")
                self.native.composition_normalization[time].deactivate()
            else:
                self.native.composition_normalization[time].activate()

    def apply_specifications(self):
        super().apply_specifications()
        self._refresh_composition_normalization()
