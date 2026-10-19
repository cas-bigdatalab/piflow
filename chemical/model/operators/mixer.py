"""IDAES mixer operator with numbered inlet ports."""
from ..core import PortDirection, StreamPort
from ..operator_base import IDAESOperator
from ..registry import register_operator


@register_operator
class Mixer(IDAESOperator):
    operator_type, native_class_name = "Mixer", "Mixer"
    _option_defaults = {"dynamic": False, "has_holdup": False, "num_inlets": 2,
                        "inlet_list": None, "momentum_mixing_type": "MomentumMixingType.minimize",
                        "energy_mixing_type": "MixingType.extensive",
                        "property_package_args": {}}
    _spec_targets = {"temperature": ("outlet.temperature", "K"), "pressure": ("outlet.pressure", "Pa")}

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        n = int(self.model_options["num_inlets"])
        if n < 2:
            raise ValueError("Mixer num_inlets must be at least 2")
        self.model_options["inlet_list"] = [f"inlet_{i}" for i in range(1, n + 1)]

    def port_schema(self):
        ports = {f"inlet_{i}": StreamPort(f"inlet_{i}", PortDirection.INPUT)
                 for i in range(1, int(self.model_options["num_inlets"]) + 1)}
        ports["outlet"] = StreamPort("outlet", PortDirection.OUTPUT)
        return ports

    def resolve_specification_target(self, target):
        if target == "outlet.temperature":
            return [(self.native.mixed_state[t].temperature, None)
                    for t in self.native.flowsheet().time]
        if target == "outlet.pressure":
            return [(self.native.mixed_state[t].pressure, None)
                    for t in self.native.flowsheet().time]
        return super().resolve_specification_target(target)
