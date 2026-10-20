"""Pyomo ExternalFunction bridge for the ThermoLib ASL ABI."""
from __future__ import annotations

from typing import Any

from .core import OperatorError


class ThermoLibFunctions:
    """Bind only functions declared by a validated ThermoLib manifest."""

    def __init__(self, manifest: dict[str, Any], library: str, components: list[str], phases: list[str]):
        try:
            from pyomo.environ import ExternalFunction, units as u
        except ImportError as exc:
            raise RuntimeError("ThermoLib binding requires pyomo") from exc
        if manifest.get("abi") != "thermolib-asl-v2":
            raise OperatorError("unsupported ThermoLib ABI")
        self.ExternalFunction, self.units = ExternalFunction, u
        self.manifest, self.library = manifest, library
        self.components, self.phases = components, phases
        self.entries = manifest.get("functions", {})
        required = {"fugacity_coefficient", "enthalpy_molar", "entropy_molar", "density_molar", "pressure_sat", "pressure_sat_dT"}
        missing = required - set(self.entries)
        if missing:
            raise OperatorError(f"ThermoLib manifest is missing functions: {sorted(missing)}")

    @classmethod
    def from_runtime(cls, components: list[str], phases: list[str], runtime=None):
        from .thermolib_manifest import ThermoLibManifest
        from .thermolib_runtime import ThermoLibRuntime
        active_runtime = runtime or ThermoLibRuntime()
        manifest = ThermoLibManifest(active_runtime.function_catalog_path())
        method = manifest.methods()[0]
        return cls(manifest.data["methods"][method], str(active_runtime.library_path()), components, phases)

    def _function(self, state, role):
        name = f"thermolib_{role}"
        existing = state.component(name)
        if existing is not None:
            return existing
        entry = self.entries[role]
        units = self.manifest.get("argument_units", {})
        unit_map = {
            "K": self.units.K,
            "Pa": self.units.Pa,
            "Pa/K": self.units.Pa / self.units.K,
            "J/mol": self.units.J / self.units.mol,
            "J/(mol*K)": self.units.J / self.units.mol / self.units.K,
            "mol/m**3": self.units.mol / self.units.m**3,
            "1": self.units.dimensionless,
            "dimensionless": self.units.dimensionless,
        }
        arg_units = []
        for argument in entry.get("arguments", []):
            if argument in ("component", "phase"):
                arg_units.append(None)
            elif argument == "composition":
                arg_units.extend([unit_map.get(units.get(argument, "1"), self.units.dimensionless)] * len(self.components))
            else:
                arg_units.append(unit_map.get(units.get(argument, "1")))
        function = self.ExternalFunction(library=self.library, function=entry["symbol"],
                                          units=unit_map.get(entry.get("return_unit", "1")),
                                          arg_units=arg_units)
        state.add_component(name, function)
        return function

    def call(self, state, role, phase, temperature, pressure=None, composition=None, component=None):
        entry = self.entries[role]
        units = self.manifest.get("argument_units", {})
        unit_map = {
            "K": self.units.K,
            "Pa": self.units.Pa,
            "Pa/K": self.units.Pa / self.units.K,
            "J/mol": self.units.J / self.units.mol,
            "J/(mol*K)": self.units.J / self.units.mol / self.units.K,
            "mol/m**3": self.units.mol / self.units.m**3,
            "1": self.units.dimensionless,
            "dimensionless": self.units.dimensionless,
        }
        args = []
        for argument in entry.get("arguments", []):
            if argument == "component":
                args.append(str(self.components.index(component)))
            elif argument == "phase":
                args.append(phase)
            elif argument == "composition":
                args.extend(composition or [])
            elif argument == "temperature":
                args.append(self.units.convert(temperature,
                                               to_units=unit_map[units[argument]]))
            elif argument == "pressure":
                args.append(self.units.convert(pressure,
                                               to_units=unit_map[units[argument]]))
        return self._function(state, role)(*args)
