"""ThermoLib-backed IDAES property-package construction."""
from __future__ import annotations

from typing import Any

from .core import OperatorError
from .property_package import IDAESPropertyPackage
from .thermolib_converter import ThermoLibConverter
from .thermolib_functions import ThermoLibFunctions
from .thermolib_manifest import ThermoLibManifest
from .thermolib_runtime import ThermoLibRuntime


class ThermoLibPropertyAdapter:
    """Build an IDAES package whose property expressions call ThermoLib."""

    EOS_METHODS = {"PR", "SRK"}

    def __init__(self, runtime: ThermoLibRuntime | None = None,
                 manifest: ThermoLibManifest | None = None):
        self.runtime = runtime or ThermoLibRuntime()
        self.manifest = manifest or ThermoLibManifest(self.runtime.function_catalog_path())

    def to_native(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        return ThermoLibConverter(self.manifest).to_native(snapshot)

    def to_property_package(self, snapshot: dict[str, Any], *, package_id: str = "properties") -> IDAESPropertyPackage:
        self._validate_snapshot(snapshot)
        native = self.to_native(snapshot)
        self.runtime.configure_solver()
        property_file = ThermoLibConverter(self.manifest).write(native, self.runtime.root)
        self.runtime.bind_property_file(property_file)
        return IDAESPropertyPackage(
            package_id=package_id,
            factory=self._generic_parameter_block(),
            configuration=self._to_idaes_configuration(snapshot, native),
            description=f"ThermoLib {snapshot['method']} property package ({snapshot['database_version']})",
            backend="thermolib",
            runtime_metadata={"method": snapshot["method"], "property_file": str(property_file),
                              "function_catalog": str(self.manifest.path)},
        )

    @staticmethod
    def _generic_parameter_block():
        try:
            from .idaes_initialization import ThermoLibPropertyParameterBlock
            return ThermoLibPropertyParameterBlock
        except ImportError:
            # The custom block only avoids duplicate feasibility solves during
            # initialization.  It must never prevent a valid ThermoLib/IDAES
            # model from being built when the optional helper is unavailable.
            try:
                from idaes.models.properties.modular_properties.base.generic_property import GenericParameterBlock
            except ImportError as exc:
                raise RuntimeError("ThermoLib IDAES integration requires idaes-pse and pyomo") from exc
            return GenericParameterBlock

    def _to_idaes_configuration(self, snapshot, native):
        try:
            from pyomo.environ import units as u, log
            from idaes.core import Component, LiquidPhase, VaporPhase
            from idaes.models.properties.modular_properties.state_definitions import FTPx
            from idaes.models.properties.modular_properties.eos.eos_base import EoSBase
            from idaes.models.properties.modular_properties.phase_equil import SmoothVLE
            from idaes.models.properties.modular_properties.phase_equil.bubble_dew import LogBubbleDew
            from idaes.models.properties.modular_properties.phase_equil.forms import log_fugacity
        except ImportError as exc:
            raise RuntimeError("ThermoLib IDAES integration requires idaes-pse and pyomo") from exc
        names = [self._backend_name(item, item["cas"]) for item in snapshot["components"]]
        manifest = self.manifest.data["methods"][snapshot["method"]]
        library = str(self.runtime.library_path())

        class PurePsat:
            @staticmethod
            def build_parameters(component):
                return None

            @staticmethod
            def return_expression(state, component, temperature, dT=False):
                role = "pressure_sat_dT" if dT else "pressure_sat"
                return ThermoLibFunctions(manifest, library, names, ["liquid", "vapor"]).call(
                    state, role, "pure", temperature, component=component.local_name)

        class ThermoLibEOS(EoSBase):
            @staticmethod
            def _is_liquid(state, phase):
                if isinstance(phase, str):
                    phase = state.params.get_phase(phase)
                return phase.is_liquid_phase()

            @staticmethod
            def build_parameters(parameters):
                return None

            @staticmethod
            def common(state, phase):
                functions = ThermoLibFunctions(manifest, library, names, ["liquid", "vapor"])
                # Register every function used by the IDAES state block before
                # initialization.  This mirrors the demo adapter and avoids
                # late ExternalFunction construction while bubble/dew
                # expressions are being evaluated.
                for role in ("fugacity_coefficient", "enthalpy_molar",
                             "entropy_molar", "density_molar"):
                    functions._function(state, role)

            @staticmethod
            def phi(state, phase, component, temperature, composition):
                kind = "liquid" if ThermoLibEOS._is_liquid(state, phase) else "vapor"
                return ThermoLibFunctions(manifest, library, names, ["liquid", "vapor"]).call(
                    state, "fugacity_coefficient", kind, temperature, pressure=state.pressure,
                    composition=composition, component=component)

            @staticmethod
            def enth_mol_phase(state, phase):
                kind = "liquid" if ThermoLibEOS._is_liquid(state, phase) else "vapor"
                return ThermoLibFunctions(manifest, library, names, ["liquid", "vapor"]).call(
                    state, "enthalpy_molar", kind, state.temperature, pressure=state.pressure,
                    composition=[state.mole_frac_phase_comp[phase, j] for j in names])

            @staticmethod
            def entr_mol_phase(state, phase):
                kind = "liquid" if ThermoLibEOS._is_liquid(state, phase) else "vapor"
                return ThermoLibFunctions(manifest, library, names, ["liquid", "vapor"]).call(
                    state, "entropy_molar", kind, state.temperature, pressure=state.pressure,
                    composition=[state.mole_frac_phase_comp[phase, j] for j in names])

            @staticmethod
            def dens_mol_phase(state, phase):
                kind = "liquid" if ThermoLibEOS._is_liquid(state, phase) else "vapor"
                return ThermoLibFunctions(manifest, library, names, ["liquid", "vapor"]).call(
                    state, "density_molar", kind, state.temperature, pressure=state.pressure,
                    composition=[state.mole_frac_phase_comp[phase, j] for j in names])

            @staticmethod
            def fug_coeff_phase_comp(state, phase, component):
                return ThermoLibEOS.phi(state, phase, component, state.temperature,
                                        [state.mole_frac_phase_comp[phase, j] for j in names])

            @staticmethod
            def fug_phase_comp(state, phase, component):
                return state.mole_frac_phase_comp[phase, component] * state.pressure * ThermoLibEOS.fug_coeff_phase_comp(state, phase, component)

            @staticmethod
            def log_fug_phase_comp_eq(state, phase, component, phase_pair):
                composition = [state.mole_frac_phase_comp[phase, j] for j in names]
                phi = ThermoLibEOS.phi(
                    state, phase, component, state._teq[phase_pair], composition
                )
                return (log(state.mole_frac_phase_comp[phase, component])
                        + log(state.pressure / state.params.pressure_ref) + log(phi))

            @staticmethod
            def _bubble_dew_log_fugacity(state, phase, component, phase_pair, bubble):
                """Return the log-fugacity expression used by IDAES bubble/dew equations."""
                liquid = state.params.get_phase(phase).is_liquid_phase()
                use_feed = liquid if bubble else not liquid
                trial = state._mole_frac_tbub if bubble else state._mole_frac_tdew
                composition = ([state.mole_frac_comp[j] for j in names]
                               if use_feed else [trial[phase_pair, j] for j in names])
                temperature = (state.temperature_bubble if bubble else state.temperature_dew)[phase_pair]
                phi = ThermoLibEOS.phi(state, phase, component, temperature, composition)
                fraction = composition[names.index(component)]
                return (log(fraction) + log(state.pressure / state.params.pressure_ref)
                        + log(phi))

            @staticmethod
            def log_fug_phase_comp_Tbub(state, phase, component, phase_pair):
                return ThermoLibEOS._bubble_dew_log_fugacity(
                    state, phase, component, phase_pair, bubble=True
                )

            @staticmethod
            def log_fug_phase_comp_Tdew(state, phase, component, phase_pair):
                return ThermoLibEOS._bubble_dew_log_fugacity(
                    state, phase, component, phase_pair, bubble=False
                )

        component_config = {}
        for item, name, tc, pc, omega in zip(snapshot["components"], names, native["tc"], native["pc"], native["omega"]):
            component_config[name] = {"type": Component, "pressure_sat_comp": PurePsat,
                                      "phase_equilibrium_form": {("Vap", "Liq"): log_fugacity},
                                      "parameter_data": {
                "mw": (float(item["properties"]["MW"]["value"]), u.kg / u.mol),
                "temperature_crit": (tc, u.K), "pressure_crit": (pc * 1000.0, u.Pa), "omega": omega}}
        return {"components": component_config,
                "phases": {"Liq": {"type": LiquidPhase, "equation_of_state": ThermoLibEOS},
                           "Vap": {"type": VaporPhase, "equation_of_state": ThermoLibEOS}},
                "base_units": {"time": u.s, "length": u.m, "mass": u.kg, "amount": u.mol, "temperature": u.K},
                "state_definition": FTPx,
                "state_bounds": {"flow_mol": (None, 100, None),
                                 "temperature": (None, 115, None),
                                 "pressure": (None, 101325, None)},
                "pressure_ref": (101325, u.Pa), "temperature_ref": (298.15, u.K),
                "phases_in_equilibrium": [("Vap", "Liq")], "phase_equilibrium_state": {("Vap", "Liq"): SmoothVLE},
                "bubble_dew_method": LogBubbleDew}

    @staticmethod
    def _backend_name(record, cas):
        name = str(record.get("name", cas)).strip().lower().replace("-", "_").replace(" ", "_")
        return name if name.isidentifier() else "component_" + cas.replace("-", "_")

    @staticmethod
    def _validate_snapshot(snapshot):
        required = {"database_version", "method", "component_order", "components", "binary_interactions"}
        if not required.issubset(snapshot):
            raise OperatorError("incomplete property snapshot")
        if snapshot["method"] not in ThermoLibPropertyAdapter.EOS_METHODS:
            raise OperatorError(f"unsupported ThermoLib method: {snapshot['method']!r}")
        if snapshot["binary_interactions"].get("missing_pairs"):
            raise OperatorError("cannot build ThermoLib property package with missing binary parameters")
