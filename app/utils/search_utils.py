from collections.abc import Sequence
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import func, literal, or_, text

from app.api.dependencies import get_trgm_search_threshold
from app.tables import Dataset, Instrument, Project, Sample, User


MAX_SEARCH_QUERY_LENGTH = 200
MAX_SEARCH_QUERY_TOKENS = 10
SEARCH_QUERY_LIMIT_DESCRIPTION = (
    f"Queries may contain at most {MAX_SEARCH_QUERY_LENGTH} characters and "
    f"{MAX_SEARCH_QUERY_TOKENS} terms."
)


@dataclass(frozen=True)
class NameSearch:
    """What a name search matches: `fields` by trigram word similarity, `prefix_fields` also by
    their start. Each field needs a trigram index (`trigram_index` in app/tables.py)."""
    fields: tuple
    prefix_fields: tuple
    tie_break: object


NAME_SEARCHES = {
    "dataset": NameSearch((Dataset.dataset_name,), (Dataset.dataset_name,), Dataset.unique_id),
    "sample": NameSearch((Sample.sample_name,), (Sample.sample_name,), Sample.unique_id),
    "project": NameSearch((Project.project_id, Project.title), (Project.project_id,), Project.unique_id),
    "user": NameSearch((User.first_name, User.last_name, User.username), (User.first_name, User.last_name, User.username), User.unique_id),
    "instrument": NameSearch(
        (Instrument.instrument_name, Instrument.instrument_type, Instrument.manufacturer),
        (Instrument.instrument_name,),
        Instrument.unique_id,
    ),
}


def normalize_search_query(query: str) -> tuple[str, list[str]]:
    normalized = " ".join(query.lower().split())
    if not normalized:
        raise HTTPException(
            status_code=422,
            detail="Search query must contain a non-whitespace character",
        )
    if len(normalized) > MAX_SEARCH_QUERY_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"Search query may contain at most {MAX_SEARCH_QUERY_LENGTH} characters",
        )
    tokens = normalized.split()
    if len(tokens) > MAX_SEARCH_QUERY_TOKENS:
        raise HTTPException(
            status_code=422,
            detail=f"Search query may contain at most {MAX_SEARCH_QUERY_TOKENS} terms",
        )
    return normalized, tokens


def configure_trigram_search(session, threshold: float) -> None:
    if not 0 <= threshold <= 1:
        raise ValueError("trgm_search_threshold must be between 0 and 1")
    session.execute(
        text("SELECT set_config('pg_trgm.word_similarity_threshold', :threshold, true)"),
        {"threshold": str(threshold)},
    )


def _escape_like(value: str) -> str:
    return value.replace("/", "//").replace("%", "/%").replace("_", "/_")


def apply_trigram_search(query, tokens: Sequence[str], fields, prefix_fields=()):
    for token in tokens:
        # ILIKE, unlike lower() LIKE, can use the column's trigram index.
        predicates = [field.ilike(_escape_like(token) + "%", escape="/") for field in prefix_fields]
        predicates.extend(literal(token).op("<%")(field) for field in fields)
        query = query.where(or_(*predicates))
    return query


def trigram_rank(query: str, fields):
    scores = [func.coalesce(func.word_similarity(query, field), 0) for field in fields]
    return scores[0] if len(scores) == 1 else func.greatest(*scores)


def name_search(session, statement, search: NameSearch, q: str, limit: int):
    """`statement` narrowed to rows matching `q`, best match first, at most `limit` rows."""
    normalized_q, tokens = normalize_search_query(q)
    configure_trigram_search(session, get_trgm_search_threshold())
    statement = apply_trigram_search(statement, tokens, search.fields, search.prefix_fields)
    return statement.order_by(trigram_rank(normalized_q, search.fields).desc(), search.tie_break.desc()).limit(limit)
