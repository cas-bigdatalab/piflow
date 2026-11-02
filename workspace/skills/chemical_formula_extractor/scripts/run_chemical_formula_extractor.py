#!/usr/bin/env python3
"""
Extract chemical formula information (SMILES + IUPAC_Name) from an xlsx/csv
dataset file by matching the IUPAC_Name column, and write an intermediate JSON
result file for downstream .smi generation.
"""

import argparse
import csv
import json
import re
import sys
from pathlib import Path


def sanitize_filename(name: str) -> str:
    """Sanitize IUPAC_Name for use as a filename, keeping it readable."""
    text = re.sub(r'[\\/:*?"<>|]', "_", str(name).strip())
    text = re.sub(r"\s+", "_", text)
    return text or "output"


def read_xlsx(path: Path):
    """Read xlsx file, return (headers, rows) where rows is a list of dicts."""
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise RuntimeError(
            "openpyxl is required to read xlsx files: pip install openpyxl"
        )
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if not rows:
        return [], []
    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    data = []
    for row in rows[1:]:
        record = {}
        for idx, val in enumerate(row):
            key = headers[idx] if idx < len(headers) else f"col_{idx}"
            record[key] = "" if val is None else str(val)
        data.append(record)
    return headers, data


def read_csv_file(path: Path):
    """Read csv file with encoding auto-detection, return (headers, rows)."""
    encodings = ["utf-8-sig", "utf-8", "gbk", "gb18030", "latin-1"]
    last_error = None
    for enc in encodings:
        try:
            with open(path, "r", encoding=enc, newline="") as f:
                reader = csv.reader(f)
                rows = list(reader)
            if not rows:
                return [], []
            headers = [h.strip() for h in rows[0]]
            data = []
            for row in rows[1:]:
                record = {}
                for idx, val in enumerate(row):
                    key = headers[idx] if idx < len(headers) else f"col_{idx}"
                    record[key] = val.strip() if val else ""
                data.append(record)
            return headers, data
        except Exception as e:
            last_error = e
            continue
    raise RuntimeError(
        f"Failed to decode csv file with tried encodings {encodings}: {last_error}"
    )


def find_column(headers, *candidates):
    """Find a column by exact, case-insensitive, or partial match."""
    for cand in candidates:
        if cand in headers:
            return cand
    norm = {h.lower(): h for h in headers if h}
    for cand in candidates:
        if cand.lower() in norm:
            return norm[cand.lower()]
    for h in headers:
        if not h:
            continue
        for cand in candidates:
            if cand.lower() in h.lower():
                return h
    return None


def resolve_output_path(output_path: Path, target_name: str) -> Path:
    """Treat output_path as a file when it ends with .json, otherwise as a directory."""
    if output_path.suffix.lower() == ".json":
        return output_path
    return output_path / f"{sanitize_filename(target_name)}.json"


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")


def fail(final_output: Path, input_path: Path, target_name: str, message: str) -> None:
    """Always write a minimal failure summary so the failure path stays observable."""
    payload = {
        "status": "failed",
        "source_file": str(input_path),
        "IUPAC_Name": target_name,
        "matched_count": 0,
        "records": [],
        "errorMessage": message,
    }
    try:
        write_json(final_output, payload)
    except Exception as e:
        payload["errorMessage"] = f"{message}; failed to write failure summary: {e}"
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description="Extract chemical formula (SMILES + IUPAC_Name) into an intermediate JSON file"
    )
    parser.add_argument("--input_path", required=True, help="Input xlsx/xls/csv dataset file path")
    parser.add_argument(
        "--IUPAC_Name", dest="IUPAC_Name", required=True, help="Target IUPAC_Name to match"
    )
    parser.add_argument(
        "--output_path", required=True, help="Output JSON file path; a directory is also accepted"
    )
    args = parser.parse_args()

    input_path = Path(args.input_path)
    target_name = args.IUPAC_Name
    final_output = resolve_output_path(Path(args.output_path), target_name)

    if not input_path.exists():
        fail(final_output, input_path, target_name, f"Input file not found: {input_path}")

    suffix = input_path.suffix.lower()
    try:
        if suffix in (".xlsx", ".xls"):
            headers, data = read_xlsx(input_path)
        else:
            headers, data = read_csv_file(input_path)
    except Exception as e:
        fail(final_output, input_path, target_name, f"Failed to read input file: {e}")

    smiles_col = find_column(headers, "SMILES", "smiles", "Smiles", "SMILES Canonical")
    iupac_col = find_column(
        headers, "IUPAC_Name", "IUPACName", "iupac_name", "IUPAC name", "IUPAC"
    )

    if not smiles_col:
        fail(
            final_output,
            input_path,
            target_name,
            f"SMILES column not found in headers: {headers}",
        )
    if not iupac_col:
        fail(
            final_output,
            input_path,
            target_name,
            f"IUPAC_Name column not found in headers: {headers}",
        )

    matched = []
    for record in data:
        row_name = record.get(iupac_col, "")
        if row_name and row_name == target_name:
            smiles = record.get(smiles_col, "")
            if smiles:
                matched.append({"name": row_name, "smiles": smiles})

    # Fallback: case-insensitive exact match if no exact match found
    if not matched:
        target_lower = target_name.lower()
        for record in data:
            row_name = record.get(iupac_col, "")
            if row_name and row_name.lower() == target_lower:
                smiles = record.get(smiles_col, "")
                if smiles:
                    matched.append({"name": row_name, "smiles": smiles})

    payload = {
        "status": "success",
        "source_file": str(input_path),
        "smiles_column": smiles_col,
        "iupac_column": iupac_col,
        "IUPAC_Name": target_name,
        "matched_count": len(matched),
        "records": matched,
    }
    if not matched:
        payload["warning"] = (
            f"No rows matched IUPAC_Name='{target_name}'; wrote an empty records list."
        )

    write_json(final_output, payload)
    print(
        json.dumps(
            {
                "status": "success",
                "output_path": str(final_output),
                "matched_count": len(matched),
                "IUPAC_Name": target_name,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
