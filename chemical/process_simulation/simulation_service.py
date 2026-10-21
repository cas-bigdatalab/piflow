"""Application service for process-simulation draft lifecycle."""
from __future__ import annotations

from typing import Any

from . import simulation_repository as repository


class RevisionConflict(Exception):
    def __init__(self, current: dict[str, Any]):
        self.current = current
        super().__init__("process simulation has changed; reload the latest revision")


def initialize_schema() -> None:
    repository.initialize_schema()


def create(*, owner_user_id: str, name: str, description: str,
           configuration: dict[str, Any]) -> dict[str, Any]:
    row = repository.create_simulation(
        owner_user_id=owner_user_id,
        name=name,
        description=description,
        configuration=configuration,
    )
    return {**row, "configuration": configuration}


def get_latest(*, simulation_id: str, owner_user_id: str) -> dict[str, Any] | None:
    row = repository.get_latest_simulation(
        simulation_id=simulation_id,
        owner_user_id=owner_user_id,
    )
    if row is None:
        return None
    row["configuration"] = row.pop("configuration_json")
    return row


def list_simulations(*, owner_user_id: str, keyword: str | None,
                     page: int, page_size: int) -> dict[str, Any]:
    return repository.list_simulations(
        owner_user_id=owner_user_id,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )


def save(*, simulation_id: str, owner_user_id: str, base_revision: int,
         name: str, description: str, configuration: dict[str, Any]) -> dict[str, Any]:
    row = repository.save_simulation(
        simulation_id=simulation_id,
        owner_user_id=owner_user_id,
        base_revision=base_revision,
        name=name,
        description=description,
        configuration=configuration,
    )
    if row is not None:
        return {**row, "configuration": configuration}
    current = get_latest(simulation_id=simulation_id, owner_user_id=owner_user_id)
    if current is None:
        raise KeyError("process simulation not found")
    raise RevisionConflict(current)


__all__ = [
    "RevisionConflict",
    "create",
    "get_latest",
    "initialize_schema",
    "list_simulations",
    "save",
]
