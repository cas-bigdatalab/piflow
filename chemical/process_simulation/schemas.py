"""Request and response models for process-simulation drafts."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, model_validator


class CreateSimulationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    editor_json: dict[str, Any] | None = None
    property_config_json: dict[str, Any] | None = None
    # Temporary compatibility for clients predating editor_json.
    configuration: dict[str, Any] | None = None


class SaveSimulationRequest(BaseModel):
    base_revision: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    editor_json: dict[str, Any] | None = None
    property_config_json: dict[str, Any] | None = None
    # Legacy payload accepted while existing clients migrate to the split JSON contract.
    configuration: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_payload_contract(self):
        if self.editor_json is None and self.configuration is None:
            raise ValueError("editor_json and property_config_json are required")
        if self.editor_json is not None and self.property_config_json is None:
            raise ValueError("property_config_json is required with editor_json")
        return self


__all__ = ["CreateSimulationRequest", "SaveSimulationRequest"]
