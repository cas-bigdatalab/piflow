#!/usr/bin/env python3
"""
Generate a .smi file from a chemical formula intermediate JSON result.

The intermediate JSON is produced by chemical_formula_extractor: it carries a
`records` list where each record exposes the molecule name and its SMILES.
Output .smi content format: <SMILES> <IUPAC_Name> (one record per line).
"""

import argparse
import json
import re
import sys
from pathlib import Path


SMILES_KEYS = ("smiles", "SMILES", "Smiles", "smiles_string", "canonical_smiles")
NAME_KEYS = ("IUPAC_Name", "name", "iupac_name", "IUPAC name", "title")


def sanitize_filename(name: str) -> str:
    """Sanitize a molecule name for use as a filename, keeping it readable."""
    text = re.sub(r'[\\/:*?"<>|]', "_", str(name).strip())
    text = re.sub(r"\s+", "_", text)
    return text or "output"


def pick_value(record: dict, keys) -> str:
    for key in keys:
        if key in record and record[key] is not None:
            value = str(record[key]).strip()
            if value:
                return value
    return ""


def load_records(data):
    """Extract (smiles, name) records from the intermediate JSON payload."""
    if isinstance(data, dict):
        default_name = pick_value(data, NAME_KEYS)
        raw_records = data.get("records")
        if raw_records is None:
            raw_records = [data]
    elif isinstance(data, list):
        default_name = ""
        raw_records = data
    else:
        raise ValueError("Intermediate JSON must be an object or a list")

    if not isinstance(raw_records, list):
        raise ValueError("'records' must be a list")

    records = []
    for item in raw_records:
        if not isinstance(item, dict):
            continue
        smiles = pick_value(item, SMILES_KEYS)
        name = pick_value(item, NAME_KEYS) or default_name
        if smiles:
            records.append((smiles, name))
    return records


def resolve_output_path(output_path: Path, label: str) -> Path:
    """Treat output_path as a file when it ends with .smi, otherwise as a directory."""
    if output_path.suffix.lower() == ".smi":
        return output_path
    return output_path / f"{sanitize_filename(label)}.smi"


def main():
    parser = argparse.ArgumentParser(
        description="Generate a .smi file from a chemical formula intermediate JSON result"
    )
    parser.add_argument(
        "--input_path",
        required=True,
        help="Intermediate JSON file path produced by chemical_formula_extractor",
    )
    parser.add_argument(
        "--output_path",
        required=True,
        help="Output .smi file path; a directory is also accepted",
    )
    args = parser.parse_args()

    input_path = Path(args.input_path)
    if not input_path.exists():
        print(
            json.dumps(
                {
                    "status": "failed",
                    "output_path": "",
                    "record_count": 0,
                    "errorMessage": f"Input JSON file not found: {input_path}",
                },
                ensure_ascii=False,
            )
        )
        sys.exit(1)

    try:
        with open(input_path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as e:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "output_path": "",
                    "record_count": 0,
                    "errorMessage": f"Failed to parse intermediate JSON: {e}",
                },
                ensure_ascii=False,
            )
        )
        sys.exit(1)

    try:
        records = load_records(data)
    except ValueError as e:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "output_path": "",
                    "record_count": 0,
                    "errorMessage": str(e),
                },
                ensure_ascii=False,
            )
        )
        sys.exit(1)

    label = ""
    if isinstance(data, dict):
        label = pick_value(data, NAME_KEYS)
    if not label and records:
        label = records[0][1]
    if not label:
        label = input_path.stem

    final_output = resolve_output_path(Path(args.output_path), label)
    final_output.parent.mkdir(parents=True, exist_ok=True)

    with open(final_output, "w", encoding="utf-8", newline="\n") as f:
        for smiles, name in records:
            line = f"{smiles} {name}".strip()
            f.write(f"{line}\n")

    summary = {
        "status": "success",
        "output_path": str(final_output),
        "record_count": len(records),
    }
    if not records:
        summary["warning"] = "No SMILES records found in the intermediate JSON; wrote an empty .smi file."
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
