from fastapi import APIRouter, Depends, Query

from infra.errors import ServiceError, raise_service_error
from schemas.user_schema import (
    AdminUpdateUserRequest,
    AssignRolesRequest,
    RoleCreateRequest,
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


@router.post("/users/{user_id}/update")
async def update_user_api(
    user_id: str,
    req: AdminUpdateUserRequest,
    context: dict = Depends(require_permission("users.edit")),
):
    try:
        return admin_service.update_user(
            user_id,
            nickname=req.nickname,
            unit=req.unit,
            email=req.email,
            remark=req.remark,
        )
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/users/{user_id}/assignRoles")
async def assign_roles_api(
    user_id: str,
    req: AssignRolesRequest,
    context: dict = Depends(require_permission("users.assign")),
):
    try:
        return admin_service.set_user_roles(user_id, req.role_ids)
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/users/{user_id}/setStatus")
async def update_user_status_api(
    user_id: str,
    req: UpdateUserStatusRequest,
    context: dict = Depends(require_permission("users.toggle")),
):
    try:
        return admin_service.set_user_status(user_id, req.enabled)
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/users/{user_id}/resetPassword")
async def reset_user_password_api(
    user_id: str,
    context: dict = Depends(require_permission("users.resetPwd")),
):
    try:
        return admin_service.reset_user_password(user_id)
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


@router.post("/roles/{role_id}/update")
async def update_role_api(
    role_id: str,
    req: RoleUpdateRequest,
    context: dict = Depends(require_permission("roles.edit")),
):
    try:
        return admin_service.update_role(
            role_id,
            role_name=req.role_name,
            description=req.description,
            permission_codes=req.permission_codes,
        )
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/roles/{role_id}/setStatus")
async def update_role_status_api(
    role_id: str,
    req: RoleStatusRequest,
    context: dict = Depends(require_permission("roles.toggle")),
):
    try:
        return admin_service.set_role_status(role_id, req.enabled)
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/roles/{role_id}/delete")
async def delete_role_api(
    role_id: str,
    context: dict = Depends(require_permission("roles.delete")),
):
    try:
        admin_service.delete_role(role_id)
    except ServiceError as exc:
        raise_service_error(exc)

    return {"message": "角色已删除"}
