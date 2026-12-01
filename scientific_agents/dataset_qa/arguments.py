"""Unambiguous input repair; the caller still validates the full schema."""
from decimal import Decimal, InvalidOperation
import math
import re


def static_constraints(schema, deferred):
    """Keep cross-field rules only when all referenced inputs are already known.

    Unresolved rules are checked with the original schema after dependency
    binding. Local schema references are conservatively deferred here.
    """
    def known(value):
        if isinstance(value, list):
            return all(known(item) for item in value)
        if not isinstance(value, dict):
            return True
        if "$ref" in value or "$dynamicRef" in value:
            return False
        if set(value.get("properties", {})) & deferred or set(value.get("required", [])) & deferred:
            return False
        return all(known(child) for child in value.values())

    result = {}
    if "allOf" in schema:
        rules = [rule for rule in schema["allOf"] if known(rule)]
        if rules:
            result["allOf"] = rules
    condition = {key: schema[key] for key in ("if", "then", "else") if key in schema}
    if condition and known(condition):
        result.update(condition)
    return result


def _types(schema):
    if not isinstance(schema, dict):
        return set()
    kind = schema.get("type")
    if kind is not None:
        return {kind} if isinstance(kind, str) else set(kind)
    for key in ("anyOf", "oneOf"):
        if key in schema:
            branches = [_types(child) for child in schema[key]]
            if branches and all(branches):
                return set().union(*branches)
    return set()


def normalize_arguments(value, schema):
    """Repair scalar spelling and omitted optional defaults without guessing intent.

    Leave reference-only and ambiguous union schemas to their validator. Keep
    unknown fields and every constraint; no mutation occurs until validation.
    """
    if not isinstance(schema, dict):
        return value
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        result = {}
        for key, child in value.items():
            field = properties.get(key, {})
            kinds = _types(field)
            if (child is None and isinstance(field, dict) and key not in schema.get("required", []) and field.get("default") is not None
                    and kinds and "null" not in kinds):
                continue  # The declared optional default applies; explicit nullable values stay intact.
            result[key] = normalize_arguments(child, field)
        return result
    if isinstance(value, list):
        prefix = schema.get("prefixItems", [])
        return [normalize_arguments(child, prefix[index] if index < len(prefix) else schema.get("items"))
            for index, child in enumerate(value)]
    kinds = _types(schema)
    if isinstance(value, str) and kinds and kinds <= {"boolean", "null"}:
        spelling = value.strip().casefold()
        if spelling in {"true", "false"}:
            return spelling == "true"
    if not isinstance(value, str) or not kinds or not kinds <= {"integer", "number", "null"}:
        return value
    raw = value.strip()
    # Preserve zero-padded identifiers and reject non-finite/locale-dependent
    # spellings. Bounds prevent pathological exponent expansion during repair.
    if len(raw) > 128 or not re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", raw):
        return value
    try:
        number = Decimal(raw)
        if not number.is_finite() or abs(number.adjusted()) > 308:
            return value
        if kinds & {"integer", "number"} and number == number.to_integral_value():
            return int(number)
        if "number" in kinds:
            result = float(number)
            if math.isfinite(result) and Decimal(str(result)) == number:
                return result
    except (InvalidOperation, OverflowError, ValueError):
        pass
    return value
