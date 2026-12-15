from fastapi import APIRouter, Depends, HTTPException, Query

from infra.errors import ServiceError, raise_service_error
from schemas.user_schema import (
    AdminUpdateUserRequest,
    AssignRolesRequest,
    ResetPasswordRequest,
    RoleCreateRequest,
    RoleDeleteRequest,
    RoleStatusRequest,
    RoleUpdateRequest,
    UpdateUserStatusRequest,
)
from security.auth_dependency import require_permission
from services import admin_service

router = APIRouter(prefix="/admin", tags=["User Management"])


@router.get("/users/list")
async def list_users_api(
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None, description="active/disabled/closed"),
    role_id: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    context: dict = Depends(require_permission("users.view")),
):
    if status is not None and status not in {"active", "disabled", "closed"}:
        raise HTTPException(
            status_code=400,
            detail="status 仅支持 active/disabled/closed",
        )

    return admin_service.list_users(
        keyword=keyword,
        status=status,
        role_id=role_id,
        page=page,
        page_size=page_size,
    )


@router.get("/users/detail/{user_id}")
async def get_user_api(
    user_id: str,
    context: dict = Depends(require_permission("users.view")),
):
    try:
        return admin_service.get_user_detail(user_id)
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/users/update")
async def update_user_api(
    req: AdminUpdateUserRequest,
    context: dict = Depends(require_permission("users.edit")),
):
    try:
        return admin_service.update_user(
            req.user_id,
            nickname=req.nickname,
            unit=req.unit,
            email=req.email,
            remark=req.remark,
        )
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/users/assignRoles")
async def assign_roles_api(
    req: AssignRolesRequest,
    context: dict = Depends(require_permission("users.assign")),
):
    try:
        return admin_service.set_user_roles(req.user_id, req.role_ids)
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/users/setStatus")
async def update_user_status_api(
    req: UpdateUserStatusRequest,
    context: dict = Depends(require_permission("users.toggle")),
):
    try:
        return admin_service.set_user_status(req.user_id, req.enabled)
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/users/resetPassword")
async def reset_user_password_api(
    req: ResetPasswordRequest,
    context: dict = Depends(require_permission("users.resetPwd")),
):
    try:
        return admin_service.reset_user_password(req.user_id)
    except ServiceError as exc:
        raise_service_error(exc)


@router.get("/permissions/list")
async def permission_catalog_api(
    context: dict = Depends(require_permission("roles.view")),
):
    return admin_service.get_permission_catalog()


@router.get("/roles/list")
async def list_roles_api(
    include_disabled: bool = Query(default=True),
    context: dict = Depends(require_permission("roles.view")),
):
    return admin_service.list_roles(include_disabled=include_disabled)


@router.post("/roles/create")
async def create_role_api(
    req: RoleCreateRequest,
    context: dict = Depends(require_permission("roles.create")),
):
    try:
        return admin_service.create_role(
            role_code=req.role_code,
            role_name=req.role_name,
            description=req.description,
            permission_codes=req.permission_codes,
        )
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/roles/update")
async def update_role_api(
    req: RoleUpdateRequest,
    context: dict = Depends(require_permission("roles.edit")),
):
    try:
        return admin_service.update_role(
            req.role_id,
            role_name=req.role_name,
            description=req.description,
            permission_codes=req.permission_codes,
        )
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/roles/setStatus")
async def update_role_status_api(
    req: RoleStatusRequest,
    context: dict = Depends(require_permission("roles.toggle")),
):
    try:
        return admin_service.set_role_status(req.role_id, req.enabled)
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/roles/delete")
async def delete_role_api(
    req: RoleDeleteRequest,
    context: dict = Depends(require_permission("roles.delete")),
):
    try:
        admin_service.delete_role(req.role_id)
    except ServiceError as exc:
        raise_service_error(exc)

    return {"message": "角色已删除"}
