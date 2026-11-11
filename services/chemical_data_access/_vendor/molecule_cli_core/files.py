"""Read CSV/JSON without dropping raw attributes or conflating blank and invalid."""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any, Callable, Optional, Union

from .models import FileRequest, StructureField


def read_records(request: FileRequest, checkpoint: Optional[Callable[[int, str], None]] = None) -> tuple[Path, list[str], list[tuple[dict[str, Any], Optional[int]]]]:
    path = Path(request.path).expanduser().resolve(strict=True)
    fmt = request.file_format or path.suffix.lstrip(".").casefold()
    if fmt not in ("csv", "json"):
        raise ValueError("Specify csv or json file_format")
    if fmt == "csv" and request.records_path:
        raise ValueError("records_path applies only to JSON")
    with path.open("r", encoding=request.encoding, newline="") as f:
        if fmt == "csv":
            reader = csv.reader(f, delimiter=request.delimiter, strict=True)
            fields = next(reader, None)
            if not fields or any(not h for h in fields) or len(set(fields)) != len(fields):
                raise ValueError("CSV requires a nonempty header with unique, nonempty field names")
            rows = []
            while True:
                if checkpoint and len(rows) % 128 == 0:
                    checkpoint(len(rows), "Read CSV records")
                line = reader.line_num + 1
                values = next(reader, None)
                if values is None:
                    break
                if not values:
                    continue
                if len(values) != len(fields):
                    raise ValueError(f"CSV line {line}: expected {len(fields)} columns, found {len(values)}")
                rows.append((dict(zip(fields, values)), line))
        else:
            def reject_constant(value: str):
                raise ValueError(f"Non-finite JSON number: {value}")
            def unique_object(pairs):
                obj = {}
                for key, value in pairs:
                    if key in obj:
                        raise ValueError(f"Duplicate JSON object key: {key}")
                    obj[key] = value
                return obj
            data = json.load(f, parse_constant=reject_constant, object_pairs_hook=unique_object)
            pointer = request.records_path
            if pointer:
                if not pointer.startswith("/"):
                    raise ValueError("records_path must be a JSON Pointer, e.g. /data/compounds")
                for token in pointer.split("/")[1:]:
                    token = token.replace("~1", "/").replace("~0", "~")
                    try:
                        data = data[int(token)] if isinstance(data, list) else data[token]
                    except (KeyError, IndexError, TypeError, ValueError) as exc:
                        raise ValueError(f"records_path does not identify an array: {pointer}") from exc
            if not isinstance(data, list) or any(not isinstance(r, dict) for r in data):
                raise ValueError("JSON must contain an array of objects; use records_path for wrapped arrays")
            fields, rows = {}, []
            for i, row in enumerate(data):
                if checkpoint and i % 128 == 0:
                    checkpoint(i, "Read JSON records")
                fields.update(dict.fromkeys(row))
                rows.append((row, None))
            fields = list(fields)
    return path, fields, rows


def structure_candidates(fields: list[str]) -> list[StructureField]:
    candidates = []
    for field in fields:
        normalized = re.sub(r"[^a-z0-9]", "", field.casefold())
        if normalized in ("smiles", "canonicalsmiles", "isomericsmiles", "molecularsmiles"):
            candidates.append(StructureField(name=field, format="smiles"))
        elif normalized in ("inchi", "standardinchi"):
            candidates.append(StructureField(name=field, format="inchi"))
    return candidates


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())
