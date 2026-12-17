from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterUserRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str
    email: str | None = None
    nickname: str | None = None
    unit: str | None = None
    agreement_version: str | None = None


class UpdateProfileRequest(BaseModel):
    nickname: str | None = None
    unit: str | None = None


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class ChangeEmailRequest(BaseModel):
    password: str
    email: str


class CloseAccountRequest(BaseModel):
    password: str


class AdminUpdateUserRequest(BaseModel):
    user_id: str
    nickname: str | None = None
    unit: str | None = None
    email: str | None = None
    remark: str | None = None


class AssignRolesRequest(BaseModel):
    user_id: str
    role_ids: list[str] = Field(default_factory=list)


class UpdateUserStatusRequest(BaseModel):
    user_id: str
    enabled: bool


class ResetPasswordRequest(BaseModel):
    user_id: str


class RoleCreateRequest(BaseModel):
    role_code: str
    role_name: str
    description: str | None = None
    permission_codes: list[str] = Field(default_factory=list)


class RoleUpdateRequest(BaseModel):
    role_id: str
    role_name: str | None = None
    description: str | None = None
    permission_codes: list[str] | None = None


class RoleStatusRequest(BaseModel):
    role_id: str
    enabled: bool


class RoleDeleteRequest(BaseModel):
    role_id: str
