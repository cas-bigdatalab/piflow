"""Regression checks for the six-component process-simulation payload.

The test is intentionally split into a dependency-free contract check and an
opt-in numerical execution check.  Run the latter only inside the supported
Linux/ThermoLib environment with RUN_CHEMICAL_NUMERICAL=1.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


PROPERTY_CONFIG = {
    "method": "PR",
    "database": {
        "version": "20260924",
        "databank": "APV150 PURE41",
        "application": "Aspen Properties V15",
    },
    "overrides": {},
    "components": [
        "nitrogen", "methane", "ethane", "propane", "n-butane", "75-28-5",
    ],
    "simulation": {"tol": 1e-6, "units": "SI", "solver": "默认求解设置", "maxIter": 300},
    "schema_version": 2,
}


EXECUTABLE = {
    "kind": "flowsheet_definition",
    "schema_version": 5,
    "units": [
        {"id": "unit_1_source", "type": "Source", "property_package": "process_properties",
         "model_options": {"dynamic": False, "has_holdup": False, "property_package_args": {}},
         "specifications": {"flow_mol": {"fixed": True, "quantity": {"unit": "mol/s", "value": 100.0}},
                            "pressure": {"fixed": True, "quantity": {"unit": "Pa", "value": 101325.0}},
                            "temperature": {"fixed": True, "quantity": {"unit": "K", "value": 115.0}},
                            "composition": {"fixed": True, "quantity": {"unit": "1", "value": {
                                "74-82-8": 0.9, "74-84-0": 0.06, "74-98-6": 0.01,
                                "75-28-5": 0.01, "106-97-8": 0.01, "7727-37-9": 0.01,
                            }}}}},
        {"id": "unit_2_heater", "type": "Heater", "property_package": "process_properties",
         "model_options": {"dynamic": False, "has_holdup": False, "has_pressure_change": False,
                            "has_phase_equilibrium": True, "property_package_args": {}},
         "specifications": {"temperature": {"fixed": True, "quantity": {"unit": "K", "value": 116.0}}}},
        {"id": "unit_3_flash", "type": "Flash", "property_package": "process_properties",
         "model_options": {"dynamic": False, "has_holdup": False, "ideal_separation": True,
                            "has_heat_transfer": True, "has_pressure_change": True, "property_package_args": {}},
         "specifications": {"heat_duty": {"fixed": True, "quantity": {"unit": "W", "value": 0.0}},
                            "delta_pressure": {"fixed": True, "quantity": {"unit": "Pa", "value": 0.0}}}},
    ],
    "connections": {
        "connection_1": ["unit_1_source.outlet", "unit_2_heater.inlet"],
        "connection_2": ["unit_2_heater.outlet", "unit_3_flash.inlet"],
    },
    "property_packages": [{"id": "process_properties", "phases": ["Liq", "Vap"],
                            "configuration": {"method": "PR", "database_version": "20260924",
                                               "overrides": {}, "components": [
                                                   {"cas": "7727-37-9"}, {"cas": "74-82-8"},
                                                   {"cas": "74-84-0"}, {"cas": "74-98-6"},
                                                   {"cas": "106-97-8"}, {"cas": "75-28-5"},
                                               ]}}],
    "stream_specifications": [],
}


def test_property_config_is_six_component_pr_selection():
    assert PROPERTY_CONFIG["method"] == "PR"
    assert PROPERTY_CONFIG["database"]["version"] == "20260924"
    assert len(PROPERTY_CONFIG["components"]) == 6
    assert PROPERTY_CONFIG["components"].count("75-28-5") == 1


def test_executable_composition_is_normalized_and_complete():
    composition = EXECUTABLE["units"][0]["specifications"]["composition"]["quantity"]["value"]
    assert sum(composition.values()) == pytest.approx(1.0)
    assert set(composition) == {
        "7727-37-9", "74-82-8", "74-84-0", "74-98-6", "106-97-8", "75-28-5",
    }
    package_components = {item["cas"] for item in EXECUTABLE["property_packages"][0]["configuration"]["components"]}
    assert set(composition) == package_components


def test_executable_is_editor_independent_and_product_free():
    assert EXECUTABLE["schema_version"] == 5
    assert {unit["type"] for unit in EXECUTABLE["units"]} == {"Source", "Heater", "Flash"}
    assert all("Product" not in json.dumps(value) for value in EXECUTABLE["units"])


@pytest.mark.skipif(os.getenv("RUN_CHEMICAL_NUMERICAL") != "1",
                    reason="set RUN_CHEMICAL_NUMERICAL=1 in the Linux/ThermoLib runtime")
def test_six_component_flowsheet_numerical_execution():
    backend_root = Path(os.getenv("FLOW_DEEPAGENTS_ROOT", "/opt/flow-deepagents"))
    import sys
    sys.path.insert(0, str(backend_root))
    from chemical.model.json_executor import ChemicalFlowsheetExecutor

    result = ChemicalFlowsheetExecutor().execute(EXECUTABLE, tee=True)
    assert result["status"] == "solved"
    assert result["solver"]["status"].lower() in {"ok", "optimal"}
    assert result["solver"]["termination_condition"].lower() in {"optimal", "locallyoptimal"}
