import re
from typing import List, Literal, Optional
from pydantic import MISSING, AliasChoices, ConfigDict, Field, field_validator
from sqlmodel import SQLModel
from app.utils.general import is_orcid, is_valid_mfid
from app.auth.permissions import PlatformRole, PrivilegeMode
from app.models.fields import Email, NonBlankPersonName, PersonName
from app.models.timestamps import UtcDatetime

# A separator (- or _) must always be followed by an alphanumeric run, which
# structurally rules out leading, trailing, and consecutive separators in one
# pattern. 24-char cap (not 32) is deliberate: it makes a 26-char MFID
# (service account identity) provably unable to collide with a username by
# format, rather than relying on lookup-order precedence to keep them apart.
_USERNAME_RE = re.compile(r'^[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*$')
USERNAME_MAX_LENGTH = 24


def validate_username_format(username: str) -> str:
    username = username.lower()
    if not (3 <= len(username) <= USERNAME_MAX_LENGTH) or not _USERNAME_RE.fullmatch(username):
        raise ValueError(
            f"username must be 3-{USERNAME_MAX_LENGTH} chars, start with a letter, contain only "
            "lowercase letters, digits, underscores, hyphens, and never have "
            "a leading, trailing, or repeated separator"
        )
    return username


class UserCreate(SQLModel):
    '''Input schema for creating a user.'''
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    first_name: PersonName
    last_name: PersonName
    orcid: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("orcid", "unique_id"),
        description="The person's ORCID, linked as their ORCID login. The server assigns every new user an MFID as `unique_id`; `unique_id` is accepted here as an older name for this field.",
    )
    email: Optional[Email] = None
    username: str

    @field_validator("username", mode="before")
    @classmethod
    def check_username(cls, v):
        return validate_username_format(str(v))

    @field_validator("orcid", mode="before")
    @classmethod
    def check_orcid(cls, v):
        if v is None:
            return None
        value = str(v).strip()
        if not is_orcid(value):
            raise ValueError("orcid must be an ORCID such as 0000-0002-1825-0097")
        return value

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, v):
        if v is None:
            return v
        return str(v).strip().lower() or None


class UserCapabilities(SQLModel):
    '''Caller-relative actions on one user record. Field name is user_capabilities,
    not capabilities: a downstream client decodes any capabilities key on user
    objects into a different required-field type.'''
    can_view_private: bool
    can_edit_profile: bool
    can_manage_api_key: bool
    can_change_platform_role: bool


class ServiceAccountKeyStatus(SQLModel):
    valid: bool
    created_at: UtcDatetime
    expires_at: Optional[UtcDatetime] = Field(default=None, description="Null for a key that never expires")
    last_used_at: Optional[UtcDatetime] = Field(default=None, description="Last authenticated use, recorded at most every 10 minutes.")


class UserRead(SQLModel):
    first_name: str
    last_name: str
    email: Optional[str] = None
    unique_id: str
    username: Optional[str] = None
    orcid: Optional[str] = Field(default=None, validation_alias=AliasChoices("orcid", "profile_orcid"), description="The person's linked ORCID, when they have one.")
    orcid_verified: Optional[bool] = Field(default=None, validation_alias=AliasChoices("orcid_verified", "profile_orcid_verified"), description="Whether the ORCID was confirmed by signing in with it; null without an ORCID.")
    is_service_account: Optional[bool] = False
    platform_role: Optional[PlatformRole] = None
    user_capabilities: Optional[UserCapabilities] = None
    api_key_status: Optional[ServiceAccountKeyStatus] = None
    disabled_at: Optional[UtcDatetime] = Field(default=None, description="When an administrator switched this account off; empty for an active account.")
    pending_at: Optional[UtcDatetime] = Field(default=None, description="When this account was created waiting for an administrator's approval; empty once approved. Only administrators see waiting accounts.")
    sign_in_methods: Optional[List[str]] = Field(default=None, description="How this person signs in, as `password` and the providers' display names. Filled for the person themselves (GET /account/profile, GET /users/{user_ref}) and for administrators (GET /users/{user_ref}, GET /users?pending=true); null elsewhere.")
    last_active_at: Optional[UtcDatetime] = Field(default=None, description="Last authenticated request, recorded at most hourly. Returned to platform administrators and to the user themselves.")


class AccountCapabilities(SQLModel):
    can_manage_service_accounts: bool
    can_manage_users: bool
    can_create_project: bool
    can_register_instrument: bool
    can_create_sample: bool
    can_create_dataset: bool
    can_create_for_others: bool


class AccountAuthorizationRead(SQLModel):
    platform_role: PlatformRole
    effective_privilege_mode: PrivilegeMode
    can_elevate: bool


class AccountProfileRead(UserRead):
    authorization: AccountAuthorizationRead
    capabilities: AccountCapabilities


class UserPublicRead(SQLModel):
    '''Public-safe user representation. Never includes email.
    Used in search results and any context where a user views another user's info.
    '''
    unique_id: str
    username: Optional[str] = None
    orcid: Optional[str] = Field(default=None, validation_alias=AliasChoices("orcid", "profile_orcid"), description="The person's linked ORCID, when they have one.")
    orcid_verified: Optional[bool] = Field(default=None, validation_alias=AliasChoices("orcid_verified", "profile_orcid_verified"), description="Whether the ORCID was confirmed by signing in with it; null without an ORCID.")
    first_name: str
    last_name: str
    is_service_account: bool = False
    user_capabilities: Optional[UserCapabilities] = None

    @field_validator("is_service_account", mode="before")
    @classmethod
    def normalize_service_account(cls, v):
        return False if v is None else v


class UserSearchResult(UserPublicRead):
    disabled_at: Optional[UtcDatetime] = Field(default=None, description="When an administrator switched this account off. Only administrators in elevated mode find disabled accounts.")


class UsernameAvailability(SQLModel):
    username: str = Field(description="The username as it would be stored, lowercased.")
    available: bool
    reason: Optional[Literal["invalid", "reserved", "taken"]] = Field(default=None, description="Why the username is unavailable; null when available.")
    message: Optional[str] = None


class AccountProfileUpdate(SQLModel):
    '''Self-service profile update. Does not allow changing is_service_account.'''
    model_config = ConfigDict(extra="forbid")

    first_name: NonBlankPersonName | MISSING = MISSING
    last_name: NonBlankPersonName | MISSING = MISSING
    email: Optional[Email] = None
    username: Optional[str] = None

    @field_validator("username", mode="before")
    @classmethod
    def check_username(cls, v):
        if v is None:
            return v
        return validate_username_format(str(v))

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, v):
        if v is None:
            return v
        return str(v).strip().lower() or None


class UserUpdate(SQLModel):
    '''Admin partial update schema for mutable user profile fields.'''
    model_config = ConfigDict(extra="forbid")

    first_name: NonBlankPersonName | MISSING = MISSING
    last_name: NonBlankPersonName | MISSING = MISSING
    email: Optional[Email] = None
    username: Optional[str] = None

    @field_validator("username", mode="before")
    @classmethod
    def check_username(cls, v):
        if v is None:
            return v
        return validate_username_format(str(v))

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, v):
        if v is None:
            return v
        return str(v).strip().lower() or None


class ServiceAccountCreate(SQLModel):
    '''Request body for POST /service_accounts.
    username is required and must be unique across all users.
    unique_id is optional and must be an MFID; if omitted the server generates one.
    '''
    username: str
    unique_id: Optional[str] = None

    @field_validator("username", mode="before")
    @classmethod
    def check_username(cls, v):
        return validate_username_format(str(v))

    @field_validator("unique_id")
    @classmethod
    def check_unique_id(cls, v):
        if v is not None and not is_valid_mfid(v):
            raise ValueError("unique_id must be a 26-character MFID")
        return v


class ServiceAccountPlatformRoleUpdate(SQLModel):
    model_config = ConfigDict(extra="forbid")

    platform_role: Literal["none", "contributor", "admin"]


class UserPlatformRoleUpdate(SQLModel):
    model_config = ConfigDict(extra="forbid")

    platform_role: Literal["none", "contributor", "admin"]


class ServiceAccountRead(SQLModel):
    '''Response from POST /service_accounts and POST /service_accounts/{id}/rotate_key.
    api_key is only returned once — store it securely.
    '''
    unique_id: str
    username: str
    is_service_account: bool = True
    api_key: str


class ServiceAccountAdminRead(SQLModel):
    unique_id: str
    username: str
    first_name: str
    last_name: str
    email: Optional[str] = None
    is_service_account: bool = True
    platform_role: PlatformRole


class ServiceAccountAdminDetail(ServiceAccountAdminRead):
    api_key_status: Optional[ServiceAccountKeyStatus] = None
