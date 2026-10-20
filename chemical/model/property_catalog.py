"""Read-only catalog for pure-component and binary interaction data."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from .core import OperatorError


def _quantity(column: dict[str, Any], row: int) -> dict[str, Any] | None:
    value = column["value"][row]
    return None if value is None else {"value": value, "unit": column["unit"]}


class PropertyCatalog:
    """Query the versioned JSON property tables without importing IDAES."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.metadata = self._load("metadata.json")
        self.pure = self._load("pure.json")
        self.binary_data = self._load("binary.json")
        for name, data in (("metadata", self.metadata), ("pure", self.pure), ("binary", self.binary_data)):
            if data.get("schema_version") != 2:
                raise OperatorError(f"{name} property data must use schema_version=2")
        components = self.pure.get("components", [])
        self._components = {item["cas"]: i for i, item in enumerate(components)}
        if len(self._components) != len(components):
            raise OperatorError("property catalog contains duplicate CAS identifiers")
        self._correlations = {
            model: {cas: i for i, cas in enumerate(table["cas"])}
            for model, table in self.pure.get("correlations", {}).items()
        }
        self._pairs = {
            method: {tuple(pair): i for i, pair in enumerate(table["pairs"])}
            for method, table in self.binary_data.get("methods", {}).items()
        }

    @classmethod
    def bundled(cls) -> "PropertyCatalog":
        return cls(Path(__file__).resolve().parents[1] / "data" / "properties")

    def _load(self, filename: str) -> dict[str, Any]:
        try:
            return json.loads((self.root / filename).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OperatorError(f"cannot load property catalog file {filename!r}") from exc

    @property
    def version(self) -> str:
        return str(self.metadata["version"])

    def list_components(self, keyword: str | None = None) -> list[dict[str, Any]]:
        """List component identities, optionally searching CAS/name/formula/family."""
        rows = deepcopy(self.pure["components"])
        if not keyword:
            return rows
        needle = keyword.casefold()
        return [row for row in rows if any(needle in str(row.get(key, "")).casefold()
                                           for key in ("cas", "name", "formula", "family"))]

    def get_component(self, cas: str) -> dict[str, Any]:
        try:
            row = self._components[cas]
        except KeyError as exc:
            raise OperatorError(f"unknown component CAS: {cas!r}") from exc
        result = deepcopy(self.pure["components"][row])
        result["properties"] = {
            key: _quantity(column, row) for key, column in self.pure["properties"].items()
        }
        result["correlations"] = {}
        for model, table in self.pure.get("correlations", {}).items():
            index = self._correlations[model].get(cas)
            if index is None:
                continue
            result["correlations"][model] = {
                "coefficients": {key: _quantity(column, index)
                                  for key, column in table["coefficients"].items()},
                "temperature_min": _quantity(table["temperature_min"], index),
                "temperature_max": _quantity(table["temperature_max"], index),
            }
        return result

    def get_binary(self, method: str, cas_i: str, cas_j: str) -> dict[str, Any] | None:
        try:
            table = self.binary_data["methods"][method]
        except KeyError as exc:
            raise OperatorError(f"unsupported property method: {method!r}") from exc
        # Binary-interaction tables store each unordered pair once.  The
        # flowsheet component order is user-defined, so it must not determine
        # whether an otherwise available kij record can be found.
        row = self._pairs[method].get((cas_i, cas_j))
        if row is None:
            row = self._pairs[method].get((cas_j, cas_i))
        if row is None:
            return None
        return {
            "model": table["model"],
            "components": [cas_i, cas_j],
            "coefficients": {key: _quantity(column, row)
                              for key, column in table["coefficients"].items()},
            "temperature_min": _quantity(table["temperature_min"], row),
            "temperature_max": _quantity(table["temperature_max"], row),
            "source": table["source"][row],
        }

    def describe(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "name": self.metadata.get("name", ""),
            "source": deepcopy(self.metadata.get("source", {})),
            "component_count": len(self._components),
            "methods": deepcopy(self.metadata.get("methods", {})),
        }
