"""Assemble an immutable, auditable property snapshot from the catalog."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

from .core import OperatorError
from .property_selection import PropertySelection


class PropertyAssembler:
    """Build platform-level snapshots; IDAES-specific conversion stays separate."""

    def __init__(self, catalog):
        self.catalog = catalog

    def build_snapshot(self, selection: PropertySelection) -> dict[str, Any]:
        selection.validate(self.catalog)
        components = [self.catalog.get_component(cas) for cas in selection.component_ids]
        pairs: list[dict[str, Any]] = []
        missing_pairs: list[list[str]] = []
        for i, cas_i in enumerate(selection.component_ids):
            for cas_j in selection.component_ids[i + 1:]:
                item = self.catalog.get_binary(selection.method, cas_i, cas_j)
                if item is None:
                    missing_pairs.append([cas_i, cas_j])
                else:
                    pairs.append(item)
        snapshot = {
            "schema_version": 1,
            "database_version": self.catalog.version,
            "method": selection.method,
            "component_order": list(selection.component_ids),
            "components": components,
            "binary_interactions": {"pairs": pairs, "missing_pairs": missing_pairs},
            "overrides": deepcopy(selection.overrides),
        }
        if missing_pairs:
            raise OperatorError(
                "missing binary interaction parameters for selected pairs: "
                + ", ".join(f"{a}/{b}" for a, b in missing_pairs)
            )
        payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        snapshot["configuration_sha256"] = hashlib.sha256(payload.encode()).hexdigest()
        return snapshot

    def to_idaes_configuration(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Return a validated hand-off envelope for an IDAES backend.

        The demo catalog uses a ThermoLib/platform schema, not the standard
        IDAES ``GenericParameterBlock`` schema.  This method therefore returns
        an explicit envelope instead of silently pretending the schemas match.
        A backend adapter can consume ``snapshot`` and produce the final IDAES
        configuration.
        """
        required = {"database_version", "method", "component_order", "components", "binary_interactions"}
        if not required.issubset(snapshot):
            raise OperatorError("incomplete property snapshot")
        return {
            "property_schema": "piflow.property.snapshot.v1",
            "database_version": snapshot["database_version"],
            "thermo_method": snapshot["method"],
            "component_order": list(snapshot["component_order"]),
            "components": deepcopy(snapshot["components"]),
            "binary_interactions": deepcopy(snapshot["binary_interactions"]),
            "overrides": deepcopy(snapshot.get("overrides", {})),
            "configuration_sha256": snapshot.get("configuration_sha256"),
        }

    def to_idaes_property_package(self, snapshot: dict[str, Any], **kwargs):
        """Delegate backend-specific conversion to the standard IDAES adapter."""
        from .idaes_property_adapter import GenericIDAESPropertyAdapter
        return GenericIDAESPropertyAdapter().to_property_package(snapshot, **kwargs)
