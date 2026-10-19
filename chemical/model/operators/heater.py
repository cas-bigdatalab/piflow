"""IDAES Heater-backed heating operator."""
from ..core import PortDirection, StreamPort
from ..operator_base import IDAESOperator
from ..registry import register_operator

@register_operator
class Heater(IDAESOperator):
    # idaes.models.unit_models.Heater
    operator_type, native_class_name = "Heater", "Heater"
    _port_schema = {"inlet": StreamPort("inlet", PortDirection.INPUT), "outlet": StreamPort("outlet", PortDirection.OUTPUT)}
    _option_defaults = {"dynamic": False, "has_holdup": False, "material_balance_type": "MaterialBalanceType.useDefault",
                        "energy_balance_type": "EnergyBalanceType.useDefault", "momentum_balance_type": "MomentumBalanceType.pressureTotal",
                        "has_phase_equilibrium": True, "has_pressure_change": False, "property_package_args": {}}
    _spec_targets = {"temperature": ("outlet.temperature", "K"), "heat_duty": ("heat_duty", "W"), "delta_pressure": ("delta_pressure", "Pa")}
