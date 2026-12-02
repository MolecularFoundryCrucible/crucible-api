from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field
from app.models.timestamps import UtcDatetime
from app.services.workers.pipelines import PIPELINE_NAME_PATTERN

PostprocessingRunStatus = Literal["requested", "running", "completed", "failed"]


class PipelineRead(BaseModel):
    name: str
    description: Optional[str] = None
    parameters_schema: dict[str, Any] = Field(description="JSON Schema of the parameters, as the pipeline's workers last registered it. A string property with x-crucible-record (dataset or sample) names a record the requester must be able to read")
    live: bool = Field(description="A live worker offers the pipeline now; runs are queued either way")
    last_seen_at: UtcDatetime = Field(description="When a worker last registered the pipeline; it is no longer offered 30 days after")


class PostprocessingWarning(BaseModel):
    code: Literal["no_live_worker", "queue_deferred"]
    message: str


class PostprocessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pipeline: str = Field(pattern=PIPELINE_NAME_PATTERN, description="Name of a pipeline from GET /pipelines.")
    parameters: dict[str, Any] = Field(default_factory=dict, description="Pipeline parameters, validated against the pipeline's parameters_schema.")


class PostprocessingRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: int = Field(validation_alias="id")
    dataset_mfid: str
    pipeline: str
    parameters: dict[str, Any]
    status: PostprocessingRunStatus
    error: Optional[str] = None
    requested_by: Optional[str] = None
    requested_at: UtcDatetime
    started_at: Optional[UtcDatetime] = None
    finished_at: Optional[UtcDatetime] = None
    published_at: Optional[UtcDatetime] = Field(default=None, description="When the message queue took the run; null until then, while it is sent again automatically")
    parameters_schema_hash: Optional[str] = Field(default=None, description="SHA-256 of the parameters schema the request was checked against")
    warnings: list[PostprocessingWarning] = Field(default_factory=list, description="What stood in the way when the run was requested; it is queued either way: no_live_worker (no live worker offered the pipeline), queue_deferred (the message queue did not take it then; it is sent again automatically)")


class PostprocessingRunUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["running", "completed", "failed"]
    error: Optional[str] = Field(default=None, max_length=4000)
