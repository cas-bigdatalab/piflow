from fastapi import Depends, HTTPException

from fastapi.security import OAuth2PasswordBearer

from security.jwt_handler import verify_token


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