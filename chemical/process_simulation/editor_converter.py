"""Convert the process editor snapshot into the executable schema-5 contract."""
from __future__ import annotations

import re
from typing import Any

from chemical.model import ChemicalFlowsheetExecutor, OPERATOR_REGISTRY
from chemical.model.property_catalog import PropertyCatalog
from chemical.model.property_selection import PropertySelection


CONVERTER_VERSION = "1"
EDITOR_SCHEMA = "piflow-process-editor-v3"
_KIND_TO_TYPE = {
    "source": "Source",
    "heater": "Heater",
    "flash": "Flash",
    "mixer": "Mixer",
    "splitter": "Splitter",
    "valve": "Valve",
    "pump": "Pump",
}
_EDITOR_ONLY_KINDS = {"product"}


class EditorConversionError(ValueError):
    def __init__(self, message: str, *, code: str = "invalid_editor", path: str = ""):
        self.code = code
        self.path = path
        super().__init__(message)

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": str(self), "path": self.path}


def convert_editor_to_v5(editor_json: dict[str, Any], property_config_json: dict[str, Any], *,
                         catalog: PropertyCatalog | None = None) -> dict[str, Any]:
    """Build and validate a schema-5 definition without initializing a solver."""
    catalog = catalog or PropertyCatalog.bundled()
    editor = _object(editor_json, "editor_json")
    if editor.get("editor_schema") != EDITOR_SCHEMA:
        raise EditorConversionError(
            f"editor_schema must be {EDITOR_SCHEMA!r}", path="editor_json.editor_schema"
        )
    canvas = _object(editor.get("canvas"), "editor_json.canvas")
    nodes = _array(canvas.get("nodes"), "editor_json.canvas.nodes")
    edges = _array(canvas.get("edges"), "editor_json.canvas.edges")
    config = _normalize_property_config(property_config_json)
    components = _resolve_components(config.get("components"), catalog)
    method = config.get("method")
    database_version = _database_version(config)
    overrides = config.get("overrides") or {}
    if overrides:
        raise EditorConversionError(
            "当前 ThermoLib 执行器尚未应用物性参数覆盖；覆盖值已保存在草稿中，但不能生成可执行版本",
            code="unsupported_property_overrides", path="property_config_json.overrides",
        )
    try:
        PropertySelection(components, method, database_version).validate(catalog)
    except Exception as exc:
        raise EditorConversionError(str(exc), code="invalid_property_selection",
                                    path="property_config_json") from exc

    package_id = "process_properties"
    units: list[dict[str, Any]] = []
    editor_to_unit: dict[str, tuple[str, str, Any]] = {}
    editor_only_nodes: dict[str, str] = {}
    editor_node_ids: set[str] = set()
    for index, raw_node in enumerate(nodes):
        node = _object(raw_node, f"editor_json.canvas.nodes[{index}]")
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id:
            raise EditorConversionError("node id must be a non-empty string",
                                        path=f"editor_json.canvas.nodes[{index}].id")
        if node_id in editor_node_ids:
            raise EditorConversionError("node ids must be unique", code="duplicate_node_id",
                                        path=f"editor_json.canvas.nodes[{index}].id")
        editor_node_ids.add(node_id)
        kind = str(node.get("kind") or node.get("modelId") or "").lower()
        if kind in _EDITOR_ONLY_KINDS:
            editor_only_nodes[node_id] = kind
            continue
        operator_type = _KIND_TO_TYPE.get(kind)
        if operator_type is None:
            raise EditorConversionError(f"unsupported editor node kind: {kind!r}",
                                        code="unsupported_operator",
                                        path=f"editor_json.canvas.nodes[{index}].kind")
        unit_id = _stable_unit_id(node_id, index)
        operator_class = OPERATOR_REGISTRY[operator_type]
        params = _object(node.get("p") or {}, f"editor_json.canvas.nodes[{index}].p")
        model_options = dict(operator_class.model_option_schema())
        specifications: dict[str, Any] = {}
        if operator_type == "Mixer":
            model_options["num_inlets"] = _positive_int(params.get("count", 2), "mixer.count")
        elif operator_type == "Splitter":
            model_options["num_outlets"] = _positive_int(params.get("count", 2), "splitter.count")
            split_fractions = []
            for out_index in range(model_options["num_outlets"]):
                ratio = params.get(f"r{out_index}")
                if ratio is not None:
                    ratio = _number(ratio, f"{node_id}.p.r{out_index}")
                    if not 0 <= ratio <= 1:
                        raise EditorConversionError("split fractions must be in [0, 1]",
                                                    code="invalid_split_fraction",
                                                    path=f"{node_id}.p.r{out_index}")
                    split_fractions.append(ratio)
                    specifications[f"split_fraction_outlet_{out_index + 1}"] = {
                        "fixed": True, "value": ratio,
                    }
            if len(split_fractions) == model_options["num_outlets"] and abs(sum(split_fractions) - 1) > 1e-8:
                raise EditorConversionError("fixed split fractions must sum to 1",
                                            code="invalid_split_fraction",
                                            path=f"{node_id}.p")
        elif operator_type == "Source":
            composition = _object(params.get("z") or {}, f"{node_id}.p.z")
            resolved_composition = {_component_cas(key, catalog): _number(value, f"{node_id}.p.z.{key}")
                                    for key, value in composition.items()}
            cas_composition = {cas: resolved_composition[cas] for cas in components
                               if cas in resolved_composition}
            if set(cas_composition) != set(components):
                raise EditorConversionError("feed composition must specify every selected component",
                                            code="invalid_composition", path=f"{node_id}.p.z")
            if any(value < 0 or value > 1 for value in cas_composition.values()) or abs(sum(cas_composition.values()) - 1) > 1e-8:
                raise EditorConversionError("feed composition fractions must be in [0, 1] and sum to 1",
                                            code="invalid_composition", path=f"{node_id}.p.z")
            flow_mol = _number(params.get("F"), f"{node_id}.p.F")
            temperature = _number(params.get("T"), f"{node_id}.p.T")
            pressure = _number(params.get("P"), f"{node_id}.p.P")
            if flow_mol <= 0 or temperature <= 0 or pressure <= 0:
                raise EditorConversionError("feed flow, temperature, and pressure must be positive",
                                            code="invalid_feed_state", path=f"{node_id}.p")
            specifications = {
                "flow_mol": _fixed(flow_mol, "mol/s", f"{node_id}.p.F"),
                "temperature": _fixed(temperature, "K", f"{node_id}.p.T"),
                "pressure": _fixed(pressure, "Pa", f"{node_id}.p.P"),
                "composition": {"fixed": True, "quantity": {"value": cas_composition, "unit": "1"}},
            }
        elif operator_type in {"Heater", "Flash"}:
            mode = params.get("mode", "T" if operator_type == "Heater" else "Q")
            if mode not in {"T", "Q"}:
                raise EditorConversionError("unit mode must be 'T' or 'Q'", code="invalid_parameter",
                                            path=f"{node_id}.p.mode")
            if mode == "T":
                specifications["temperature"] = _fixed(params.get("T"), "K", f"{node_id}.p.T")
            else:
                specifications["heat_duty"] = _fixed(params.get("Q", 0), "W", f"{node_id}.p.Q")
            if params.get("dP") is not None:
                dp = _number(params["dP"], f"{node_id}.p.dP")
                if operator_type == "Heater" and dp:
                    model_options["has_pressure_change"] = True
                if operator_type == "Flash" or dp:
                    specifications["delta_pressure"] = _fixed(dp, "Pa", f"{node_id}.p.dP")
        elif operator_type in {"Valve", "Pump"}:
            if params.get("dP") is not None:
                specifications["delta_pressure"] = _fixed(params["dP"], "Pa", f"{node_id}.p.dP")

        unit = {
            "id": unit_id,
            "type": operator_type,
            "property_package": package_id,
            "model_options": model_options,
            "specifications": specifications,
        }
        instance = operator_class(operator_id=unit_id, property_package_id=package_id,
                                  model_options=model_options, specifications=specifications)
        supported_specs = instance.specification_schema()
        unknown_specs = set(specifications) - set(supported_specs)
        if unknown_specs:
            raise EditorConversionError(f"unsupported {operator_type} specifications: {sorted(unknown_specs)}",
                                        code="unsupported_specification", path=f"{node_id}.p")
        units.append(unit)
        editor_to_unit[node_id] = (unit_id, operator_type, instance)

    if not units:
        raise EditorConversionError("add at least one unit before saving an executable flow",
                                    code="empty_flowsheet", path="editor_json.canvas.nodes")

    connections: dict[str, list[str]] = {}
    connected_inputs: set[tuple[str, str]] = set()
    covered_outputs: set[tuple[str, str]] = set()
    for index, raw_edge in enumerate(edges):
        edge = _object(raw_edge, f"editor_json.canvas.edges[{index}]")
        source_id, target_id = edge.get("from"), edge.get("to")
        edge_path = f"editor_json.canvas.edges[{index}]"
        if target_id is None:
            if edge.get("terminal") is not True:
                raise EditorConversionError("unconnected streams must be marked as terminal",
                                            code="unconnected_stream", path=edge_path)
            if source_id not in editor_to_unit:
                raise EditorConversionError("terminal stream refers to a missing source node",
                                            code="invalid_connection", path=f"{edge_path}.from")
            source_unit, source_type, source_instance = editor_to_unit[source_id]
            source_port = _map_port(source_type, edge.get("port"), output=True)
            source_ports = source_instance.port_schema()
            if source_port not in source_ports or source_ports[source_port].direction.value != "output":
                raise EditorConversionError(f"{source_type} has no output port {source_port!r}",
                                            code="invalid_port", path=f"{edge_path}.port")
            output_key = (source_unit, source_port)
            if output_key in covered_outputs:
                raise EditorConversionError("output port has more than one outgoing stream",
                                            code="duplicate_output_connection", path=edge_path)
            covered_outputs.add(output_key)
            continue
        if edge.get("terminal") is True:
            raise EditorConversionError("a terminal stream cannot also target a unit",
                                        code="invalid_connection", path=edge_path)
        if source_id not in editor_to_unit or (target_id not in editor_to_unit and target_id not in editor_only_nodes):
            raise EditorConversionError("connection refers to a missing node", code="invalid_connection",
                                        path=edge_path)
        if target_id in editor_only_nodes:
            if editor_only_nodes[target_id] != "product":
                raise EditorConversionError("unsupported editor-only target", code="unsupported_operator",
                                            path=f"{edge_path}.to")
            if str(edge.get("toPort") or "in") not in {"in", "inlet"}:
                raise EditorConversionError("Product only has an inlet port", code="invalid_port",
                                            path=f"{edge_path}.toPort")
            source_unit, source_type, source_instance = editor_to_unit[source_id]
            source_port = _map_port(source_type, edge.get("port"), output=True)
            source_ports = source_instance.port_schema()
            if source_port not in source_ports or source_ports[source_port].direction.value != "output":
                raise EditorConversionError(f"{source_type} has no output port {source_port!r}",
                                            code="invalid_port", path=f"{edge_path}.port")
            output_key = (source_unit, source_port)
            if output_key in covered_outputs:
                raise EditorConversionError("output port has more than one outgoing stream",
                                            code="duplicate_output_connection", path=edge_path)
            target_key = (target_id, "inlet")
            if target_key in connected_inputs:
                raise EditorConversionError("Product inlet has more than one incoming stream",
                                            code="duplicate_input_connection", path=edge_path)
            covered_outputs.add(output_key)
            connected_inputs.add(target_key)
            continue
        source_unit, source_type, source_instance = editor_to_unit[source_id]
        target_unit, target_type, target_instance = editor_to_unit[target_id]
        source_port = _map_port(source_type, edge.get("port"), output=True)
        target_port = _map_port(target_type, edge.get("toPort") or "in", output=False)
        source_ports = source_instance.port_schema()
        target_ports = target_instance.port_schema()
        if source_port not in source_ports or source_ports[source_port].direction.value != "output":
            raise EditorConversionError(f"{source_type} has no output port {source_port!r}",
                                        code="invalid_port", path=f"{edge_path}.port")
        if target_port not in target_ports or target_ports[target_port].direction.value != "input":
            raise EditorConversionError(f"{target_type} has no input port {target_port!r}",
                                        code="invalid_port", path=f"{edge_path}.toPort")
        output_key = (source_unit, source_port)
        if output_key in covered_outputs:
            raise EditorConversionError("output port has more than one outgoing stream",
                                        code="duplicate_output_connection", path=edge_path)
        target_key = (target_unit, target_port)
        if target_key in connected_inputs:
            raise EditorConversionError("input port has more than one incoming connection",
                                        code="duplicate_input_connection",
                                        path=edge_path)
        covered_outputs.add(output_key)
        connected_inputs.add(target_key)
        connection_id = f"connection_{index + 1}"
        connections[connection_id] = [f"{source_unit}.{source_port}", f"{target_unit}.{target_port}"]

    for node_id in editor_only_nodes:
        if (node_id, "inlet") not in connected_inputs:
            raise EditorConversionError("Product input port is not connected", code="unconnected_input",
                                        path=f"editor_json.canvas.nodes.{node_id}")

    for node_id, (unit_id, operator_type, instance) in editor_to_unit.items():
        for port_name, port in instance.port_schema().items():
            if port.direction.value == "input" and (unit_id, port_name) not in connected_inputs:
                raise EditorConversionError(f"{operator_type} input port {port_name!r} is not connected",
                                            code="unconnected_input",
                                            path=f"editor_json.canvas.nodes.{node_id}")
            if port.direction.value == "output" and (unit_id, port_name) not in covered_outputs:
                raise EditorConversionError(f"{operator_type} output port {port_name!r} needs a stream or terminal",
                                            code="unconnected_output",
                                            path=f"editor_json.canvas.nodes.{node_id}")

    definition = {
        "schema_version": 5,
        "kind": "flowsheet_definition",
        "property_packages": [{
            "id": package_id,
            "phases": ["Liq", "Vap"],
            "configuration": {
                "database_version": database_version,
                "method": method,
                "components": [{"cas": cas} for cas in components],
                "overrides": overrides,
            },
        }],
        "units": units,
        "connections": connections,
        "stream_specifications": [],
    }
    try:
        ChemicalFlowsheetExecutor._validate_top_level(definition)
    except Exception as exc:
        raise EditorConversionError(str(exc), code="invalid_v5_definition", path="executable_json") from exc
    return definition


def _normalize_property_config(value: dict[str, Any]) -> dict[str, Any]:
    config = _object(value, "property_config_json")
    nested = config.get("property_configuration")
    property_config = nested if isinstance(nested, dict) else config
    return {
        **config,
        "method": config.get("method", property_config.get("method", "")),
        "database": property_config.get("database", config.get("database", {})),
        "overrides": property_config.get("overrides", config.get("overrides", {})),
        "components": config.get("components", []),
    }


def _database_version(config: dict[str, Any]) -> str:
    database = config.get("database") or {}
    if isinstance(database, str):
        return database
    if not isinstance(database, dict):
        raise EditorConversionError("database must be an object", path="property_config_json.database")
    version = database.get("version") or config.get("database_version")
    if not isinstance(version, str) or not version:
        raise EditorConversionError("property database version is required",
                                    path="property_config_json.database.version")
    return version


def _resolve_components(value: Any, catalog: PropertyCatalog) -> list[str]:
    if not isinstance(value, list) or not value:
        raise EditorConversionError("select at least one component", path="property_config_json.components")
    result = [_component_cas(item, catalog) for item in value]
    if len(set(result)) != len(result):
        raise EditorConversionError("component list contains duplicates",
                                    code="duplicate_component", path="property_config_json.components")
    return result


def _component_cas(value: Any, catalog: PropertyCatalog) -> str:
    if isinstance(value, dict):
        value = value.get("cas") or value.get("id")
    if not isinstance(value, str):
        raise EditorConversionError("component must be identified by CAS or editor id",
                                    path="property_config_json.components")
    candidate = value.strip()
    rows = catalog.list_components()
    for item in rows:
        aliases = {str(item.get(key, "")).casefold() for key in ("cas", "name", "formula")}
        if candidate.casefold() in aliases:
            return item["cas"]
    frontend_aliases = {
        "nitrogen": "7727-37-9", "methane": "74-82-8", "ethane": "74-84-0",
        "propane": "74-98-6", "n-butane": "106-97-8",
    }
    cas = frontend_aliases.get(candidate.casefold(), candidate)
    try:
        catalog.get_component(cas)
    except Exception as exc:
        raise EditorConversionError(f"unknown component: {candidate!r}",
                                    code="unknown_component", path="property_config_json.components") from exc
    return cas


def _map_port(kind: str, port: Any, *, output: bool) -> str:
    if not isinstance(port, str):
        raise EditorConversionError("port name is required", code="invalid_port")
    if kind == "Source":
        if output and port == "out":
            return "outlet"
        return port
    if kind in {"Heater", "Valve", "Pump"}:
        if output and port == "out":
            return "outlet"
        if not output and port == "in":
            return "inlet"
        return port
    if kind == "Flash":
        if output:
            return {"Vap": "vap_outlet", "Liq": "liq_outlet"}.get(port, port)
        return "inlet" if port == "in" else port
    if kind == "Mixer":
        if output:
            return "outlet" if port == "out" else port
        match = re.fullmatch(r"in(\d+)", port)
        return f"inlet_{match.group(1)}" if match else ("inlet_1" if port == "in" else port)
    if kind == "Splitter":
        if output:
            match = re.fullmatch(r"out(\d+)", port)
            return f"outlet_{match.group(1)}" if match else ("outlet_1" if port == "out" else port)
        return "inlet" if port == "in" else port
    return port


def _stable_unit_id(value: str, index: int) -> str:
    stem = re.sub(r"\W+", "_", value).strip("_") or f"node_{index + 1}"
    if not stem[0].isalpha() and stem[0] != "_":
        stem = f"node_{stem}"
    return f"unit_{index + 1}_{stem}"


def _fixed(value: Any, unit: str, path: str) -> dict[str, Any]:
    return {"fixed": True, "quantity": {"value": _number(value, path), "unit": unit}}


def _number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EditorConversionError("expected a finite number", path=path)
    if value != value or value in (float("inf"), float("-inf")):
        raise EditorConversionError("expected a finite number", path=path)
    return float(value)


def _positive_int(value: Any, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 2:
        raise EditorConversionError("must be an integer greater than or equal to 2", path=path)
    return value


def _object(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EditorConversionError("expected an object", path=path)
    return value


def _array(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise EditorConversionError("expected an array", path=path)
    return value


__all__ = ["CONVERTER_VERSION", "EDITOR_SCHEMA", "EditorConversionError", "convert_editor_to_v5"]
