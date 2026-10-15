"""IDAES Flash-backed vapor/liquid separation operator."""
from ..core import PortDirection, StreamPort
from ..operator_base import IDAESOperator
from ..registry import register_operator

@register_operator
class Flash(IDAESOperator):
    operator_type, native_class_name = "Flash", "Flash"
    _port_schema = {"inlet": StreamPort("inlet", PortDirection.INPUT), "vap_outlet": StreamPort("vap_outlet", PortDirection.OUTPUT), "liq_outlet": StreamPort("liq_outlet", PortDirection.OUTPUT)}
    _option_defaults = {"dynamic": False, "has_holdup": False, "material_balance_type": "MaterialBalanceType.useDefault", "energy_balance_type": "EnergyBalanceType.useDefault", "momentum_balance_type": "MomentumBalanceType.pressureTotal", "energy_split_basis": "EnergySplittingType.equal_temperature", "ideal_separation": True, "has_heat_transfer": True, "has_pressure_change": True, "property_package_args": {}}
    _spec_targets = {"temperature": ("outlet.temperature", "K"), "heat_duty": ("heat_duty", "W"), "delta_pressure": ("delta_pressure", "Pa")}
    def resolve_specification_target(self, target):
        if target == "outlet.temperature": return [(self.native.mixed_state[t].temperature, None) for t in self.native.flowsheet().time]
        return super().resolve_specification_target(target)
