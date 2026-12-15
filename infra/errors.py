from fastapi import HTTPException


class ServiceError(Exception):
    """业务异常：由 service 层抛出，路由层统一转换为 HTTP 响应。"""

    def __init__(self, message: str, status_code: int = 400, extra: dict | None = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.extra = extra or {}


def raise_service_error(exc: ServiceError) -> None:
    """转换为与现有接口一致的字符串 detail，前端展示方式不变。

    extra 中若带 retry_after，会写入 Retry-After 响应头，便于前端做倒计时。
    """
    headers = None
    retry_after = exc.extra.get("retry_after")
    if isinstance(retry_after, int) and retry_after > 0:
        headers = {"Retry-After": str(retry_after)}

    raise HTTPException(
        status_code=exc.status_code,
        detail=exc.message,
        headers=headers,
    )
