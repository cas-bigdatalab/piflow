#!/usr/bin/env python3
"""
Extract SMILES and IUPAC_Name from an xlsx/csv file based on IUPAC_Name matching,
and generate a .smi file.

Output .smi content format: <SMILES> <IUPAC_Name> (one match per line).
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


def main():
    parser = argparse.ArgumentParser(
        description="Extract SMILES by IUPAC_Name and generate .smi file"
    )
    parser.add_argument("--input_path", required=True, help="Input xlsx or csv file path")
    parser.add_argument(
        "--IUPAC_Name", dest="IUPAC_Name", required=True, help="Target IUPAC_Name to match"
    )
    parser.add_argument(
        "--output_path", required=True, help="Output .smi file path (with filename and extension)"
    )
    args = parser.parse_args()

    input_path = Path(args.input_path)
    output_path = Path(args.output_path)
    target_name = args.IUPAC_Name

    if not input_path.exists():
        result = {
            "status": "failed",
            "output_path": "",
            "matched_count": 0,
            "IUPAC_Name": target_name,
            "errorMessage": f"Input file not found: {input_path}",
        }
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(1)

    suffix = input_path.suffix.lower()
    if suffix in (".xlsx", ".xls"):
        headers, data = read_xlsx(input_path)
    elif suffix == ".csv":
        headers, data = read_csv_file(input_path)
    else:
        headers, data = read_csv_file(input_path)

    smiles_col = find_column(headers, "SMILES", "smiles", "Smiles", "SMILES Canonical")
    iupac_col = find_column(
        headers, "IUPAC_Name", "IUPACName", "iupac_name", "IUPAC name", "IUPAC"
    )

    if not smiles_col:
        result = {
            "status": "failed",
            "output_path": "",
            "matched_count": 0,
            "IUPAC_Name": target_name,
            "errorMessage": f"SMILES column not found in headers: {headers}",
        }
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(1)
    if not iupac_col:
        result = {
            "status": "failed",
            "output_path": "",
            "matched_count": 0,
            "IUPAC_Name": target_name,
            "errorMessage": f"IUPAC_Name column not found in headers: {headers}",
        }
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(1)

    matched = []
    for record in data:
        row_name = record.get(iupac_col, "")
        if row_name and row_name == target_name:
            smiles = record.get(smiles_col, "")
            if smiles:
                matched.append((smiles, row_name))

    # Fallback: case-insensitive exact match if no exact match found
    if not matched:
        target_lower = target_name.lower()
        for record in data:
            row_name = record.get(iupac_col, "")
            if row_name and row_name.lower() == target_lower:
                smiles = record.get(smiles_col, "")
                if smiles:
                    matched.append((smiles, row_name))

    # Determine output file path
    if output_path.suffix.lower() == ".smi":
        final_output = output_path
    else:
        safe_name = sanitize_filename(target_name)
        final_output = output_path / f"{safe_name}.smi"

    final_output.parent.mkdir(parents=True, exist_ok=True)

    with open(final_output, "w", encoding="utf-8", newline="\n") as f:
        for smiles, name in matched:
            f.write(f"{smiles} {name}\n")

    if not matched:
        # Still write an (empty) file so the output path is observable
        result = {
            "status": "success",
            "output_path": str(final_output),
            "matched_count": 0,
            "IUPAC_Name": target_name,
            "warning": f"No rows matched IUPAC_Name='{target_name}'; wrote empty .smi file.",
        }
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(0)

    result = {
        "status": "success",
        "output_path": str(final_output),
        "matched_count": len(matched),
        "IUPAC_Name": target_name,
    }
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
