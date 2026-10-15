"""Run the bundled Source -> Heater -> Flash JSON example.

This module is intentionally a thin command-line entry point.  The JSON
executor owns property-package assembly, operator construction, Arc
expansion, initialization, solving, and result extraction.  Keeping those
responsibilities out of this file makes it useful as a template for future
JSON-driven flowsheets.

Run from the project root with::

    python -m chemical.model.demo.source_heater_flash

An alternative flow definition can be supplied as the first argument::

    python -m chemical.model.demo.source_heater_flash path/to/flow.json

The module does not execute anything when imported.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Sequence

from ..json_executor import ChemicalFlowsheetExecutor


PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_FLOW_FILE = PROJECT_ROOT / "chemical" / "data" / "examples" / "source_heater_flash.json"


def load_flow_definition(path: str | Path) -> dict[str, Any]:
    """Load one JSON flow definition without building an IDAES model."""
    flow_path = Path(path).expanduser()
    try:
        text = flow_path.read_text(encoding="utf-8")
        definition = json.loads(text)
    except OSError as exc:
        raise RuntimeError(f"无法读取流程 JSON: {flow_path}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"流程 JSON 格式错误: {flow_path}: {exc}") from exc
    if not isinstance(definition, dict):
        raise RuntimeError(f"流程 JSON 顶层必须是对象: {flow_path}")
    return definition


def run_flow(path: str | Path = DEFAULT_FLOW_FILE) -> dict[str, Any]:
    """Execute a JSON-defined flow and return the executor result.

    The call is deliberately made only by the caller (normally ``main``), so
    importing this module remains side-effect free.  On Linux, IDAES runtime
    extensions and an NLP solver must be installed before calling this
    function.
    """
    definition = load_flow_definition(path)
    executor = ChemicalFlowsheetExecutor()
    return executor.execute(definition)


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="根据 JSON 构建并求解 Source -> Heater -> Flash 化工流程"
    )
    parser.add_argument(
        "flow_file",
        nargs="?",
        type=Path,
        default=DEFAULT_FLOW_FILE,
        help=f"流程 JSON 文件（默认: {DEFAULT_FLOW_FILE}）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; return a process exit code instead of calling exit()."""
    args = build_argument_parser().parse_args(argv)
    try:
        result = run_flow(args.flow_file)
    except Exception as exc:  # noqa: BLE001 - present a useful CLI failure
        print(f"流程执行失败: {exc}")
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("status") == "solved" else 2


if __name__ == "__main__":
    raise SystemExit(main())
