import re
import secrets
import string

from repositories import role_repository as role_repo
from repositories.user_repository import (
    count_active_admins_excluding,
    get_user_by_email,
    get_user_by_user_id,
    is_valid_email,
    list_users as list_users_repo,
    normalize_email,
    set_user_enabled,
    update_user_password,
    update_user_profile,
)
from security.password_handler import hash_password
from security.permissions import (
    ALL_PERMISSION_CODES,
    PERMISSION_GROUPS,
    PERMISSION_NAME_MAP,
    SUPER_ADMIN_ROLE_CODE,
    is_valid_permission_code,
)
from security.password_policy import MIN_CATEGORIES
from infra.errors import ServiceError
from services.user_service import (
    is_admin_like,
    is_locked_default_user,
    user_status,
)

ROLE_CODE_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{1,63}$")

_PASSWORD_ALPHABET = string.ascii_letters + string.digits + "!@#$%^&*"


def _unique_password(length: int = 12) -> str:
    while True:
        password = "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))
        categories = sum([
            any(ch.islower() for ch in password),
            any(ch.isupper() for ch in password),
            any(ch.isdigit() for ch in password),
            any(not ch.isalnum() for ch in password),
        ])
        if categories >= MIN_CATEGORIES:
            return password


def _require_user(user_id: str) -> dict:
    user = get_user_by_user_id(user_id)
    if not user:
        raise ServiceError("用户不存在", status_code=404)
    return user


def _serialize_user(user: dict, roles: list[dict]) -> dict:
    return {
        "user_id": user["user_id"],
        "username": user["username"],
        "nickname": user.get("nickname"),
        "email": user.get("email"),
        "unit": user.get("unit"),
        "is_admin": int(user.get("is_admin") or 0),
        "is_enabled": int(user.get("is_enabled") or 0),
        "status": user_status(user),
        "closed_at": user.get("closed_at"),
        "remark": user.get("remark"),
        "roles": roles,
        "role_codes": [role["role_code"] for role in roles],
        "create_time": user.get("create_time"),
        "update_time": user.get("update_time"),
        "password_changed_at": user.get("password_changed_at"),
    }


def list_users(
    *,
    keyword: str | None = None,
    status: str | None = None,
    role_id: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    page = max(1, page)
    page_size = min(100, max(1, page_size))

    result = list_users_repo(
        keyword=keyword,
        status=status,
        role_id=role_id,
        page=page,
        page_size=page_size,
    )

    roles_map = role_repo.get_roles_for_users(
        [item["user_id"] for item in result["items"]]
    )

    return {
        "total": result["total"],
        "page": page,
        "page_size": page_size,
        "items": [
            _serialize_user(item, roles_map.get(item["user_id"], []))
            for item in result["items"]
        ],
    }


def get_user_detail(user_id: str) -> dict:
    user = _require_user(user_id)
    roles = role_repo.get_user_roles(user_id)

    detail = _serialize_user(user, roles)
    detail["permissions"] = (
        list(ALL_PERMISSION_CODES)
        if int(user.get("is_admin") or 0) == 1
        else role_repo.get_user_permission_codes(user_id)
    )
    return detail


def update_user(user_id: str, *, nickname=None, unit=None, email=None, remark=None) -> dict:
    _require_user(user_id)

    if nickname is not None:
        nickname = nickname.strip()
        # 空串视为“不修改”，避免前端表单原样提交时报错
        if not nickname:
            nickname = None
        elif len(nickname) > 128:
            raise ServiceError("显示名称长度不能超过 128 个字符")

    if unit is not None and len(unit.strip()) > 120:
        raise ServiceError("所属单位长度不能超过 120 个字符")

    if remark is not None and len(remark) > 500:
        raise ServiceError("备注长度不能超过 500 个字符")

    if email is not None:
        email = normalize_email(email)
        if email:
            if not is_valid_email(email):
                raise ServiceError("邮箱格式不正确")
            exist_user = get_user_by_email(email)
            if exist_user and exist_user["user_id"] != user_id:
                raise ServiceError("邮箱已被其他账号使用")
        else:
            # 空串视为“不修改”（邮箱不支持清空）
            email = None

    update_user_profile(
        user_id,
        nickname=nickname,
        unit=unit.strip() if unit is not None else None,
        email=email,
        remark=remark,
    )

    return get_user_detail(user_id)


def set_user_roles(user_id: str, role_ids: list[str]) -> dict:
    user = _require_user(user_id)

    role_ids = list(dict.fromkeys(role_ids or []))
    if not role_ids:
        raise ServiceError("请至少为用户分配一个角色")

    roles = []
    for role_id in role_ids:
        role = role_repo.get_role_by_id(role_id)
        if not role:
            raise ServiceError("角色不存在")
        if not role["is_enabled"]:
            raise ServiceError(f"角色「{role['role_name']}」已停用")
        roles.append(role)

    was_admin = is_admin_like(user)
    will_admin = (
        int(user.get("is_admin") or 0) == 1
        or any(role["role_code"] == SUPER_ADMIN_ROLE_CODE for role in roles)
    )

    if was_admin and not will_admin and count_active_admins_excluding(user_id) == 0:
        raise ServiceError("当前用户是最后一名管理员，不能移除超级管理员角色")

    role_repo.replace_user_roles(user_id, role_ids)

    return get_user_detail(user_id)


def set_user_status(user_id: str, enabled: bool) -> dict:
    user = _require_user(user_id)

    if enabled and user.get("closed_at"):
        raise ServiceError("已注销账号不能重新启用")

    if not enabled:
        if is_locked_default_user(user_id):
            raise ServiceError("默认管理员账号禁止停用", status_code=403)
        if is_admin_like(user) and count_active_admins_excluding(user_id) == 0:
            raise ServiceError("当前用户是最后一名管理员，不能停用")

    set_user_enabled(user_id, enabled)

    return get_user_detail(user_id)


def reset_user_password(user_id: str) -> dict:
    user = _require_user(user_id)

    if user.get("closed_at"):
        raise ServiceError("已注销账号不能重置密码")

    if is_locked_default_user(user_id):
        raise ServiceError("默认管理员账号禁止重置密码", status_code=403)

    password = _unique_password()
    update_user_password(user_id, hash_password(password))

    return {
        "user_id": user_id,
        "username": user["username"],
        "password": password,
        "message": "密码已重置，仅本次展示，请及时告知用户",
    }


def _attach_permissions(role: dict) -> dict:
    codes = role_repo.get_role_permission_codes(role["role_id"])
    role["permissions"] = codes
    role["permission_items"] = [
        {"code": code, "name": PERMISSION_NAME_MAP.get(code, code)}
        for code in codes
    ]
    return role


def list_roles(include_disabled: bool = True) -> list[dict]:
    roles = role_repo.list_roles(include_disabled=include_disabled)
    for role in roles:
        _attach_permissions(role)
    return roles


def _validate_permission_codes(codes: list[str]) -> list[str]:
    codes = list(dict.fromkeys(codes or []))
    invalid = [code for code in codes if not is_valid_permission_code(code)]
    if invalid:
        raise ServiceError(f"存在无效的权限码：{', '.join(invalid)}")
    return codes


def create_role(role_code: str, role_name: str, description=None, permission_codes=None) -> dict:
    role_code = (role_code or "").strip()
    role_name = (role_name or "").strip()

    if not ROLE_CODE_PATTERN.match(role_code):
        raise ServiceError("角色标识需以字母开头，仅包含字母、数字和下划线，长度 2-64")
    if not role_name:
        raise ServiceError("角色名称不能为空")
    if len(role_name) > 128:
        raise ServiceError("角色名称长度不能超过 128 个字符")
    if description is not None and len(description) > 500:
        raise ServiceError("角色描述长度不能超过 500 个字符")

    if role_repo.get_role_by_code(role_code):
        raise ServiceError("角色标识已存在")

    codes = _validate_permission_codes(permission_codes)

    role_id = role_repo.new_role_id()
    role_repo.create_role(
        role_id=role_id,
        role_code=role_code,
        role_name=role_name,
        description=description,
        permission_codes=codes,
    )

    return _role_detail(role_id)


def update_role(role_id: str, *, role_name=None, description=None, permission_codes=None) -> dict:
    role = role_repo.get_role_by_id(role_id)
    if not role:
        raise ServiceError("角色不存在", status_code=404)

    if role_name is not None:
        role_name = role_name.strip()
        if not role_name:
            raise ServiceError("角色名称不能为空")
        if len(role_name) > 128:
            raise ServiceError("角色名称长度不能超过 128 个字符")

    if description is not None and len(description) > 500:
        raise ServiceError("角色描述长度不能超过 500 个字符")

    if permission_codes is not None:
        permission_codes = _validate_permission_codes(permission_codes)
        if role["role_code"] == SUPER_ADMIN_ROLE_CODE:
            raise ServiceError("超级管理员角色的权限不可修改")

    role_repo.update_role(
        role_id,
        role_name=role_name,
        description=description,
        permission_codes=permission_codes,
    )

    return _role_detail(role_id)


def set_role_status(role_id: str, enabled: bool) -> dict:
    role = role_repo.get_role_by_id(role_id)
    if not role:
        raise ServiceError("角色不存在", status_code=404)

    if role["role_code"] == SUPER_ADMIN_ROLE_CODE and not enabled:
        raise ServiceError("超级管理员角色不可停用")

    role_repo.set_role_enabled(role_id, enabled)

    return _role_detail(role_id)


def delete_role(role_id: str) -> None:
    role = role_repo.get_role_by_id(role_id)
    if not role:
        raise ServiceError("角色不存在", status_code=404)

    if role["is_builtin"]:
        raise ServiceError("内置角色不可删除")

    if role_repo.count_users_by_role(role_id) > 0:
        raise ServiceError("该角色下仍有用户，请先解除绑定")

    role_repo.soft_delete_role(role_id)


def _role_detail(role_id: str) -> dict:
    role = role_repo.get_role_by_id(role_id)
    if not role:
        raise ServiceError("角色不存在", status_code=404)

    _attach_permissions(role)
    role["user_count"] = role_repo.count_users_by_role(role_id)
    return role


def get_permission_catalog() -> list[dict]:
    return PERMISSION_GROUPS
