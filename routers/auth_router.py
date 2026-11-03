from fastapi import APIRouter, HTTPException, Depends
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBearer,
    OAuth2PasswordRequestForm,
)

from schemas.auth_schema import LoginRequest

from services.auth_service import login
from security.jwt_handler import verify_token

router = APIRouter(tags=["Authentication"])
token_scheme = HTTPBearer(auto_error=False)


@router.post("/login")
async def login_api(
    form_data: OAuth2PasswordRequestForm = Depends()
):
    result = login(
        username=form_data.username,
        password=form_data.password,
    )

    if not result:
        raise HTTPException(
            status_code=401,
            detail="用户名或密码错误",
        )

    return result


@router.get("/verify-token", response_model=bool)
async def verify_token_api(
    credentials: HTTPAuthorizationCredentials | None = Depends(token_scheme),
):
    """Return whether the supplied Bearer token is valid."""
    if credentials is None:
        return False

    try:
        payload = verify_token(credentials.credentials)
        payload["user_id"]
        payload["user_name"]
        payload["is_admin"]
    except Exception:
        return False

    return True
