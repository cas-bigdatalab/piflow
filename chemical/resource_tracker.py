from __future__ import annotations

from collections.abc import Iterable

from database.postgres import get_connection

from .node_repository import (
    change_running_bindings,
    finish_running_job,
    finish_process_running_jobs,
    recover_stale_running_jobs,
    start_running_jobs,
)


class ChemicalResourceTracker:
    """Persist execution-time software occupancy for Chemical nodes."""

    def reserve(self, *, bindings: Iterable[tuple[str, str]]) -> None:
        self._change(bindings=bindings, delta=1)

    def release(self, *, bindings: Iterable[tuple[str, str]]) -> None:
        self._change(bindings=bindings, delta=-1)

    def start_job(
        self,
        *,
        process_id: str,
        job_id: str,
        stop_name: str,
        flow_name: str,
        user_id: str,
        bindings: Iterable[tuple[str, str]],
    ) -> None:
        with get_connection() as connection:
            start_running_jobs(
                connection,
                process_id=process_id,
                job_id=job_id,
                stop_name=stop_name,
                flow_name=flow_name,
                user_id=user_id,
                bindings=bindings,
            )

    def finish_job(
        self,
        *,
        process_id: str,
        job_id: str,
        status: str,
        error_message: str = "",
    ) -> None:
        with get_connection() as connection:
            finish_running_job(
                connection,
                process_id=process_id,
                job_id=job_id,
                status=status,
                error_message=error_message,
            )

    def recover_stale_jobs(self) -> int:
        with get_connection() as connection:
            return recover_stale_running_jobs(connection)

    def finish_process(
        self,
        *,
        process_id: str,
        status: str,
        error_message: str = "",
    ) -> None:
        with get_connection() as connection:
            finish_process_running_jobs(
                connection,
                process_id=process_id,
                status=status,
                error_message=error_message,
            )

    @staticmethod
    def _change(
        *,
        bindings: Iterable[tuple[str, str]],
        delta: int,
    ) -> None:
        with get_connection() as connection:
            change_running_bindings(
                connection,
                bindings=bindings,
                delta=delta,
            )
