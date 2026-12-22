import re
from enum import Enum
from typing import List, Literal, Optional
from pydantic import MISSING, ConfigDict, Field, field_validator, model_validator
from sqlmodel import SQLModel
from app.models.access_groups import AccessGroupMemberRead
from app.models.fields import NonBlankStr, SortableText
from app.models.resource import ActiveDeletionRequestRead, ResourceCapabilities
from app.models.timestamps import UtcDatetime
from app.models.users import UserPublicRead

# Project IDs retain uppercase and leading-digit support for existing proposal
# identifiers. The 25-character maximum keeps slugs distinct from MFIDs.
_PROJECT_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{2,24}$')

# Access-group names that are not derived from an entity. A project taking one
# of these would BE that group, because create_project reuses an existing group
# rather than failing.
RESERVED_PROJECT_IDS = frozenset({"admin", "read_only", "public", "public_project"})

def validate_project_id(project_id: str) -> str:
    """Check a project_id is well-formed and not a reserved group name.

    create_project reuses an existing access group of the same name, so
    project_id='admin' would add the lead to the admin group. Case-insensitive.
    A guard only; the fix is MFID-named groups (see the plan).
    """
    if not isinstance(project_id, str) or not _PROJECT_ID_RE.fullmatch(project_id):
        raise ValueError(
            "project_id must be 3-25 chars, start with a letter or digit, "
            "and contain only letters, digits, underscores, hyphens"
        )
    if project_id.lower() in RESERVED_PROJECT_IDS:
        raise ValueError(
            f"project_id '{project_id}' is reserved "
            f"({', '.join(sorted(RESERVED_PROJECT_IDS))} name access groups, not projects)"
        )
    return project_id


class ProjectMembershipRole(str, Enum):
    VIEWER = "viewer"
    CONTRIBUTOR = "contributor"
    EDITOR = "editor"
    ADMIN = "admin"
    OWNER = "owner"


ProjectScope = Literal["assigned", "shared", "all"]
ProjectRelation = Literal["assigned", "shared"]


class ProjectCreate(SQLModel):
    '''Input schema for creating a project. One of project_lead, project_lead_orcid,
    project_lead_email, or project_lead_username must be provided.'''
    project_id: str
    organization: str

    @field_validator("project_id")
    @classmethod
    def check_project_id(cls, v):
        """Format and reserved-name check. The collision check against existing
        access groups needs a session and lives in the route."""
        return validate_project_id(v)
    owner_ref: Optional[str] = Field(
        default=None,
        exclude=True,
        description="Owner: unique_id, linked ORCID or username; email still resolves but is deprecated. Only an administrator may name someone other than the caller.",
    )
    project_lead: Optional[str] = Field(default=None, deprecated=True, description="Deprecated: use owner_ref.")
    project_lead_orcid: Optional[str] = Field(default=None, deprecated=True, description="Deprecated: use owner_ref.")
    project_lead_email: Optional[str] = Field(default=None, deprecated=True, description="Deprecated: use owner_ref.")
    project_lead_username: Optional[str] = Field(default=None, deprecated=True, description="Deprecated: use owner_ref.")
    status: Optional[str] = None
    title: Optional[SortableText] = None

    @model_validator(mode="after")
    def fold_owner_ref(self):
        if self.owner_ref is not None:
            if self.project_lead not in (None, self.owner_ref) or any((self.project_lead_orcid, self.project_lead_email, self.project_lead_username)):
                raise ValueError("Provide only owner_ref, not project_lead fields")
            self.project_lead = self.owner_ref
        return self


class ProjectRead(SQLModel):
    '''Response model for Project.'''
    # id: int
    unique_id: str
    project_id: str
    organization: str
    project_lead_orcid: Optional[str] = Field(default=None, deprecated=True, description="Deprecated: use owner.unique_id.")
    status: Optional[str] = None
    title: Optional[str] = None
    proposal_sync: bool = False
    capabilities: Optional[ResourceCapabilities] = None
    resource_type: Optional[str] = "project"


class ProjectWithLead(ProjectRead):
    '''ProjectRead extended with the owner's public profile. `scientific_metadata` is returned
    to callers who can read the project, and `members` only to its members and callers whose platform
    role reads every record.'''
    owner: Optional[UserPublicRead] = None
    lead: Optional[UserPublicRead] = Field(default=None, deprecated=True, description="Deprecated: use owner.")
    scientific_metadata: Optional[dict] = None
    creation_time: Optional[UtcDatetime] = None
    modification_time: Optional[UtcDatetime] = None
    last_activity_at: Optional[UtcDatetime] = None
    members: Optional[List[AccessGroupMemberRead]] = None
    deletion_request: Optional[ActiveDeletionRequestRead] = None
    role: Optional[str] = Field(
        default=None,
        description=(
            "Project membership role. On GET /projects and project singletons it is the caller's role; "
            "on GET /users/{user_id}/projects it is that user's role. Null when not a member."
        ),
    )


    @model_validator(mode="after")
    def owner_and_lead_match(self):
        values = self.__dict__
        if values.get("owner") is None and values.get("lead") is not None:
            values["owner"] = values["lead"]
        elif values.get("lead") is None and values.get("owner") is not None:
            values["lead"] = values["owner"]
        return self


class ProjectReferenceRead(SQLModel):
    unique_id: str
    project_id: str
    title: Optional[str] = None


class ProjectUpdate(SQLModel):
    '''Partial update schema for Project. Only provided fields are modified.

    No project_lead_orcid/email/username: leadership changes only through
    POST /resources/{proj_id}/transfer_ownership, which moves the owner
    standing and the denormalized lead pointer atomically — a bare field
    edit here never touched the actual owner standing at all. extra="forbid"
    means sending one of those fields 422s at the schema layer rather than
    being silently dropped or requiring a runtime check in the route.
    '''
    model_config = ConfigDict(extra="forbid")

    project_id: str | MISSING = MISSING
    organization: NonBlankStr | MISSING = MISSING
    status: Optional[str] = None
    title: Optional[SortableText] = None
    proposal_sync: bool | MISSING = Field(default=MISSING, description="Administrators only. Whether people named on a proposal with this project's `project_id` are added to it.")

    @field_validator("project_id")
    @classmethod
    def check_project_id(cls, v):
        return validate_project_id(v) if v is not None else v
