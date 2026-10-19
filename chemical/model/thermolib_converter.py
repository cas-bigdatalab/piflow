"""Convert platform property snapshots into immutable ThermoLib JSON."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from .core import OperatorError
from .thermolib_manifest import ThermoLibManifest


class ThermoLibConverter:
    def __init__(self, manifest: ThermoLibManifest):
        self.manifest = manifest

    def to_native(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        method = snapshot.get("method")
        if method not in self.manifest.methods():
            raise OperatorError(f"ThermoLib method is not enabled: {method!r}")
        order = list(snapshot.get("component_order", []))
        records = {item.get("cas"): item for item in snapshot.get("components", [])}
        if set(order) != set(records) or not order:
            raise OperatorError("property snapshot component order is incomplete")
        native: dict[str, Any] = {
            "num_c": len(order), "thermo_method": method,
            "comp_name": [self._backend_name(records[cas], cas) for cas in order],
            "tc": [], "pc": [], "omega": [], "kij": self._kij(snapshot, order),
            "ideal_gas_enthalpy": {}, "sat_pressure": {},
        }
        for cas in order:
            item = records[cas]
            props = item.get("properties", {})
            native["tc"].append(self._number(props.get("TC"), "TC", cas))
            # The platform catalog stores critical pressure in Pa, while the
            # ThermoLib native property.json contract uses kPa (the demo
            # bundle writes values such as 4599.2 for methane).  Keep the
            # native representation aligned with that ABI; the IDAES adapter
            # converts it back to Pa when constructing parameter_data.
            native["pc"].append(self._number(props.get("PC"), "PC", cas) / 1000.0)
            native["omega"].append(self._number(props.get("OMEGA"), "OMEGA", cas))
            corr = item.get("correlations", {})
            enthalpy = self._correlation(corr.get("DIPPR_107"), "DIPPR_107", cas)
            # ThermoLib's native DIPPR-107 schema requires the reference
            # formation enthalpy separately from the five heat-capacity
            # coefficients.  Omitting H0 does not raise at the ASL boundary;
            # the native functions evaluate to NaN instead.
            enthalpy["H0"] = self._number(props.get("DHFORM"), "DHFORM", cas)
            native["ideal_gas_enthalpy"][self._backend_name(item, cas)] = enthalpy
            native["sat_pressure"][self._backend_name(item, cas)] = self._correlation(corr.get("Extended_Antoine"), "Extended Antoine", cas)
        native["configuration_sha256"] = self.configuration_fingerprint(native)
        self.manifest.bind(native)
        return native

    @staticmethod
    def _backend_name(record: dict[str, Any], cas: str) -> str:
        name = str(record.get("name", cas)).strip().lower().replace("-", "_").replace(" ", "_")
        return name if name.isidentifier() else "component_" + cas.replace("-", "_")

    @staticmethod
    def _number(value: Any, field: str, cas: str) -> float:
        if not isinstance(value, dict) or "value" not in value:
            raise OperatorError(f"component {cas} is missing {field}")
        return float(value["value"])

    @classmethod
    def _correlation(cls, value: Any, method: str, cas: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise OperatorError(f"component {cas} is missing {method} correlation")
        coefficients = value.get("coefficients", {})
        return {"Method": method, "coef": [cls._number(coefficients[k], k, cas) for k in sorted(coefficients)]}

    @classmethod
    def _kij(cls, snapshot: dict[str, Any], order: list[str]) -> list[list[float]]:
        matrix = [[0.0 for _ in order] for _ in order]
        index = {cas: i for i, cas in enumerate(order)}
        for pair in snapshot.get("binary_interactions", {}).get("pairs", []):
            a, b = pair["components"]
            value = cls._number(pair.get("coefficients", {}).get("a"), "binary.a", f"{a}/{b}")
            matrix[index[a]][index[b]] = matrix[index[b]][index[a]] = value
        return matrix

    @staticmethod
    def configuration_fingerprint(native: dict[str, Any]) -> str:
        payload = {key: value for key, value in native.items() if key not in {"external_functions", "configuration_sha256"}}
        return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def write(self, native: dict[str, Any], root: str | Path) -> Path:
        digest = native["configuration_sha256"]
        path = Path(root) / "results" / "runtime" / "properties" / digest / "property.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(deepcopy(native), sort_keys=True, indent=2), encoding="utf-8")
        return path
