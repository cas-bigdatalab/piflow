from repositories.user_repository import (
    get_user_by_identifier,
)

from repositories.role_repository import (
    get_user_permission_codes,
    get_user_roles,
)

from security.password_handler import (
    verify_password,
)

from security import login_throttle

from security.jwt_handler import (
    create_access_token,
)

from security.permissions import ALL_PERMISSION_CODES

from infra.errors import ServiceError


def _token_version(user: dict) -> int:
    return int(user.get("token_version") or 1)


def build_login_payload(user: dict) -> dict:
    """登录成功响应：保留原有字段，仅追加角色与权限信息。"""
    is_admin = int(user.get("is_admin") or 0)

    token = create_access_token({
        "user_id": user["user_id"],
        "user_name": user["username"],
        "is_admin": is_admin,
        "ver": _token_version(user),
    })

    if is_admin == 1:
        permissions = list(ALL_PERMISSION_CODES)
    else:
        permissions = get_user_permission_codes(user["user_id"])

    roles = get_user_roles(user["user_id"])

    if user.get("closed_at"):
        status = "closed"
    elif not user.get("is_enabled"):
        status = "disabled"
    else:
        status = "active"

    return {
        "access_token": token,
        "token_type": "bearer",
        "user_id": user["user_id"],
        "user_name": user["username"],
        "username": user["username"],
        "nickname": user.get("nickname"),
        "email": user.get("email"),
        "unit": user.get("unit"),
        "status": status,
        "is_admin": is_admin,
        "roles": roles,
        "role_codes": [role["role_code"] for role in roles],
        "role_names": [role["role_name"] for role in roles],
        "permissions": permissions,
    }


def login(username: str, password: str):
    identifier = (username or "").strip()

    if not identifier or not password:
        return None

    remaining = login_throttle.locked_seconds(identifier)
    if remaining:
        raise ServiceError(
            f"登录失败次数过多，请 {remaining} 秒后重试",
            status_code=429,
            extra={"retry_after": remaining},
        )

    user = get_user_by_identifier(identifier)

    if not user or not verify_password(password, user["password_hash"]):
        locked = login_throttle.record_failure(identifier)
        if locked:
            raise ServiceError(
                f"登录失败次数过多，请 {locked} 秒后重试",
                status_code=429,
                extra={"retry_after": locked},
            )
        return None

    if user.get("closed_at"):
        raise ServiceError("账号已注销", status_code=403)

    if not user.get("is_enabled"):
        raise ServiceError("账号已停用，请联系管理员", status_code=403)

    login_throttle.clear(identifier)

    return build_login_payload(user)
