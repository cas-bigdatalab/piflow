from fastapi import Depends, HTTPException

from fastapi.security import OAuth2PasswordBearer

from repositories.role_repository import (
    get_user_permission_codes,
    get_user_roles,
)
from repositories.user_repository import get_user_by_user_id
from security.jwt_handler import verify_token
from security.permissions import ALL_PERMISSION_CODES


oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/api/piflow/v1/login"
)

oauth2_optional_scheme = OAuth2PasswordBearer(
    tokenUrl="/api/piflow/v1/login",
    auto_error=False,
)


def get_current_user(
    token: str = Depends(oauth2_scheme),
):
    try:
        payload = verify_token(token)

        return {
            "user_id": payload["user_id"],
            "user_name": payload["user_name"],
            "is_admin": payload["is_admin"],
        }

    except Exception:
        raise HTTPException(
            status_code=401,
            detail="Token无效",
        )


def get_optional_current_user(
    token: str | None = Depends(oauth2_optional_scheme),
):
    """未携带 token 或 token 无效时返回 None，用于兼容免登录的旧接口。"""
    if not token:
        return None
    try:
        payload = verify_token(token)
    except Exception:
        return None
    return {
        "user_id": payload["user_id"],
        "user_name": payload["user_name"],
        "is_admin": payload["is_admin"],
    }


def resolve_permissions(user: dict) -> list[str]:
    if int(user.get("is_admin") or 0) == 1:
        return list(ALL_PERMISSION_CODES)
    return get_user_permission_codes(user["user_id"])


def get_auth_context(
    token: str = Depends(oauth2_scheme),
) -> dict:
    """校验 token 并回查账号状态，供新增的 /account、/admin 接口使用。

    旧接口继续走 get_current_user（只验签），保持兼容。
    未携带 ver 的历史 token 不做版本校验，自然过期即可。
    """
    try:
        payload = verify_token(token)
    except Exception:
        raise HTTPException(status_code=401, detail="Token无效")

    user = get_user_by_user_id(payload["user_id"])
    if not user:
        raise HTTPException(status_code=401, detail="账号不存在或已注销")

    if user.get("closed_at"):
        raise HTTPException(status_code=401, detail="账号已注销")
    if not user.get("is_enabled"):
        raise HTTPException(status_code=401, detail="账号已停用")

    token_version = payload.get("ver")
    if token_version is not None and int(token_version) != int(user["token_version"]):
        raise HTTPException(status_code=401, detail="登录状态已失效，请重新登录")

    return {
        "user_id": user["user_id"],
        "user_name": user["username"],
        "nickname": user.get("nickname"),
        "is_admin": int(user.get("is_admin") or 0),
        "roles": get_user_roles(user["user_id"]),
        "permissions": resolve_permissions(user),
        "token_payload": payload,
    }


def require_permission(permission_code: str):
    """接口级权限校验：超级管理员直接放行，其余按角色权限码校验。"""

    def dependency(context: dict = Depends(get_auth_context)) -> dict:
        if context["is_admin"] == 1:
            return context
        if permission_code in context["permissions"]:
            return context
        raise HTTPException(status_code=403, detail="无权限访问")

    return dependency
