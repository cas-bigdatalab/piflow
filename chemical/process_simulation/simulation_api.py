"""HTTP routes for creating and saving process-simulation drafts."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from security.auth_dependency import get_current_user

from . import simulation_service
from .schemas import CreateSimulationRequest, SaveSimulationRequest


router = APIRouter(prefix="/chemical/process-simulations", tags=["process-simulations"])


@router.post("", status_code=201)
async def create_simulation(request: CreateSimulationRequest,
                           current_user=Depends(get_current_user)):
    return simulation_service.create(
        owner_user_id=current_user["user_id"],
        name=request.name,
        description=request.description,
        configuration=request.configuration,
    )


@router.put("/{simulation_id}")
async def save_simulation(simulation_id: str, request: SaveSimulationRequest,
                          current_user=Depends(get_current_user)):
    try:
        return simulation_service.save(
            simulation_id=simulation_id,
            owner_user_id=current_user["user_id"],
            base_revision=request.base_revision,
            name=request.name,
            description=request.description,
            configuration=request.configuration,
        )
    except simulation_service.RevisionConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": str(exc),
                "current_revision": exc.current["current_revision"],
                "latest": exc.current,
            },
        ) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


__all__ = ["router"]
