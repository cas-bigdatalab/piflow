"""ThermoLib method and function-catalog validation."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from .core import OperatorError


SUPPORTED_FRONTEND_METHODS = ("PR", "SRK")


class ThermoLibManifest:
    def __init__(self, catalog_path: str | Path | None = None):
        default_path = (Path(__file__).resolve().parents[1] / "thermolib_runtime"
                        / "assets" / "properties" / "function_catalog.json")
        self.path = Path(catalog_path or default_path)
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OperatorError(f"cannot load ThermoLib function catalog: {self.path}") from exc
        if self.data.get("schema_version") != 1 or self.data.get("abi") != "thermolib-asl-v2":
            raise OperatorError("unsupported ThermoLib function catalog")

    def methods(self, *, frontend_only: bool = True) -> list[str]:
        values = list(self.data.get("methods", {}))
        return [value for value in values if value in SUPPORTED_FRONTEND_METHODS] if frontend_only else values

    def bind(self, native: dict[str, Any]) -> dict[str, Any]:
        method = native.get("thermo_method")
        if method not in self.data.get("methods", {}):
            raise OperatorError(f"ThermoLib does not provide method: {method!r}")
        if method not in SUPPORTED_FRONTEND_METHODS:
            raise OperatorError(f"method {method!r} is not enabled by the current frontend contract")
        manifest = deepcopy(self.data["methods"][method])
        manifest["configuration_sha256"] = native.get("configuration_sha256")
        native["external_functions"] = manifest
        return native
