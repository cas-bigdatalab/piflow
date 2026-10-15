"""IDAES Feed-backed source operator."""
from ..core import PortDirection, StreamPort
from ..operator_base import IDAESOperator
from ..registry import register_operator

@register_operator
class Source(IDAESOperator):
    operator_type, native_class_name = "Source", "Feed"
    initialize_with_idaes = False
    _port_schema = {"outlet": StreamPort("outlet", PortDirection.OUTPUT)}
    _option_defaults = {"dynamic": False, "has_holdup": False, "property_package_args": {}}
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
