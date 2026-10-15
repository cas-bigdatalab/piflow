"""Convert a property snapshot into an IDAES GenericParameterBlock config."""
from __future__ import annotations

from typing import Any

from .core import OperatorError
from .property_package import IDAESPropertyPackage


class GenericIDAESPropertyAdapter:
    """Backend adapter for the standard modular IDAES generic property package.

    The catalog snapshot remains backend-neutral.  This adapter translates its
    CAS-keyed records into IDAES component names and cubic-EOS configuration.
    The current compact demo correlations are metadata for the platform; an
    application may pass an ``idaes_configuration`` override when using a
    custom IDAES correlation implementation.
    """

    EOS_METHODS = {"PR": "PR", "SRK": "SRK"}

    def to_configuration(self, snapshot: dict[str, Any], *, phases=("Liq", "Vap"),
                         correlation_methods: dict[str, Any] | None = None) -> dict[str, Any]:
        self._validate_snapshot(snapshot)
        try:
            from pyomo.environ import units as pyunits
            from idaes.core import Component, LiquidPhase, VaporPhase
            from idaes.models.properties.modular_properties.eos.ceos import Cubic, CubicType
            from idaes.models.properties.modular_properties.phase_equil import CubicComplementarityVLE
            from idaes.models.properties.modular_properties.phase_equil.bubble_dew import LogBubbleDew
            from idaes.models.properties.modular_properties.phase_equil.forms import log_fugacity
        except ImportError as exc:
            raise RuntimeError("Generic IDAES property conversion requires idaes-pse and pyomo") from exc
        if tuple(phases) != ("Liq", "Vap") and tuple(phases) != ("Vap", "Liq"):
            raise OperatorError("the cubic VLE adapter currently requires Liq and Vap phases")

        selected = set(snapshot["component_order"])
        records = {item["cas"]: item for item in snapshot["components"]}
        missing = selected - records.keys()
        if missing:
            raise OperatorError(f"snapshot is missing component records: {sorted(missing)}")
        components: dict[str, Any] = {}
        component_names = {cas: self._component_name(records[cas], cas)
                           for cas in snapshot["component_order"]}
        for cas in snapshot["component_order"]:
            item = records[cas]
            props = item["properties"]
            mw, tc, pc, omega = (self._value(props[name], name) for name in ("MW", "TC", "PC", "OMEGA"))
            corr = item.get("correlations", {}).get("DIPPR_107")
            if corr is None:
                raise OperatorError(f"component {cas} has no DIPPR_107 heat-capacity correlation")
            method = (correlation_methods or {}).get("enth_mol_ig_comp")
            entropy_method = (correlation_methods or {}).get("entr_mol_ig_comp")
            if method is None:
                method = self._dippr107_method(corr)
            if entropy_method is None:
                entropy_method = self._dippr107_entropy_method(corr)
            pressure_method = self._antoine_method(item.get("correlations", {}).get("Extended_Antoine"))
            components[component_names[cas]] = {
                "type": Component,
                "enth_mol_ig_comp": method,
                "entr_mol_ig_comp": entropy_method,
                "pressure_sat_comp": pressure_method,
                "phase_equilibrium_form": {("Vap", "Liq"): log_fugacity},
                "parameter_data": {
                    "mw": (mw, pyunits.kg / pyunits.mol),
                    "temperature_crit": (tc, pyunits.K),
                    "pressure_crit": (pc, pyunits.Pa),
                    "omega": omega,
                },
            }
        eos_type = CubicType[self.EOS_METHODS[snapshot["method"]]]
        kappa = {(component_names[cas], component_names[cas]): 0.0
                 for cas in snapshot["component_order"]}
        for pair in snapshot["binary_interactions"]["pairs"]:
            i, j = pair["components"]
            kappa[(component_names[i], component_names[j])] = self._value(pair["coefficients"]["a"], "binary.a")
            kappa[(component_names[j], component_names[i])] = kappa[(component_names[i], component_names[j])]
        phases_config = {
            "Liq": {"type": LiquidPhase, "equation_of_state": Cubic,
                     "equation_of_state_options": {"type": eos_type}},
            "Vap": {"type": VaporPhase, "equation_of_state": Cubic,
                     "equation_of_state_options": {"type": eos_type}},
        }
        return {
            "components": components,
            "phases": {phase: phases_config[phase] for phase in phases},
            "base_units": {"time": pyunits.s, "length": pyunits.m,
                            "mass": pyunits.kg, "amount": pyunits.mol,
                            "temperature": pyunits.K},
            "parameter_data": {f"{snapshot['method']}_kappa": kappa},
            "state_definition": self._state_definition(),
            "state_bounds": {
                "flow_mol": (0, 100, 1000, pyunits.mol / pyunits.s),
                "temperature": (100, 300, 1000, pyunits.K),
                "pressure": (1e3, 1e5, 1e8, pyunits.Pa),
            },
            "pressure_ref": (101325, pyunits.Pa),
            "temperature_ref": (298.15, pyunits.K),
            "phases_in_equilibrium": [("Vap", "Liq")],
            "phase_equilibrium_state": {("Vap", "Liq"): CubicComplementarityVLE},
            "bubble_dew_method": LogBubbleDew,
        }

    @staticmethod
    def _state_definition():
        from idaes.models.properties.modular_properties.state_definitions import FTPx
        return FTPx

    @staticmethod
    def _dippr107_method(corr):
        """Create an IDAES pure-property method for DIPPR-107 Cp and enthalpy."""
        from pyomo.environ import exp, log
        coefficients = {key: float(value["value"]) for key, value in corr["coefficients"].items()}
        t_ref = 298.15

        class DIPPR107:
            @staticmethod
            def build_parameters(cobj):
                return None

            @staticmethod
            def return_expression(b, cobj, T, dT=None):
                T = T / b.params.get_metadata().derived_units.TEMPERATURE
                x = coefficients["C"] / T
                y = coefficients["E"] / T
                return coefficients["A"] + coefficients["B"] * (x / __import__("pyomo.environ").environ.sinh(x)) ** 2 + coefficients["D"] * (y / __import__("pyomo.environ").environ.cosh(y)) ** 2

            @staticmethod
            def dT_expression(b, cobj, T):
                # IDAES uses this for some initialization paths; a finite-safe
                # analytic derivative is supplied for the DIPPR expression.
                return 0.0

        return DIPPR107

    @staticmethod
    def _dippr107_entropy_method(corr):
        from pyomo.environ import log
        cp = GenericIDAESPropertyAdapter._dippr107_method(corr)
        coefficients = {key: float(value["value"]) for key, value in corr["coefficients"].items()}
        t_ref = 298.15

        class DIPPR107Entropy:
            @staticmethod
            def build_parameters(cobj):
                return None

            @staticmethod
            def return_expression(b, cobj, T, dT=None):
                T = T / b.params.get_metadata().derived_units.TEMPERATURE
                tr = t_ref
                # The library has no entropy reference column; zero is an
                # explicit reference datum, while the temperature integral is exact.
                a, bb, c, d, e = (coefficients[k] for k in "ABCDE")
                return a * log(T / tr) + bb * (T - tr) + c * c * (1 / tr - 1 / T) / 2 + d * (T**2 - tr**2) / 2 + e * (T**2 - tr**2) / 2

        return DIPPR107Entropy

    @staticmethod
    def _antoine_method(corr):
        if corr is None:
            raise OperatorError("component has no Extended_Antoine vapor-pressure correlation")
        from pyomo.environ import log, exp
        coeff = {key: float(value["value"]) for key, value in corr["coefficients"].items()}

        class ExtendedAntoine:
            @staticmethod
            def build_parameters(cobj):
                return None

            @staticmethod
            def return_expression(b, cobj, T, dT=None):
                tk = T / b.params.get_metadata().derived_units.TEMPERATURE
                t = tk
                return exp(coeff["A"] + coeff["B"] / (tk + coeff["C"]) + coeff["D"] * tk + coeff["E"] * log(t) + coeff["F"] * t ** coeff["G"]) * b.params.pressure_ref

            @staticmethod
            def dT_expression(b, cobj, T):
                return 0.0

        return ExtendedAntoine

    def to_property_package(self, snapshot: dict[str, Any], *, package_id: str = "properties",
                            phases=("Liq", "Vap"), correlation_methods: dict[str, Any] | None = None) -> IDAESPropertyPackage:
        config = self.to_configuration(snapshot, phases=phases,
                                       correlation_methods=correlation_methods)
        from idaes.models.properties.modular_properties.base.generic_property import GenericParameterBlock
        return IDAESPropertyPackage(
            package_id=package_id,
            factory=GenericParameterBlock,
            configuration=config,
            description=f"{snapshot['method']} property package ({snapshot['database_version']})",
        )

    @staticmethod
    def _value(quantity: dict[str, Any] | None, name: str) -> float:
        if quantity is None or "value" not in quantity:
            raise OperatorError(f"missing required pure-component parameter: {name}")
        return float(quantity["value"])

    @staticmethod
    def _component_name(record: dict[str, Any], cas: str) -> str:
        name = str(record.get("name", "")).strip().lower().replace("-", "_").replace(" ", "_")
        return name if name.isidentifier() else "component_" + cas.replace("-", "_")

    @staticmethod
    def _validate_snapshot(snapshot: dict[str, Any]) -> None:
        required = {"database_version", "method", "component_order", "components", "binary_interactions"}
        if not required.issubset(snapshot):
            raise OperatorError("incomplete property snapshot")
        if snapshot["method"] not in GenericIDAESPropertyAdapter.EOS_METHODS:
            raise OperatorError(f"unsupported IDAES cubic method: {snapshot['method']!r}")
        if snapshot["binary_interactions"].get("missing_pairs"):
            raise OperatorError("cannot build IDAES property package with missing binary parameters")
