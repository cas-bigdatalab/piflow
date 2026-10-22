"""Asynchronous chemical simulation execution with lifecycle callbacks."""
from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol

from chemical.model import ChemicalFlowsheetExecutor

from . import simulation_repository as repository

log = logging.getLogger(__name__)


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
        repository.update_simulation_run(
            run_id=context.run_id,
            status="failed",
            finished=True,
            result_json=result,
            solver_diagnostics_json=result.get("solver") if result else None,
            error_message=str(error),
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
            self._listener.on_run_submitted(context)
            self._executor.submit(self._execute, context)
            return context

    def _execute(self, context: SimulationRunContext) -> None:
        result = None
        try:
            self._listener.on_run_started(context)
            result = ChemicalFlowsheetExecutor().execute(context.executable_json)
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

    def shutdown(self) -> None:
        with self._lock:
            if not self._shutdown:
                self._shutdown = True
                self._executor.shutdown(wait=False, cancel_futures=True)


__all__ = [
    "SimulationRunContext", "SimulationRunListener", "DatabaseSimulationRunListener",
    "SimulationRunExecutor", "SimulationNotConverged",
]
