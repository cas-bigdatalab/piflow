"""IDAES pressure changer operators for valves and liquid pumps."""
from ..core import PortDirection, StreamPort
from ..operator_base import IDAESOperator
from ..registry import register_operator


class _PressureChanger(IDAESOperator):
    _port_schema = {"inlet": StreamPort("inlet", PortDirection.INPUT),
                    "outlet": StreamPort("outlet", PortDirection.OUTPUT)}
    _option_defaults = {"dynamic": False, "has_holdup": False, "compressor": False,
                        "thermodynamic_assumption": "ThermodynamicAssumption.adiabatic",
                        "property_package_args": {}}
    _spec_targets = {"pressure": ("outlet.pressure", "Pa"),
                     "delta_pressure": ("delta_pressure", "Pa"),
                     "pressure_ratio": ("pressure_ratio", "1")}

    def resolve_specification_target(self, target):
        result = []
        for time in self.native.flowsheet().time:
            if target == "outlet.pressure":
                result.append((self.native.control_volume.properties_out[time].pressure, None))
            elif target == "delta_pressure":
                result.append((self.native.deltaP[time], None))
            elif target == "pressure_ratio":
                result.append((self.native.ratioP[time], None))
            elif target == "efficiency":
                result.append((self.native.efficiency_pump[time], None))
            elif target == "work":
                result.append((self.native.work_mechanical[time], None))
            else:
                return super().resolve_specification_target(target)
        return result


@register_operator
class Valve(_PressureChanger):
    operator_type, native_class_name = "Valve", "PressureChanger"
    _option_defaults = {**_PressureChanger._option_defaults,
                        "compressor": False,
                        "thermodynamic_assumption": "ThermodynamicAssumption.adiabatic"}


@register_operator
class Pump(_PressureChanger):
    operator_type, native_class_name = "Pump", "PressureChanger"
    _option_defaults = {**_PressureChanger._option_defaults,
                        "compressor": True,
                        "thermodynamic_assumption": "ThermodynamicAssumption.pump"}
    _spec_targets = {**_PressureChanger._spec_targets,
                     "efficiency": ("efficiency", "1"), "work": ("work", "W")}
