import logging
import time
from functools import lru_cache
from pathlib import Path
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, Query
from alembic.script import ScriptDirectory
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlmodel import Session, select

from app.api.dependencies import get_engine
from app.build_info import api_version, branch_name, git_commit
from app.config import get_settings
from app.tables import Keyword
from app.models.datasets import KeywordRead
from app.models.health import LivenessResponse, ReadinessResponse
from app.models.response_schemas import FeaturesRead
from app.models.workers import IngestorDetail
from app.services.workers.catalog import offers
from app.services.workers.ingestors import ingestor_details
from app.auth.authentication import authorize_user
from app.utils.multipart_config import MultipartStorageConfig
from app.auth.permissions import Principal

router = APIRouter(tags=["misc"])
logger = logging.getLogger(__name__)
MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"


def _check_db():
    t0 = time.monotonic()
    try:
        with Session(get_engine()) as session:
            revisions = session.execute(
                text("SELECT version_num FROM alembic_version ORDER BY version_num")
            ).scalars().all()
        return "ok", round((time.monotonic() - t0) * 1000, 1), sorted(revisions)
    except Exception:
        return "error", None, []


@lru_cache(maxsize=1)
def _migration_scripts():
    try:
        return ScriptDirectory(str(MIGRATIONS_DIR))
    except Exception:
        logger.warning("Migration scripts unavailable at %s; readiness requires an exact schema match", MIGRATIONS_DIR)
        return None


def _known_revision(scripts, revision):
    try:
        return scripts.get_revision(revision) is not None
    except Exception:
        return False


def _schema_state(current, expected):
    """current when the database matches, ahead when it carries migrations newer than this build,
    behind when a migration this build needs is missing, mismatch when it cannot be told apart."""
    if not expected or current == expected:
        return "current"
    scripts = _migration_scripts()
    if scripts is None or not current:
        return "mismatch" if current else "behind"
    heads = set(scripts.get_heads())
    state = "current"
    for wanted in expected:
        if not _known_revision(scripts, wanted):
            return "mismatch"
        reached = False
        for revision in current:
            if not _known_revision(scripts, revision):
                if wanted in heads:
                    reached, state = True, "ahead"
            elif wanted in {script.revision for script in scripts.iterate_revisions(revision, "base")}:
                reached = True
                if revision != wanted:
                    state = "ahead"
        if not reached:
            return "behind" if all(_known_revision(scripts, revision) for revision in current) else "mismatch"
    return state


def _expected_schema_revisions():
    configured = get_settings().db.expected_revisions or ""
    revisions = sorted(revision.strip() for revision in configured.split(",") if revision.strip())
    if revisions:
        return revisions
    scripts = _migration_scripts()
    return sorted(scripts.get_heads()) if scripts is not None else []


@router.get("/health/live", response_model=LivenessResponse)
def liveness():
    """Liveness probe. Returns 200 when the process is running."""
    return {"status": "ok"}


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse}},
)
def readiness():
    """Readiness probe with database, schema, and build provenance. Ready while the database schema is current or ahead of this build (newer additive migrations applied before a deploy); not ready when it is behind."""
    db_status, db_ms, schema_revisions = _check_db()
    expected_revisions = _expected_schema_revisions()
    schema_state = _schema_state(schema_revisions, expected_revisions) if db_status == "ok" else None
    ok = db_status == "ok" and schema_state in ("current", "ahead")
    return JSONResponse(
        status_code=200 if ok else 503,
        content={
            "status": "ok" if ok else "degraded",
            "build": {
                "api_version": api_version(),
                "git_commit": git_commit(),
                "branch": branch_name(),
            },
            "database": {
                "status": "ok" if ok else "error",
                "latency_ms": db_ms,
                "schema_revisions": schema_revisions,
                "schema_state": schema_state,
            },
        },
    )


@router.get(
    "/health",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse}},
)
def health():
    """Compatibility alias for /health/ready."""
    return readiness()


@router.get("/features", response_model=FeaturesRead)
def list_features(auth_res: Annotated[Principal, Depends(authorize_user)]):
    """The optional features of this deployment and whether each is enabled, so a client can hide
    what is unavailable instead of meeting a 501 `feature_disabled` response."""
    settings = get_settings()
    return FeaturesRead(
        uploads=MultipartStorageConfig.from_env().enabled,
        ingestion=settings.ingestion.enabled,
        printing=settings.printing.enabled,
        proposal_sync=settings.proposals.enabled,
        passwords=settings.auth.password_enabled,
    )


@router.get("/keywords", response_model=List[KeywordRead])
def list_all_keywords(auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''
    Returns a list of all keywords in the database.
    Each keyword includes the num_datasets field showing how many datasets use that keyword.
    '''
    with Session(get_engine()) as session:
        keywords = session.exec(select(Keyword)).all()
    return keywords


@router.get("/keywords/{keyword}", response_model=List[KeywordRead])
def read_keyword(auth_res: Annotated[Principal, Depends(authorize_user)], keyword: str, permissive: bool = True):
    '''
    Returns a list of all keyword entries that match the provided keyword.
    If permissive is set to False, then all returned entries will be an exact match to the provided string.
    Otherwise, keywords will be searched as case insensitive.  The default configuration has permissive set to True.
    '''
    if permissive:
        cmd = select(Keyword).where(Keyword.keyword.ilike(f"{keyword.lower()}"))
    else:
        cmd = select(Keyword).where(Keyword.keyword == keyword)

    with Session(get_engine()) as session:
        K = session.exec(cmd).all()
    return(K)

@router.get("/ingestors", response_model=List[str])
def list_ingestors():
    '''
    The ingestors ingestion workers offer (see PUT /workers/{worker_id}), for an ingestion request: those a
    deployment declares, whether or not its workers run now, and those a live worker offers. Empty when
    ingestion is not enabled.
    '''
    if not get_settings().ingestion.enabled:
        return []
    with Session(get_engine()) as session:
        return list(offers(session, "ingestion"))


@router.get("/ingestors/details", response_model=List[IngestorDetail])
def list_ingestor_details(file_name: Optional[str] = Query(None, max_length=1024, description="Only the ingestors whose file_extensions match the end of this file name, without case: suggestions for a file")):
    '''
    The ingestors ingestion workers offer, sorted by name, with their description, the file extensions they
    handle, the deployments that declare them and whether a worker offering them runs now. Empty when
    ingestion is not enabled.
    '''
    if not get_settings().ingestion.enabled:
        return []
    with Session(get_engine()) as session:
        return ingestor_details(session, file_name)
