from fastapi import APIRouter, Depends

from infra.errors import ServiceError, raise_service_error
from repositories.user_repository import get_user_by_user_id
from schemas.user_schema import (
    ChangeEmailRequest,
    ChangePasswordRequest,
    CloseAccountRequest,
    UpdateProfileRequest,
)
from security.auth_dependency import get_auth_context
from services.user_service import (
    build_profile,
    change_account_email,
    change_account_password,
    check_account_closure,
    close_account,
    update_account_profile,
)

router = APIRouter(prefix="/account", tags=["User Management"])


def _current_profile(context: dict) -> dict:
    user = get_user_by_user_id(context["user_id"])
    if not user:
        raise ServiceError("账号不存在", status_code=404)
    return build_profile(user)


@router.get("/getProfile")
async def get_profile_api(
    context: dict = Depends(get_auth_context),
):
    return _current_profile(context)


@router.post("/updateProfile")
async def update_profile_api(
    req: UpdateProfileRequest,
    context: dict = Depends(get_auth_context),
):
    try:
        return update_account_profile(
            context["user_id"],
            nickname=req.nickname,
            unit=req.unit,
        )
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/changePassword")
async def change_password_api(
    req: ChangePasswordRequest,
    context: dict = Depends(get_auth_context),
):
    try:
        return change_account_password(
            context["user_id"],
            old_password=req.old_password,
            new_password=req.new_password,
        )
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/changeEmail")
async def change_email_api(
    req: ChangeEmailRequest,
    context: dict = Depends(get_auth_context),
):
    try:
        return change_account_email(
            context["user_id"],
            password=req.password,
            email=req.email,
        )
    except ServiceError as exc:
        raise_service_error(exc)


@router.get("/closureCheck")
async def closure_check_api(
    context: dict = Depends(get_auth_context),
):
    try:
        return check_account_closure(context["user_id"])
    except ServiceError as exc:
        raise_service_error(exc)


@router.post("/closeAccount")
async def close_account_api(
    req: CloseAccountRequest,
    context: dict = Depends(get_auth_context),
):
    try:
        close_account(context["user_id"], password=req.password)
    except ServiceError as exc:
        raise_service_error(exc)

    return {"message": "账号已注销"}
