from pydantic import BaseModel, ConfigDict, Field
from typing import List, Literal, Optional

from app.models.users import UserRead
from app.models.timestamps import UtcDatetime

class DatasetSampleLinkResponse(BaseModel):
    dataset_id: str = Field(deprecated=True, description="Deprecated. Use dataset_mfid.")
    dataset_mfid: str
    dataset_name: Optional[str] = None
    sample_id: str = Field(deprecated=True, description="Deprecated. Use sample_mfid.")
    sample_mfid: str
    sample_name: str
    sample_type: Optional[str]
    model_config = ConfigDict(from_attributes=True)


class AccountInfo(BaseModel):
    user_unique_id: str
    access_group_ids: List[int]
    user_info: Optional[UserRead] = None


class ApiKeyVerify(BaseModel):
    valid: bool
    created_at: UtcDatetime
    expires_at: Optional[UtcDatetime] = None
    last_used_at: Optional[UtcDatetime] = None


class AuthMethodRead(BaseModel):
    key: str
    display_name: str
    kind: Literal["oidc", "password"] = "oidc"
    is_orcid: bool
    logo_uri: Optional[str] = Field(default=None, description="The provider's icon: an https address or a data:image/ URI")
    registration_url: Optional[str] = Field(default=None, description="On the password entry only: where people ask for an account, present while registration is open")


class ProjectSyncResult(BaseModel):
    orcid: Optional[str] = None
    projects_added: List[str] = []
    projects_already_member: List[str] = []
    projects_not_found: List[str] = []

class FeaturesRead(BaseModel):
    """Whether each optional feature is enabled on this deployment. Each field name is the `feature`
    in the 501 `feature_disabled` response that the feature's routes return while it is disabled."""
    uploads: bool = Field(description="Files can be uploaded (`MULTIPART_UPLOAD_ENABLED`)")
    ingestion: bool = Field(description="Ingestion requests and postprocessing pipelines (`INGESTION_ENABLED`)")
    printing: bool = Field(description="Label printing (`PRINTING_ENABLED`)")
    proposal_sync: bool = Field(description="Project membership from the proposal database (`PROPOSAL_SYNC_ENABLED`)")
    passwords: bool = Field(description="Password sign-in (`CRUCIBLE_AUTH_PASSWORD_ENABLED`)")


class MessageResponse(BaseModel):
    message: str


class DetailResponse(BaseModel):
    detail: str


class DownloadLinkRead(BaseModel):
    url: Optional[str] = Field(description="Signed URL, or null for catalog-only records.")
    expires_in: Optional[int] = Field(description="Seconds until the URL expires; null when url is null.")


class EntityGraphNode(BaseModel):
    id: str
    entity_type: Literal["sample", "dataset"]
    name: Optional[str] = None


class EntityGraphEdge(BaseModel):
    source: str
    target: str
    relationship_type: Optional[str] = None


class EntityGraph(BaseModel):
    directed: bool
    multigraph: bool
    graph: dict
    nodes: List[EntityGraphNode]
    edges: List[EntityGraphEdge]
