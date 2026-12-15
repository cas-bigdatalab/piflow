"""设置新密码时的强度校验。

只作用于注册、修改密码、管理员重置等“设置新密码”路径；
登录流程不校验，默认账号初始化也绕过（admin123 不满足策略）。
"""

MIN_LENGTH = 8
MAX_LENGTH = 128
MIN_CATEGORIES = 3


def _category_count(password: str) -> int:
    has_lower = any(ch.islower() for ch in password)
    has_upper = any(ch.isupper() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    has_special = any(not ch.isalnum() for ch in password)
    return sum([has_lower, has_upper, has_digit, has_special])


def validate_password(
    password: str,
    *,
    username: str | None = None,
    email: str | None = None,
) -> None:
    """密码不合规时抛出 ValueError。"""
    if not password or len(password) < MIN_LENGTH:
        raise ValueError(f"密码长度不能少于 {MIN_LENGTH} 个字符")
    if len(password) > MAX_LENGTH:
        raise ValueError(f"密码长度不能超过 {MAX_LENGTH} 个字符")
    if _category_count(password) < MIN_CATEGORIES:
        raise ValueError("密码需包含大写字母、小写字母、数字、特殊字符中的至少三类")

    lowered = password.lower()
    if username and lowered == username.strip().lower():
        raise ValueError("密码不能与用户名相同")
    if email and lowered == email.strip().lower():
        raise ValueError("密码不能与邮箱相同")
