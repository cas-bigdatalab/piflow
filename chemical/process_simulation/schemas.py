"""Request and response models for process-simulation drafts."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class CreateSimulationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    configuration: dict[str, Any] = Field(default_factory=dict)


class SaveSimulationRequest(BaseModel):
    base_revision: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    configuration: dict[str, Any]


__all__ = ["CreateSimulationRequest", "SaveSimulationRequest"]
