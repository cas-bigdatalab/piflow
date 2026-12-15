from fastapi import (
    APIRouter,
    HTTPException,
)

from infra.errors import ServiceError, raise_service_error
from schemas.user_schema import (
    RegisterUserRequest,
)

from services.user_service import (
    register_user,
)

router = APIRouter(tags=["User Management"])


@router.post("/register")
async def register_api(
    req: RegisterUserRequest,
):
    try:
        result = register_user(
            username=req.username,
            password=req.password,
            email=req.email,
            nickname=req.nickname,
            unit=req.unit,
            agreement_version=req.agreement_version,
        )

        return {
            "message": "注册成功",
            "data": result,
        }

    except ServiceError as exc:
        raise_service_error(exc)

    except ValueError as e:
        raise HTTPException(
            status_code=400,
            detail=str(e),
        )

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="注册失败",
        )
