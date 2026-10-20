"""IDAES total-flow splitter operator with numbered outlet ports."""
from ..core import PortDirection, StreamPort
from ..operator_base import IDAESOperator
from ..registry import register_operator


@register_operator
class Splitter(IDAESOperator):
    operator_type, native_class_name = "Splitter", "Separator"
    _option_defaults = {"dynamic": False, "has_holdup": False, "num_outlets": 2,
                        "outlet_list": None, "ideal_separation": False,
                        "split_basis": "SplittingType.totalFlow",
                        "energy_split_basis": "EnergySplittingType.equal_temperature",
                        "momentum_balance_type": "MomentumBalanceType.pressureTotal",
                        "property_package_args": {}}
    _spec_targets = {"split_fraction_outlet_1": ("split_fraction_outlet_1", "1"),
                     "split_fraction_outlet_2": ("split_fraction_outlet_2", "1")}

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        n = int(self.model_options["num_outlets"])
        if n < 2:
            raise ValueError("Splitter num_outlets must be at least 2")
        self.model_options["outlet_list"] = [f"outlet_{i}" for i in range(1, n + 1)]
        self._spec_targets = {
            f"split_fraction_outlet_{i}":
            (f"split_fraction_outlet_{i}", "1")
            for i in range(1, n + 1)
        }

    def port_schema(self):
        ports = {"inlet": StreamPort("inlet", PortDirection.INPUT)}
        ports.update({f"outlet_{i}": StreamPort(f"outlet_{i}", PortDirection.OUTPUT)
                      for i in range(1, int(self.model_options["num_outlets"]) + 1)})
        return ports

    def resolve_specification_target(self, target):
        if target.startswith("split_fraction_"):
            outlet = target.removeprefix("split_fraction_")
            return [(self.native.split_fraction[t, outlet], None)
                    for t in self.native.flowsheet().time]
        return super().resolve_specification_target(target)
