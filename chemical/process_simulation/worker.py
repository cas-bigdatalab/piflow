"""One-shot worker for an isolated chemical simulation run.

The parent process sends the schema-5 executable JSON on stdin.  stdout is
reserved for exactly one JSON result; diagnostics and solver output go to
stderr so the parent can decode the result reliably.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import logging
import sys
import traceback


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )
    try:
        definition = json.load(sys.stdin)
        # Keep this import inside the worker.  The API process must not load
        # the native ThermoLib library before spawning task processes.
        from chemical.model import ChemicalFlowsheetExecutor

        # Third-party/native code may print diagnostics directly.  Keep stdout
        # machine-readable for the parent and route those diagnostics to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            result = ChemicalFlowsheetExecutor().execute(definition)
        # Preserve non-finite values for the parent listener's explicit audit;
        # Python's JSON decoder accepts these values on the receiving side.
        json.dump(result, sys.stdout, ensure_ascii=False, allow_nan=True)
        sys.stdout.write("\n")
        sys.stdout.flush()
        return 0
    except BaseException as exc:  # noqa: BLE001 - preserve worker diagnostics
        print(
            f"isolated simulation failed run_id={args.run_id}: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        traceback.print_exc(file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
