from fastapi import HTTPException


class ServiceError(Exception):
    """业务异常：由 service 层抛出，路由层统一转换为 HTTP 响应。"""

    def __init__(self, message: str, status_code: int = 400, extra: dict | None = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.extra = extra or {}


def raise_service_error(exc: ServiceError) -> None:
    """转换为与现有接口一致的字符串 detail，前端展示方式不变。"""
    raise HTTPException(status_code=exc.status_code, detail=exc.message)
