from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.data_connections import default_registry


def run(source_id: str, table_name: str, output_path: str) -> Path:
    normalized_source_id = str(source_id or "").strip()
    if not normalized_source_id:
        raise ValueError("source_id must not be empty")

    normalized_table_name = str(table_name or "").strip()
    if not normalized_table_name:
        raise ValueError("table_name must not be empty")

    output = Path(output_path).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(
        prefix="mysql_source_",
        dir=str(output.parent),
    ) as temp_dir:
        temporary_output = Path(temp_dir) / "data.csv"
        exported_path = default_registry.get("mysql").read_to_file(
            {},
            source_id=normalized_source_id,
            resource=normalized_table_name,
            target_path=temporary_output,
        )
        exported_path = Path(exported_path).expanduser().resolve()
        if not exported_path.exists() or not exported_path.is_file():
            raise FileNotFoundError(
                f"exported MySQL table file not found: {exported_path}"
            )
        shutil.copy2(exported_path, output)

    return output


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export a table from a registered MySQL source as a CSV file."
    )
    parser.add_argument("--source_id", required=True, help="MySQL source instance ID")
    parser.add_argument("--table_name", required=True, help="Table name in the fixed database")
    parser.add_argument("--output", required=True, help="Local CSV output path")
    args = parser.parse_args()

    output = run(
        source_id=args.source_id,
        table_name=args.table_name,
        output_path=args.output,
    )
    print(output)


if __name__ == "__main__":
    main()
