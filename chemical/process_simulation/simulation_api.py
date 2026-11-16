"""HTTP routes for creating and saving process-simulation drafts."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query

from security.auth_dependency import get_current_user

from . import simulation_service
from .schemas import CreateSimulationRequest, SaveSimulationRequest


router = APIRouter(prefix="/chemical/process-simulations", tags=["Chemical Process Simulation"])


@router.get("")
def list_simulations(
    q: str | None = Query(default=None, description="按流程名称或描述搜索"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user=Depends(get_current_user),
):
    return simulation_service.list_simulations(
        owner_user_id=current_user["user_id"],
        keyword=q,
        page=page,
        page_size=page_size,
    )


@router.get("/runs/history")
def list_run_history(
    q: str | None = Query(default=None, description="按运行编号、流程名称或描述搜索"),
    status: str | None = Query(
        default=None,
        pattern="^(all|queued|running|succeeded|failed|cancelled)$",
        description="运行状态",
    ),
    simulation_id: str | None = Query(default=None, description="模拟任务 ID"),
    from_date: date | None = Query(default=None, description="提交日期起始，包含当天"),
    to_date: date | None = Query(default=None, description="提交日期结束，包含当天"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user=Depends(get_current_user),
):
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must not be after to_date")
    return simulation_service.list_run_history(
        owner_user_id=current_user["user_id"],
        keyword=q,
        status=None if status == "all" else status,
        simulation_id=simulation_id,
        from_date=from_date,
        to_date=to_date,
        page=page,
        page_size=page_size,
    )


@router.post("", status_code=201)
def create_simulation(request: CreateSimulationRequest,
                      current_user=Depends(get_current_user)):
    return simulation_service.create(
        owner_user_id=current_user["user_id"],
        name=request.name,
        description=request.description,
        editor_json=request.editor_json,
        property_config_json=request.property_config_json,
        configuration=request.configuration,
    )


@router.get("/{simulation_id}")
def get_simulation(simulation_id: str, current_user=Depends(get_current_user)):
    result = simulation_service.get_latest(
        simulation_id=simulation_id,
        owner_user_id=current_user["user_id"],
    )
    if result is None:
        raise HTTPException(status_code=404, detail="process simulation not found")
    return result


@router.post("/{simulation_id}/run", status_code=202)
def run_simulation(simulation_id: str, current_user=Depends(get_current_user)):
    try:
        return simulation_service.run_current(
            simulation_id=simulation_id,
            owner_user_id=current_user["user_id"],
        )
    except simulation_service.SimulationNotExecutable as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": str(exc),
                "revision": exc.revision,
                "conversion_status": exc.status,
                "conversion_error": exc.error,
            },
        ) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/{simulation_id}", status_code=204)
def delete_simulation(simulation_id: str, current_user=Depends(get_current_user)):
    try:
        simulation_service.delete(
            simulation_id=simulation_id,
            owner_user_id=current_user["user_id"],
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{simulation_id}/runs")
def list_simulation_runs(
    simulation_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    current_user=Depends(get_current_user),
):
    return simulation_service.list_runs(
        simulation_id=simulation_id,
        owner_user_id=current_user["user_id"],
        limit=limit,
    )


@router.get("/{simulation_id}/runs/{run_id}")
def get_simulation_run(simulation_id: str, run_id: str,
                       current_user=Depends(get_current_user)):
    result = simulation_service.get_run(
        simulation_id=simulation_id,
        run_id=run_id,
        owner_user_id=current_user["user_id"],
    )
    if result is None:
        raise HTTPException(status_code=404, detail="simulation run not found")
    return result


@router.get("/{simulation_id}/runs/{run_id}/log")
def get_simulation_run_log(simulation_id: str, run_id: str,
                           current_user=Depends(get_current_user)):
    result = simulation_service.get_run_log(
        simulation_id=simulation_id,
        run_id=run_id,
        owner_user_id=current_user["user_id"],
    )
    if result is None:
        raise HTTPException(status_code=404, detail="simulation run not found")
    return result


@router.delete("/{simulation_id}/runs/{run_id}", status_code=204)
def delete_simulation_run(simulation_id: str, run_id: str,
                          current_user=Depends(get_current_user)):
    try:
        simulation_service.delete_run(
            simulation_id=simulation_id,
            run_id=run_id,
            owner_user_id=current_user["user_id"],
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/{simulation_id}")
def save_simulation(simulation_id: str, request: SaveSimulationRequest,
                    current_user=Depends(get_current_user)):
    try:
        return simulation_service.save(
            simulation_id=simulation_id,
            owner_user_id=current_user["user_id"],
            base_revision=request.base_revision,
            name=request.name,
            description=request.description,
            editor_json=request.editor_json,
            property_config_json=request.property_config_json,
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
