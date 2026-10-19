from __future__ import annotations

import argparse
import shutil
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[4]
DATASET_DIR = REPO_ROOT / "workspace" / "dataset"


def run(dataset_path: str, output_path: str) -> Path:
    relative = str(dataset_path).strip().lstrip("/\\")
    source_path = (DATASET_DIR / relative).expanduser().resolve()
    if not source_path.exists() or not source_path.is_file():
        raise FileNotFoundError(f"dataset file not found under workspace/dataset: {relative}")

    output = Path(output_path).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, output)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Copy a dataset file from workspace/dataset to the engine-provided output path."
    )
    parser.add_argument("--dataset_path", required=True, help="数据集文件相对路径（相对 workspace/dataset 目录）")
    parser.add_argument("--output", required=True, help="引擎处理后的本地文件输出绝对路径")
    args = parser.parse_args()

    output = run(dataset_path=args.dataset_path, output_path=args.output)
    print(output)


if __name__ == "__main__":
    main()
