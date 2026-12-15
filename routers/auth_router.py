from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.responses import JSONResponse

from infra.errors import ServiceError, raise_service_error
from repositories.user_repository import get_user_by_user_id

from services.auth_service import login
from services.user_service import build_profile
from security.auth_dependency import get_auth_context
from security.jwt_handler import verify_token

router = APIRouter(tags=["Authentication"])


@router.post("/login")
async def login_api(
    form_data: OAuth2PasswordRequestForm = Depends()
):
    try:
        result = login(
            username=form_data.username,
            password=form_data.password,
        )
    except ServiceError as exc:
        raise_service_error(exc)

    if not result:
        raise HTTPException(
            status_code=401,
            detail="用户名或密码错误",
        )

    return result


@router.post("/logout")
async def logout_api():
    """JWT 无状态，服务端仅返回成功，前端清理本地凭据即可。"""
    return {"code": 200, "message": "已退出登录"}


@router.get("/me")
async def me_api(
    context: dict = Depends(get_auth_context),
):
    user = get_user_by_user_id(context["user_id"])
    if not user:
        raise HTTPException(status_code=401, detail="账号不存在或已注销")

    return build_profile(user)


@router.get("/verify-token")
async def verify_token_api(
    token: str | None = Query(default=None, description="待验证的 JWT Token"),
):
    """Return whether the supplied token is valid."""
    if not token:
        return JSONResponse(
            status_code=401,
            content={"code": 401, "message": "Token无效", "valid": False},
        )

    try:
        payload = verify_token(token)
        payload["user_id"]
        payload["user_name"]
        payload["is_admin"]
    except Exception:
        return JSONResponse(
            status_code=401,
            content={"code": 401, "message": "Token无效", "valid": False},
        )

    return {"code": 200, "message": "Token有效", "valid": True}
