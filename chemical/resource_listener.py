from __future__ import annotations

from threading import RLock
from typing import Any

from piflow_engine.cn.piflow.core.runner_listener import RunnerListener
from piflow_engine.cn.piflow.core.runtime_context import JobContext, ProcessContext

from .resource_tracker import ChemicalResourceTracker
from .runtime_keys import (
    CHEMICAL_RESOURCE_RESERVATION_KEY,
    CHEMICAL_RUNTIME_METADATA_KEY,
)


class ChemicalResourceTrackingListener(RunnerListener):
    """Track local and remote Chemical software-dependent stops."""

    def __init__(self, tracker: ChemicalResourceTracker | None = None) -> None:
        self._tracker = tracker or ChemicalResourceTracker()
        self._active: dict[tuple[str, str], dict[str, Any]] = {}
        self._lock = RLock()

    def on_process_submitted(self, ctx: ProcessContext) -> None:
        return None

    def on_process_started(self, ctx: ProcessContext) -> None:
        return None

    def on_process_completed(self, ctx: ProcessContext) -> None:
        self._tracker.finish_process(
            process_id=str(ctx.get_process().pid()),
            status="COMPLETED",
        )

    def on_process_failed(self, ctx: ProcessContext, error: Exception) -> None:
        self._tracker.finish_process(
            process_id=str(ctx.get_process().pid()),
            status="FAILED",
            error_message=str(error),
        )

    def on_process_aborted(self, ctx: ProcessContext) -> None:
        self._tracker.finish_process(
            process_id=str(ctx.get_process().pid()),
            status="ABORTED",
            error_message="process aborted",
        )

    def on_job_initialized(self, ctx: JobContext) -> None:
        stop = ctx.get_stop_job().get_stop()
        metadata = getattr(stop, "piflow_runtime_metadata", None)
        if metadata:
            ctx.put(CHEMICAL_RUNTIME_METADATA_KEY, dict(metadata))

    def on_job_started(self, ctx: JobContext) -> None:
        metadata = ctx.get(CHEMICAL_RUNTIME_METADATA_KEY, None)
        if not metadata:
            return

        raw_requirements = metadata.get("resource_requirements")
        candidate_nodes = tuple(
            item for item in (metadata.get("candidate_nodes") or ())
            if isinstance(item, dict) and str(item.get("node_name", "")).strip()
        )
        if candidate_nodes:
            software_keys = tuple(
                dict.fromkeys(
                    str(item).strip()
                    for item in (metadata.get("required_software") or ())
                    if str(item).strip()
                )
            )
            bindings = ()
        else:
            software_keys = ()
        if candidate_nodes and not software_keys:
            return
        if not candidate_nodes:
            if raw_requirements is not None:
                bindings = tuple(
                    (str(item.get("node_name", "")), str(item.get("software_key", "")))
                    for item in raw_requirements
                    if isinstance(item, dict)
                )
            else:
                bindings = tuple(
                    (str(binding[0]), str(binding[1]))
                    for binding in (metadata.get("resource_bindings") or ())
                    if isinstance(binding, (list, tuple)) and len(binding) == 2
                )
            bindings = tuple(
                binding
                for binding in bindings
                if binding[0].strip() and binding[1].strip()
            )
        if not candidate_nodes and not bindings:
            return

        process_id, job_id = self._job_key(ctx)
        self._tracker.create_waiting_job(
            process_id=process_id,
            job_id=job_id,
            stop_name=str(ctx.get_stop_job().get_stop_name()),
            flow_name=str(metadata.get("flow_name") or ""),
            user_id=str(metadata.get("user_id") or ""),
            bindings=bindings,
            candidate_nodes=candidate_nodes,
            software_keys=software_keys,
        )
        if candidate_nodes:
            candidate_bindings = tuple(
                (
                    str(item["node_name"]),
                    software_keys,
                )
                for item in candidate_nodes
            )
            reservations = self._tracker.reserve_candidates_until_available(
                candidates=candidate_bindings,
            )
        else:
            reservations = self._tracker.reserve_until_available(bindings=bindings)
        try:
            selected_node = reservations[0][0]
            selected_server = next(
                (
                    str(item.get("server") or "").strip()
                    or _format_server(item.get("ip"), item.get("port"))
                )
                for item in candidate_nodes
                if str(item.get("node_name")) == selected_node
            ) if candidate_nodes else ""
            if candidate_nodes:
                started = self._tracker.start_candidate_job(
                    node_id=metadata["node_id"],
                    execution_server=selected_server,
                    process_id=process_id,
                    job_id=job_id,
                    bindings=reservations,
                )
            else:
                started = self._tracker.start_job(
                    process_id=process_id,
                    job_id=job_id,
                    stop_name=str(ctx.get_stop_job().get_stop_name()),
                    flow_name=str(metadata.get("flow_name") or ""),
                    user_id=str(metadata.get("user_id") or ""),
                    bindings=reservations,
                )
            if not started:
                raise RuntimeError("chemical running job was cancelled while waiting")
        except Exception:
            self._tracker.release_instances(
                instance_ids=(item[2] for item in reservations)
            )
            raise
        with self._lock:
            self._active[(process_id, job_id)] = {"bindings": reservations}
        ctx.put(
            CHEMICAL_RESOURCE_RESERVATION_KEY,
            {
                "bindings": reservations,
                "node_name": selected_node,
                "target_server": selected_server,
            },
        )

    def on_job_completed(self, ctx: JobContext) -> None:
        self._finish(ctx, status="COMPLETED")

    def on_job_failed(self, ctx: JobContext, error: Exception) -> None:
        self._finish(ctx, status="FAILED", error_message=str(error))

    def _finish(
        self,
        ctx: JobContext,
        *,
        status: str,
        error_message: str = "",
    ) -> None:
        with self._lock:
            self._active.pop(self._job_key(ctx), None)
        process_id, job_id = self._job_key(ctx)
        self._tracker.finish_job(
            process_id=process_id,
            job_id=job_id,
            status=status,
            error_message=error_message,
        )

    @staticmethod
    def _job_key(ctx: JobContext) -> tuple[str, str]:
        process_id = ctx.get_process_context().get_process().pid()
        job_id = ctx.get_stop_job().jid()
        return str(process_id), str(job_id)


def _format_server(ip: Any, port: Any) -> str:
    host = str(ip or "").strip()
    port_text = str(port or "").strip()
    return f"{host}:{port_text}" if host and port_text else ""
