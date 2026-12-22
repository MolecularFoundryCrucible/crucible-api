from typing import List, Optional
from pydantic import MISSING, ConfigDict, Field, field_validator, model_validator
from sqlmodel import SQLModel

from app.utils.general import fold_owner_ref, refuse_public_change
from app.utils.general import blank_to_none, is_valid_mfid
from app.models.access import AccessPermission, PublicSource
from app.models.resource import RECORD_ROLE_DESCRIPTION, ActiveDeletionRequestRead
from app.models.datasets import DatasetResponse
from app.models.fields import NonBlankSortableText, SortableText
from app.models.links import LinkedResource
from app.models.projects import ProjectReferenceRead, ProjectRelation
from app.models.resource import ResourceCapabilities
from app.models.timestamps import UtcDatetime
from app.models.users import UserPublicRead


class SampleCreate(SQLModel):
    model_config = ConfigDict(extra="forbid")

    '''Fields accepted when registering a new sample.

    Provide unique_id to register a sample under a pre-assigned ID (must be a
    valid mfid, e.g. one generated client-side by an instrument using the
    same mfid library); omit it to create a new one with an auto-generated MFID.
    '''
    unique_id: Optional[str] = None

    @field_validator("unique_id")
    @classmethod
    def check_unique_id(cls, v):
        if v is not None and not is_valid_mfid(v):
            raise ValueError("unique_id must be a valid mfid: 26-character lowercase Crockford's Base32")
        return v
    sample_name: SortableText
    sample_type: Optional[SortableText] = None
    project_id: Optional[str] = Field(
        default=None,
        description="Project slug. May be combined with a matching project_mfid.",
    )
    project_mfid: Optional[str] = Field(
        default=None,
        description="Canonical project MFID. May be combined with a matching project_id.",
    )
    description: Optional[str] = None
    timestamp: Optional[str] = None
    public: bool = False
    owner_orcid: Optional[str] = Field(
        default=None,
        deprecated=True,
        description="Deprecated canonical owner identity (human ORCID or service-account MFID). Use owner_ref.",
    )
    owner_ref: Optional[str] = Field(
        default=None,
        exclude=True,
        description="Owner: unique_id, linked ORCID or username; email still resolves but is deprecated. Defaults to the authenticated identity.",
    )
    owner: Optional[str] = Field(
        default=None,
        deprecated=True,
        description="Deprecated: use owner_ref.",
    )

    @field_validator(
        "project_id",
        "project_mfid",
        "owner_orcid",
        "owner",
        "owner_ref",
        mode="before",
        check_fields=False,
    )
    @classmethod
    def blank_identifiers_to_none(cls, v):
        """Uploaders that send "" instead of omitting the field would otherwise
        attach the resource to a nameless project. See app.utils.general."""
        return blank_to_none(v)

    @field_validator("project_mfid")
    @classmethod
    def check_project_mfid(cls, v):
        if v is not None and not is_valid_mfid(v):
            raise ValueError("project_mfid must be a valid mfid: 26-character lowercase Crockford's Base32")
        return v

    @model_validator(mode="after")
    def validate_owner_reference(self):
        return fold_owner_ref(self)

class SampleUpdate(SQLModel):
    '''Partial update schema for Sample. Only provided fields are modified.

    No project_id — use POST /resources/{mfid}/project.
    '''
    model_config = ConfigDict(extra="forbid")

    sample_name: NonBlankSortableText | MISSING = MISSING
    sample_type: Optional[SortableText] = None
    description: Optional[str] = None
    timestamp: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def public_is_not_editable(cls, data):
        return refuse_public_change(data)


class SampleRead(SQLModel):
    '''Response model for Sample. Includes server-generated fields.'''
    # id: int
    unique_id: str
    sample_name: str
    sample_type: Optional[str] = None
    owner_orcid: Optional[str] = Field(default=None, deprecated=True, description="Deprecated: the owner's ORCID login, null without one; use owner.")
    project_id: Optional[str] = Field(default=None, deprecated=True, description="Deprecated: use project.project_id.")
    project: Optional[ProjectReferenceRead] = None
    description: Optional[str] = None
    timestamp: Optional[str] = None
    public: bool = False
    public_sources: list[PublicSource] = Field(default_factory=list, description="Why the record is public: `direct` when it was published itself, `project` when its project is public. Empty when it is private.")


class SampleResponse(SampleRead):
    '''SampleRead extended with Resource timestamps, associated datasets, and deletion status.'''
    resource_type: Optional[str] = "sample"
    creation_time: Optional[UtcDatetime] = None
    modification_time: Optional[UtcDatetime] = None
    scientific_metadata: Optional[dict] = None
    datasets: Optional[List[DatasetResponse]] = Field(
        default=None,
        deprecated=True,
        description="Deprecated embedded dataset expansion. Use include_links or GET /datasets?sample_mfid={sample_mfid}.",
    )
    deletion_request: Optional[ActiveDeletionRequestRead] = None
    links: Optional[List[LinkedResource]] = None
    owner: Optional[UserPublicRead] = None
    capabilities: Optional[ResourceCapabilities] = None
    project_relation: Optional[ProjectRelation] = None
    role: Optional[AccessPermission] = Field(default=None, description=RECORD_ROLE_DESCRIPTION)
