from psycopg2 import errors as pg_errors

from infra.config_loader import get_settings

from repositories.role_repository import (
    bind_default_role,
    get_user_permission_codes,
    get_user_roles,
)
from repositories.user_repository import (
    close_user,
    count_active_admins_excluding,
    count_running_flow_runs,
    count_started_schedule_jobs,
    get_user_by_email,
    get_user_by_user_id,
    get_user_by_username,
    insert_user,
    is_valid_email,
    normalize_email,
    update_user_password,
    update_user_profile,
    username_exists,
)

from security.auth_dependency import resolve_permissions
from security.jwt_handler import create_access_token
from security.password_handler import (
    hash_password,
    verify_password,
)
from security.password_policy import validate_password
from security.permissions import MEMBER_ROLE_CODE, SUPER_ADMIN_ROLE_CODE

from infra.errors import ServiceError


def user_status(user: dict) -> str:
    if user.get("closed_at"):
        return "closed"
    if not user.get("is_enabled"):
        return "disabled"
    return "active"


def is_locked_default_user(user_id: str) -> bool:
    """兼容期保护：默认管理员账号禁止停用/注销/重置密码。"""
    settings = get_settings()
    if not settings.auth.compat_lock_default_user:
        return False

    default_user = get_user_by_username(settings.default_user.name)
    return bool(default_user) and default_user["user_id"] == user_id


def is_admin_like(user: dict) -> bool:
    if int(user.get("is_admin") or 0) == 1:
        return True
    return any(
        role["role_code"] == SUPER_ADMIN_ROLE_CODE
        for role in get_user_roles(user["user_id"])
    )


def build_profile(user: dict) -> dict:
    roles = get_user_roles(user["user_id"])

    return {
        "user_id": user["user_id"],
        "username": user["username"],
        "nickname": user.get("nickname"),
        "email": user.get("email"),
        "unit": user.get("unit"),
        "is_admin": int(user.get("is_admin") or 0),
        "status": user_status(user),
        "closed_at": user.get("closed_at"),
        "agreement_version": user.get("agreement_version"),
        "create_time": user.get("create_time"),
        "password_changed_at": user.get("password_changed_at"),
        "roles": roles,
        "role_codes": [role["role_code"] for role in roles],
        "permissions": resolve_permissions(user),
    }


def register_user(
    username: str,
    password: str,
    email: str | None = None,
    nickname: str | None = None,
    unit: str | None = None,
    agreement_version: str | None = None,
):
    username = (username or "").strip()
    if not username:
        raise ServiceError("用户名不能为空")
    if len(username) > 64:
        raise ServiceError("用户名长度不能超过 64 个字符")

    # 邮箱选填：填写时校验格式与唯一性，未填写则存 NULL
    email = normalize_email(email) or None
    if email:
        if not is_valid_email(email):
            raise ServiceError("邮箱格式不正确")

    if username_exists(username):
        raise ServiceError("用户名已存在")

    if email and get_user_by_email(email):
        raise ServiceError("邮箱已被注册")

    try:
        validate_password(password, username=username, email=email)
    except ValueError as exc:
        raise ServiceError(str(exc))

    password_hash = hash_password(password)

    try:
        row = insert_user(
            username=username,
            password_hash=password_hash,
            nickname=(nickname or "").strip() or username,
            email=email,
            unit=(unit or "").strip() or None,
            agreement_version=agreement_version,
        )
    except pg_errors.UniqueViolation:
        raise ServiceError("用户名或邮箱已被注册")

    bind_default_role(row["user_id"], MEMBER_ROLE_CODE)

    return {
        "user_id": row["user_id"],
        "username": username,
        "email": email,
    }


def get_username_by_user_id(user_id: str):
    user = get_user_by_user_id(user_id)

    if not user:
        return None

    return user["username"]


def get_user_id_by_username(username: str):
    user = get_user_by_username(username)

    if not user:
        return None

    return user["user_id"]


def init_default_user():
    settings = get_settings()
    user = settings.default_user

    name = user.name
    password = user.password
    nickname = user.nickname

    exist_user = get_user_by_username(name)

    if exist_user:
        return

    # 默认账号初始化绕过密码策略（admin123 不满足强度要求）
    password_hash = hash_password(password)

    insert_user(
        username=name,
        password_hash=password_hash,
        nickname=nickname,
        is_admin=1,
    )


def _issue_token(user: dict, token_version: int) -> str:
    return create_access_token({
        "user_id": user["user_id"],
        "user_name": user["username"],
        "is_admin": int(user.get("is_admin") or 0),
        "ver": token_version,
    })


def _require_user(user_id: str) -> dict:
    user = get_user_by_user_id(user_id)
    if not user:
        raise ServiceError("账号不存在", status_code=404)
    return user


def update_account_profile(
    user_id: str,
    nickname: str | None = None,
    unit: str | None = None,
) -> dict:
    _require_user(user_id)

    if nickname is not None:
        nickname = nickname.strip()
        # 空串视为“不修改”，避免前端表单原样提交时报错
        if not nickname:
            nickname = None
        elif len(nickname) > 128:
            raise ServiceError("显示名称长度不能超过 128 个字符")

    if unit is not None:
        unit = unit.strip()
        if len(unit) > 120:
            raise ServiceError("所属单位长度不能超过 120 个字符")

    update_user_profile(user_id, nickname=nickname, unit=unit)

    return build_profile(_require_user(user_id))


def change_account_password(
    user_id: str,
    old_password: str,
    new_password: str,
) -> dict:
    user = _require_user(user_id)

    if not verify_password(old_password or "", user["password_hash"]):
        raise ServiceError("原密码不正确")

    if old_password == new_password:
        raise ServiceError("新密码不能与原密码相同")

    try:
        validate_password(
            new_password,
            username=user["username"],
            email=user.get("email"),
        )
    except ValueError as exc:
        raise ServiceError(str(exc))

    token_version = update_user_password(user_id, hash_password(new_password))

    token = _issue_token(user, token_version or int(user.get("token_version") or 1) + 1)

    return {
        "access_token": token,
        "token_type": "bearer",
        "message": "密码修改成功",
    }


def change_account_email(user_id: str, password: str, email: str) -> dict:
    user = _require_user(user_id)

    if not verify_password(password or "", user["password_hash"]):
        raise ServiceError("密码不正确")

    email = normalize_email(email)
    if not email:
        raise ServiceError("邮箱不能为空")
    if not is_valid_email(email):
        raise ServiceError("邮箱格式不正确")

    exist_user = get_user_by_email(email)
    if exist_user and exist_user["user_id"] != user_id:
        raise ServiceError("邮箱已被其他账号使用")

    update_user_profile(user_id, email=email)

    return build_profile(_require_user(user_id))


def check_account_closure(user_id: str) -> dict:
    user = _require_user(user_id)
    blocks: list[dict] = []

    if is_locked_default_user(user_id):
        blocks.append({
            "code": "default_admin",
            "label": "默认管理员账号不允许注销",
            "count": 1,
        })

    if is_admin_like(user) and count_active_admins_excluding(user_id) == 0:
        blocks.append({
            "code": "last_admin",
            "label": "当前账号是最后一名管理员，请先指定其他管理员",
            "count": 1,
        })

    running = count_running_flow_runs(user_id)
    if running:
        blocks.append({
            "code": "running_tasks",
            "label": "存在运行中或排队中的 DAG 任务",
            "count": running,
        })

    schedules = count_started_schedule_jobs(user_id)
    if schedules:
        blocks.append({
            "code": "active_schedules",
            "label": "存在启用中的定时任务",
            "count": schedules,
        })

    return {
        "can_close": not blocks,
        "blocks": blocks,
    }


def close_account(user_id: str, password: str) -> None:
    user = _require_user(user_id)

    if not verify_password(password or "", user["password_hash"]):
        raise ServiceError("密码不正确")

    if is_locked_default_user(user_id):
        raise ServiceError("默认管理员账号不允许注销", status_code=403)

    result = check_account_closure(user_id)
    if not result["can_close"]:
        detail = "、".join(
            f"{item['label']}（{item['count']}）" for item in result["blocks"]
        )
        raise ServiceError(
            f"存在未处理事项，暂时无法注销：{detail}",
            status_code=400,
            extra={"blocks": result["blocks"]},
        )

    close_user(user_id)
