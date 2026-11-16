"""Asynchronous chemical simulation execution with lifecycle callbacks."""
from __future__ import annotations

import logging
import json
import math
import os
import platform
import re
import selectors
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from chemical.model.thermolib_runtime import ThermoLibRuntime

from . import simulation_repository as repository

# The application installs handlers only on the ``flow`` logger and disables
# propagation from that logger.  Keep run diagnostics under this hierarchy so
# they are written to the configured API log and console.
log = logging.getLogger("flow.chemical.process_simulation.run_executor")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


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


class SimulationSubprocessFailed(RuntimeError):
    """Raised when the isolated simulation process cannot return a result."""

    def __init__(self, message: str, *, result: dict[str, Any] | None = None):
        super().__init__(message)
        self.result = result


def read_simulation_run_log(run_id: str, *, max_bytes: int = 2_000_000) -> dict[str, Any] | None:
    """Read one run log without exposing arbitrary filesystem paths."""
    if not re.fullmatch(r"RUN-[A-Z0-9]+", run_id):
        return None
    path = SimulationRunExecutor._run_log_path(run_id)
    if not path.is_file():
        return None
    size = path.stat().st_size
    truncated = size > max_bytes
    with path.open("rb") as log_file:
        if truncated:
            log_file.seek(-max_bytes, 2)
            content = log_file.read().decode("utf-8", errors="replace")
            content = "[日志过长，以下为末尾内容]\n" + content
        else:
            content = log_file.read().decode("utf-8", errors="replace")
    return {
        "content": content,
        "truncated": truncated,
        "size_bytes": size,
        "updated_at": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
    }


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
    """Owns background threads and runs each V5 flowsheet in a fresh process.

    The thread pool only performs orchestration and persistence.  ThermoLib and
    IDAES are loaded by ``chemical.process_simulation.worker`` inside a new
    interpreter for every run, so native singleton state cannot leak between
    component configurations.
    """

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
            result = self._execute_isolated(context)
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

    @staticmethod
    def _execute_isolated(context: SimulationRunContext) -> dict[str, Any]:
        """Execute one task in a clean interpreter and decode its JSON result."""
        payload = json.dumps(
            context.executable_json,
            ensure_ascii=False,
            allow_nan=False,
        )
        command = [
            sys.executable,
            "-m",
            "chemical.process_simulation.worker",
            "--run-id",
            context.run_id,
        ]
        environment = os.environ.copy()
        # The worker imports ThermoLib only after the new interpreter starts.
        # Do not pass a parent task's property binding into another task.
        environment.pop("THERMOLIB_PROPERTY_FILE", None)
        log_path = SimulationRunExecutor._run_log_path(context.run_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        started_at = time.monotonic()
        with log_path.open("w", encoding="utf-8", buffering=1) as run_log:
            SimulationRunExecutor._write_run_log_header(
                run_log, context=context, command=command
            )
            try:
                completed = SimulationRunExecutor._run_process_with_log(
                    command=command,
                    payload=payload,
                    environment=environment,
                    run_log=run_log,
                )
            except OSError as exc:
                run_log.write(
                    f"[{_utc_now()}] process start failed: "
                    f"{type(exc).__name__}: {exc}\n"
                )
                run_log.write(
                    f"===== SIMULATION RUN END exit_code=spawn-error "
                    f"elapsed_seconds={time.monotonic() - started_at:.3f} =====\n"
                )
                raise SimulationSubprocessFailed(
                    f"failed to start isolated simulation process: {exc}; "
                    f"log_file={log_path}"
                ) from exc

            elapsed = time.monotonic() - started_at
            if completed.stderr:
                log.info(
                    "isolated chemical run stderr: run_id=%s\\n%s",
                    context.run_id,
                    completed.stderr,
                )
            if completed.returncode != 0:
                detail = completed.stderr.strip() or completed.stdout.strip()
                run_log.write(
                    f"===== SIMULATION FAILED exit_code={completed.returncode} "
                    f"elapsed_seconds={elapsed:.3f} =====\n"
                )
                run_log.write(f"error_summary: {detail[-4000:]}\n")
                raise SimulationSubprocessFailed(
                    f"isolated simulation process exited with code "
                    f"{completed.returncode}: {detail[-4000:]}; "
                    f"log_file={log_path}"
                )
            try:
                result = json.loads(completed.stdout)
            except json.JSONDecodeError as exc:
                run_log.write(
                    f"===== SIMULATION FAILED invalid-result-json "
                    f"elapsed_seconds={elapsed:.3f} =====\n"
                )
                run_log.write(f"stdout_tail: {completed.stdout[-4000:]}\n")
                raise SimulationSubprocessFailed(
                    "isolated simulation process returned invalid JSON: "
                    f"{completed.stdout[-1000:]}; log_file={log_path}"
                ) from exc
            if not isinstance(result, dict):
                raise SimulationSubprocessFailed(
                    f"isolated simulation process returned a non-object result; "
                    f"log_file={log_path}"
                )
            run_log.write("===== SIMULATION RESULT =====\n")
            run_log.write(_json_for_log(result))
            run_log.write("\n")
            run_log.write(
                f"===== SIMULATION RUN END exit_code=0 "
                f"elapsed_seconds={elapsed:.3f} =====\n"
            )
            return result

    @staticmethod
    def _run_log_path(run_id: str) -> Path:
        configured = os.environ.get("CHEMICAL_SIMULATION_LOG_DIR")
        root = Path(configured).expanduser() if configured else Path(__file__).resolve().parents[1] / "logs"
        return root.resolve() / f"{run_id}.log"

    @staticmethod
    def _write_run_log_header(log_file, *, context: SimulationRunContext,
                              command: list[str]) -> None:
        log_file.write("===== SIMULATION RUN START =====\n")
        log_file.write(f"run_id: {context.run_id}\n")
        log_file.write(f"simulation_id: {context.simulation_id}\n")
        log_file.write(f"revision: {context.revision}\n")
        log_file.write(f"started_at: {_utc_now()}\n")
        log_file.write(f"worker_command: {' '.join(command)}\n")
        log_file.write("executable_json:\n")
        log_file.write(_json_for_log(context.executable_json))
        log_file.write("\n===== WORKER OUTPUT =====\n")

    @staticmethod
    def _run_process_with_log(*, command: list[str], payload: str,
                               environment: dict[str, str], run_log):
        process = None
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                # Do not depend on the directory from which uvicorn was
                # launched; the source checkout is the import root.
                cwd=str(Path(__file__).resolve().parents[2]),
                env=environment,
            )
            assert process.stdin is not None
            assert process.stdout is not None
            assert process.stderr is not None
            process.stdin.write(payload.encode("utf-8"))
            process.stdin.close()

            selector = selectors.DefaultSelector()
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            stdout_chunks: list[str] = []
            stderr_chunks: list[str] = []
            open_streams = 2
            while open_streams:
                for key, _ in selector.select(timeout=0.2):
                    chunk = key.fileobj.read1(8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                        open_streams -= 1
                        continue
                    decoded = chunk.decode("utf-8", errors="replace")
                    if key.data == "stdout":
                        stdout_chunks.append(decoded)
                    else:
                        stderr_chunks.append(decoded)
                        run_log.write(decoded)
                        run_log.flush()
            return subprocess.CompletedProcess(
                args=command,
                returncode=process.wait(),
                stdout="".join(stdout_chunks),
                stderr="".join(stderr_chunks),
            )
        finally:
            for stream in (getattr(process, "stdin", None),) if process else ():
                if stream and not stream.closed:
                    stream.close()

    def shutdown(self) -> None:
        with self._lock:
            if not self._shutdown:
                self._shutdown = True
                self._executor.shutdown(wait=False, cancel_futures=True)


__all__ = [
    "SimulationRunContext", "SimulationRunListener", "DatabaseSimulationRunListener",
    "SimulationRunExecutor", "SimulationNotConverged",
    "SimulationSubprocessFailed",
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
