"""权限码目录与内置角色定义。

权限目录以代码常量为准，数据库只存角色与权限码的绑定关系。
审核类权限码（dataReview / knowledgeReview / opReview / modelReview /
workflowReview）与 public.view / public.emergency 目前仅做预留，
接口层尚未启用校验。
"""

PERMISSION_GROUPS = [
    {
        "module": "users",
        "module_name": "用户管理",
        "permissions": [
            {"code": "users.view", "name": "查看用户"},
            {"code": "users.edit", "name": "编辑用户"},
            {"code": "users.assign", "name": "分配角色"},
            {"code": "users.toggle", "name": "启用/停用用户"},
            {"code": "users.resetPwd", "name": "重置密码"},
        ],
    },
    {
        "module": "roles",
        "module_name": "角色权限",
        "permissions": [
            {"code": "roles.view", "name": "查看角色"},
            {"code": "roles.create", "name": "新建角色"},
            {"code": "roles.edit", "name": "编辑角色"},
            {"code": "roles.toggle", "name": "启用/停用角色"},
            {"code": "roles.delete", "name": "删除角色"},
        ],
    },
    {
        "module": "dataReview",
        "module_name": "数据审核",
        "permissions": [
            {"code": "dataReview.view", "name": "查看数据审核"},
            {"code": "dataReview.approve", "name": "通过数据审核"},
            {"code": "dataReview.return", "name": "退回数据审核"},
        ],
    },
    {
        "module": "knowledgeReview",
        "module_name": "知识审核",
        "permissions": [
            {"code": "knowledgeReview.view", "name": "查看知识审核"},
            {"code": "knowledgeReview.approve", "name": "通过知识审核"},
            {"code": "knowledgeReview.return", "name": "退回知识审核"},
        ],
    },
    {
        "module": "opReview",
        "module_name": "算子审核",
        "permissions": [
            {"code": "opReview.view", "name": "查看算子审核"},
            {"code": "opReview.approve", "name": "通过算子审核"},
            {"code": "opReview.return", "name": "退回算子审核"},
        ],
    },
    {
        "module": "modelReview",
        "module_name": "模型审核",
        "permissions": [
            {"code": "modelReview.view", "name": "查看模型审核"},
            {"code": "modelReview.approve", "name": "通过模型审核"},
            {"code": "modelReview.return", "name": "退回模型审核"},
        ],
    },
    {
        "module": "workflowReview",
        "module_name": "工作流审核",
        "permissions": [
            {"code": "workflowReview.view", "name": "查看工作流审核"},
            {"code": "workflowReview.approve", "name": "通过工作流审核"},
            {"code": "workflowReview.return", "name": "退回工作流审核"},
        ],
    },
    {
        "module": "public",
        "module_name": "公共能力",
        "permissions": [
            {"code": "public.view", "name": "基础功能访问"},
            {"code": "public.emergency", "name": "应急操作"},
        ],
    },
]

ALL_PERMISSION_CODES = [
    item["code"]
    for group in PERMISSION_GROUPS
    for item in group["permissions"]
]

PERMISSION_NAME_MAP = {
    item["code"]: item["name"]
    for group in PERMISSION_GROUPS
    for item in group["permissions"]
}

ADMIN_PERMISSION_CODES = [
    "users.view",
    "users.edit",
    "users.assign",
    "users.toggle",
    "users.resetPwd",
    "roles.view",
]

MEMBER_PERMISSION_CODES = ["public.view"]

SUPER_ADMIN_ROLE_CODE = "super_admin"
USER_ADMIN_ROLE_CODE = "user_admin"
MEMBER_ROLE_CODE = "member"

BUILTIN_ROLES = [
    {
        "role_code": SUPER_ADMIN_ROLE_CODE,
        "role_name": "超级管理员",
        "description": "拥有全部管理权限，内置角色不可删除",
        "permissions": ALL_PERMISSION_CODES,
    },
    {
        "role_code": USER_ADMIN_ROLE_CODE,
        "role_name": "用户管理员",
        "description": "维护用户资料、启停账号与角色分配",
        "permissions": ADMIN_PERMISSION_CODES,
    },
    {
        "role_code": MEMBER_ROLE_CODE,
        "role_name": "普通用户",
        "description": "新注册用户的默认角色",
        "permissions": MEMBER_PERMISSION_CODES,
    },
]


def is_valid_permission_code(code: str) -> bool:
    return code in ALL_PERMISSION_CODES
