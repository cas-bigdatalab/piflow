"""Asynchronous chemical simulation execution with lifecycle callbacks."""
from __future__ import annotations

import logging
import json
import math
import os
import platform
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol

from chemical.model import ChemicalFlowsheetExecutor
from chemical.model.thermolib_runtime import ThermoLibRuntime

from . import simulation_repository as repository

# The application installs handlers only on the ``flow`` logger and disables
# propagation from that logger.  Keep run diagnostics under this hierarchy so
# they are written to the configured API log and console.
log = logging.getLogger("flow.chemical.process_simulation.run_executor")


def _json_for_log(value: Any) -> str:
    """Return the complete JSON payload for temporary test diagnostics."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, default=str)


def _runtime_diagnostics() -> dict[str, Any]:
    """Collect process-local runtime information without changing configuration."""
    runtime = ThermoLibRuntime()

    def safe_path(getter) -> str | None:
        try:
            return str(getter())
        except Exception as exc:  # Diagnostics must never block task submission.
            return f"<unavailable: {type(exc).__name__}: {exc}>"

    return {
        "pid": os.getpid(),
        "thread": threading.current_thread().name,
        "python": sys.version,
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "cwd": os.getcwd(),
        "thermolib_root": str(runtime.root),
        "ipopt_path": safe_path(runtime.solver_path),
        "thermolib_library": safe_path(runtime.library_path),
        "thermolib_property_file": os.environ.get("THERMOLIB_PROPERTY_FILE"),
        "path": os.environ.get("PATH"),
        "ld_library_path": os.environ.get("LD_LIBRARY_PATH"),
    }


def _log_execution_context(*, phase: str, context: "SimulationRunContext") -> None:
    definition = context.executable_json
    runtime_message = (
        f"chemical run {phase}: run_id={context.run_id} "
        f"simulation_id={context.simulation_id} revision={context.revision} "
        f"solver=ipopt initialize=True tee=False runtime={_runtime_diagnostics()}"
    )
    print(runtime_message, flush=True)
    log.info(
        "%s",
        runtime_message,
    )
    executable_message = (
        f"chemical run {phase} executable_json BEGIN run_id={context.run_id}\n"
        f"{_json_for_log(definition)}\n"
        f"chemical run {phase} executable_json END run_id={context.run_id}"
    )
    print(executable_message, flush=True)
    log.info(
        "%s",
        executable_message,
    )


@dataclass(frozen=True)
class SimulationRunContext:
    run_id: str
    simulation_id: str
    revision: int
    executable_json: dict[str, Any]


class SimulationNotConverged(RuntimeError):
    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__("flowsheet did not converge")
        self.result = result


class SimulationRunListener(Protocol):
    def on_run_submitted(self, context: SimulationRunContext) -> None: ...
    def on_run_started(self, context: SimulationRunContext) -> None: ...
    def on_run_completed(self, context: SimulationRunContext, result: dict[str, Any]) -> None: ...
    def on_run_failed(self, context: SimulationRunContext, error: Exception,
                      result: dict[str, Any] | None = None) -> None: ...


class DatabaseSimulationRunListener:
    """Persist the four lifecycle events, mirroring ProcessImpl's listener contract."""

    def on_run_submitted(self, context: SimulationRunContext) -> None:
        repository.create_simulation_run(
            run_id=context.run_id, simulation_id=context.simulation_id, revision=context.revision
        )

    def on_run_started(self, context: SimulationRunContext) -> None:
        repository.update_simulation_run(run_id=context.run_id, status="running", started=True)

    def on_run_completed(self, context: SimulationRunContext, result: dict[str, Any]) -> None:
        non_finite = _non_finite_paths(result)
        # Audit paths describe expressions that could not be evaluated during
        # diagnostics; they are not non-finite JSON values by themselves. Keep
        # them in result_json as warnings, but do not override a solved status.
        if non_finite:
            paths = sorted(set(non_finite))
            message = "non-finite values in solver result: " + ", ".join(paths[:20])
            repository.update_simulation_run(
                run_id=context.run_id,
                status="failed",
                finished=True,
                result_json=result,
                solver_diagnostics_json={
                    "solver": result.get("solver"),
                    "non_finite_values": paths,
                },
                error_message=message,
            )
            return
        repository.update_simulation_run(
            run_id=context.run_id,
            status="succeeded" if result.get("status") == "solved" else "failed",
            finished=True,
            result_json=result,
            solver_diagnostics_json=result.get("solver"),
            error_message=None if result.get("status") == "solved" else "flowsheet did not converge",
        )

    def on_run_failed(self, context: SimulationRunContext, error: Exception,
                      result: dict[str, Any] | None = None) -> None:
        try:
            repository.update_simulation_run(
                run_id=context.run_id,
                status="failed",
                finished=True,
                result_json=result,
                solver_diagnostics_json=result.get("solver") if result else None,
                error_message=str(error),
            )
        except Exception as persist_error:
            log.exception("failed to persist simulation result JSON; saving failure status only")
            repository.update_simulation_run(
                run_id=context.run_id,
                status="failed",
                finished=True,
                error_message=f"{error}; additionally failed to persist result JSON: {persist_error}",
            )


class SimulationRunExecutor:
    """Owns background threads and executes one complete V5 flowsheet per task."""

    def __init__(self, *, listener: SimulationRunListener | None = None,
                 max_workers: int = 2) -> None:
        self._listener = listener or DatabaseSimulationRunListener()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="chemical-run")
        self._shutdown = False
        self._lock = threading.Lock()

    def submit(self, *, simulation_id: str, revision: int,
               executable_json: dict[str, Any]) -> SimulationRunContext:
        with self._lock:
            if self._shutdown:
                raise RuntimeError("simulation run executor is shut down")
            context = SimulationRunContext(
                run_id=f"RUN-{uuid.uuid4().hex[:16].upper()}",
                simulation_id=simulation_id,
                revision=revision,
                executable_json=executable_json,
            )
            _log_execution_context(phase="submitted", context=context)
            self._listener.on_run_submitted(context)
            self._executor.submit(self._execute, context)
            return context

    def _execute(self, context: SimulationRunContext) -> None:
        result = None
        try:
            self._listener.on_run_started(context)
            _log_execution_context(phase="starting", context=context)
            result = ChemicalFlowsheetExecutor().execute(context.executable_json)
            returned_message = (
                f"chemical run execution returned: run_id={context.run_id} "
                f"status={result.get('status') if isinstance(result, dict) else None} "
                f"result={_json_for_log(result)}"
            )
            print(returned_message, flush=True)
            log.info("%s", returned_message)
            if result.get("status") != "solved":
                raise SimulationNotConverged(result)
            self._listener.on_run_completed(context, result)
        except Exception as error:
            log.exception("chemical simulation run failed: %s", context.run_id)
            try:
                self._listener.on_run_failed(
                    context, error, getattr(error, "result", result)
                )
            except Exception:
                log.exception("failed to persist chemical simulation failure: %s", context.run_id)
                try:
                    repository.update_simulation_run(
                        run_id=context.run_id,
                        status="failed",
                        finished=True,
                        error_message=f"{type(error).__name__}: {error}",
                    )
                except Exception:
                    log.exception("failed to persist terminal status for run: %s", context.run_id)

    def shutdown(self) -> None:
        with self._lock:
            if not self._shutdown:
                self._shutdown = True
                self._executor.shutdown(wait=False, cancel_futures=True)


__all__ = [
    "SimulationRunContext", "SimulationRunListener", "DatabaseSimulationRunListener",
    "SimulationRunExecutor", "SimulationNotConverged",
]


def _non_finite_paths(value: Any, path: str = "result") -> list[str]:
    if isinstance(value, float) and not math.isfinite(value):
        return [path]
    if isinstance(value, dict):
        return [nested for key, item in value.items()
                for nested in _non_finite_paths(item, f"{path}.{key}")]
    if isinstance(value, (list, tuple)):
        return [nested for index, item in enumerate(value)
                for nested in _non_finite_paths(item, f"{path}[{index}]")]
    return []
