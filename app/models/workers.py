from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.models.timestamps import UtcDatetime

WORKER_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
BUCKET_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,221}$"
EXTENSION_PATTERN = r"^\.[A-Za-z0-9][A-Za-z0-9._-]{0,31}$"
WorkerKind = Literal["ingestion", "postprocessing"]


class Capability(BaseModel):
    """One thing a worker can do: for kind ingestion, an ingestor; for kind postprocessing, a pipeline."""
    name: str
    description: Optional[str] = None
    file_extensions: list[str] = Field(default_factory=list, description="File name endings it handles, with the leading dot, such as .mrc or .tar.gz; compared without case")
    parameters_schema_hash: Optional[str] = Field(None, description="For kind postprocessing, the SHA-256 of the parameters schema this worker registered; null when it was invalid")


class IgnoredEntry(BaseModel):
    name: Optional[str] = Field(None, description="The capability the entry belongs to")
    field: str
    reason: str


class IngestorDetail(BaseModel):
    name: str
    description: Optional[str] = None
    file_extensions: list[str] = Field(default_factory=list)
    deployments: list[str] = Field(default_factory=list, description="The deployments that declare it; empty when only a worker without a deployment offers it")
    running: bool = Field(description="A live worker offers it now; when false, a request waits until a worker starts")
    last_seen_at: UtcDatetime = Field(description="When a worker offering it was last seen")


class WorkerRegister(BaseModel):
    """What a worker can do. capabilities: for kind ingestion, the ingestors it runs. buckets: the buckets it can read."""
    model_config = ConfigDict(extra="forbid")

    kind: WorkerKind
    capabilities: list[dict[str, Any]] = Field(default_factory=list, max_length=500, description="One object per capability: name, and optionally description (up to 2000 characters) and file_extensions (up to 50, such as .mrc). Invalid parts are dropped and listed in the response's ignored, not refused")
    buckets: list[Annotated[str, StringConstraints(pattern=BUCKET_PATTERN)]] = Field(default_factory=list, max_length=50)
    worker_version: Optional[str] = Field(None, max_length=128)
    package_version: Optional[str] = Field(None, max_length=128, description="For kind ingestion, the crucible-ingestion version")
    deployment: Optional[str] = Field(None, pattern=WORKER_ID_PATTERN, description="The deployment the worker belongs to, unique per API, such as the Kubernetes Deployment's name. What a deployment declares stays offered while its workers are scaled to zero, until an administrator removes it; without one, the worker's capabilities are offered only while it is live")
    scales_to_zero: bool = Field(False, description="The deployment runs no worker while idle, so no live worker is normal and requests get no no_live_worker warning")


class WorkerRead(BaseModel):
    worker_id: str
    kind: str
    deployment: Optional[str] = None
    scales_to_zero: bool = False
    capabilities: list[Capability]
    buckets: list[str]
    store_ids: list[str] = Field(description="The stores whose bucket the worker reads")
    worker_version: Optional[str] = None
    package_version: Optional[str] = None
    registered_at: UtcDatetime
    last_seen_at: UtcDatetime
    expires_at: UtcDatetime
    live: bool


class WorkerRegistered(WorkerRead):
    heartbeat_seconds: int = Field(description="Renew the registration this often; it expires at expires_at")
    ignored: list[IgnoredEntry] = Field(default_factory=list, description="Parts of the capabilities that were invalid and left out; log them")



class WorkerDeploymentRead(BaseModel):
    name: str
    kind: str
    capabilities: list[Capability]
    buckets: list[str]
    store_ids: list[str] = Field(description="The stores whose bucket the deployment's workers read")
    scales_to_zero: bool
    worker_version: Optional[str] = None
    package_version: Optional[str] = None
    declared_at: UtcDatetime = Field(description="When a worker of the deployment last started, or changed what it declares")
    last_seen_at: UtcDatetime = Field(description="When a worker of the deployment was last seen")
    running: int = Field(description="How many of its workers are live now")


class RetiredCapability(BaseModel):
    kind: str
    name: str
    failed: int = Field(description="Requests or runs still waiting for it, now failed")


class DeploymentRemoved(BaseModel):
    deployment: str
    removed: bool = Field(description="False when there was no such deployment")
    retired: list[RetiredCapability] = Field(default_factory=list, description="What no deployment or live worker offers any more")
