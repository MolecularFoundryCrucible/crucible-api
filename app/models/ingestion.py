from typing import Annotated, Literal, Optional

from pydantic import StringConstraints
from sqlmodel import Field, SQLModel

from app.models.timestamps import UtcDatetime, UtcDatetimeInput

INGESTION_CLASS_PATTERN = r"^[A-Za-z0-9_.-]{1,128}$"


class IngestWarning(SQLModel):
    code: Literal["no_live_worker", "store_not_read", "queue_deferred", "retired"]
    message: str
    ingestion_class: Optional[str] = None
    bucket: Optional[str] = None


class IngestionRequestRead(SQLModel):
    id: int
    dataset_mfid: Optional[str] = None
    file_mfid: Optional[str] = None
    file_to_upload: Optional[str] = None
    ingestion_githash: Optional[str] = None
    ingestion_class: Optional[str] = None
    time_created: Optional[UtcDatetime] = None
    time_completed: Optional[UtcDatetime] = None
    status: Optional[str] = None
    published_at: Optional[UtcDatetime] = Field(default=None, description="When the message queue took the request; null until then, while it is sent again automatically")
    warnings: list[IngestWarning] = Field(default_factory=list, description="What stood in the way: no_live_worker (no worker offering the ingestor was running, and its deployments do not scale to zero), store_not_read (no worker offering it reads the file's bucket), queue_deferred (the message queue did not take it then; it is sent again automatically, and published_at says when it was). The request is queued either way. retired: the ingestor was retired before the request was processed, and the request failed")


class IngestionRequestCreated(IngestionRequestRead):
    """The request as created, with the warnings it was created with."""


class IngestionRequestUpdate(SQLModel):
    """What an ingestion consumer reports back. Other fields of the request are ignored."""
    id: Optional[int] = None
    dataset_mfid: Optional[str] = None
    file_mfid: Optional[str] = None
    status: Optional[str] = Field(default=None, max_length=64)
    time_completed: Optional[UtcDatetimeInput] = Field(default=None, description="When the ingestion finished, with a time zone; stored and returned in UTC")
    ingestion_githash: Optional[str] = Field(default=None, max_length=128)
    ingestion_class: Optional[Annotated[str, StringConstraints(pattern=INGESTION_CLASS_PATTERN)]] = Field(default=None, description="The ingestor that ran; it can only fill in a request made with Auto-detect")
