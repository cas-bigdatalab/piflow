from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

from database.postgres import get_connection

from .node_repository import (
    change_running_bindings,
    finish_running_job,
    finish_process_running_jobs,
    recover_stale_running_jobs,
    create_waiting_jobs,
    start_candidate_running_jobs,
    start_running_jobs,
    try_reserve_candidate_instances,
    try_reserve_software_instances,
    release_software_instance,
)


class ChemicalResourceTracker:
    """Persist execution-time software occupancy for Chemical nodes."""

    def reserve(self, *, bindings: Iterable[tuple[str, str]]) -> None:
        self._change(bindings=bindings, delta=1)

    def reserve_until_available(
        self,
        *,
        bindings: Iterable[tuple[str, str]],
        poll_interval_seconds: float = 1.0,
    ) -> tuple[tuple[str, str, int], ...]:
        """Wait until all requested software resources can be reserved."""
        normalized = tuple(bindings)
        while True:
            with get_connection() as connection:
                rows = try_reserve_software_instances(
                    connection,
                    bindings=normalized,
                )
            if rows is not None:
                return tuple(
                    (str(row["node_name"]), str(row["software_key"]), int(row["id"]))
                    for row in rows
                )
            time.sleep(max(float(poll_interval_seconds), 0.05))

    def release_instances(self, *, instance_ids: Iterable[int]) -> None:
        with get_connection() as connection:
            for instance_id in instance_ids:
                release_software_instance(connection, instance_id=int(instance_id))

    def reserve_candidates_until_available(
        self,
        *,
        candidates: Iterable[tuple[str, Iterable[str]]],
        poll_interval_seconds: float = 1.0,
    ) -> tuple[tuple[str, str, int], ...]:
        normalized = tuple((str(node), tuple(software)) for node, software in candidates)
        while True:
            with get_connection() as connection:
                rows = try_reserve_candidate_instances(
                    connection,
                    candidates=normalized,
                )
            if rows is not None:
                return tuple(
                    (str(row["node_name"]), str(row["software_key"]), int(row["id"]))
                    for row in rows
                )
            time.sleep(max(float(poll_interval_seconds), 0.05))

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
        bindings: Iterable[tuple[str, str, int]],
    ) -> bool:
        with get_connection() as connection:
            return start_running_jobs(
                connection,
                process_id=process_id,
                job_id=job_id,
                bindings=bindings,
            )

    def start_candidate_job(
        self,
        *,
        node_id: str,
        execution_server: str,
        process_id: str,
        job_id: str,
        bindings: Iterable[tuple[str, str, int]],
    ) -> bool:
        with get_connection() as connection:
            return start_candidate_running_jobs(
                connection,
                node_id=node_id,
                execution_server=execution_server,
                process_id=process_id,
                job_id=job_id,
                bindings=bindings,
            )

    def create_waiting_job(
        self,
        *,
        process_id: str,
        job_id: str,
        stop_name: str,
        flow_name: str,
        user_id: str,
        bindings: Iterable[tuple[str, str]],
        candidate_nodes: Iterable[dict[str, Any]] = (),
        software_keys: Iterable[str] = (),
    ) -> None:
        with get_connection() as connection:
            create_waiting_jobs(
                connection,
                process_id=process_id,
                job_id=job_id,
                stop_name=stop_name,
                flow_name=flow_name,
                user_id=user_id,
                bindings=bindings,
                candidate_nodes=candidate_nodes,
                software_keys=software_keys,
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
