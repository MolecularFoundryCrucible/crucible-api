"""Generic SQL helpers: the engine, upserts, offset and keyset pages."""
import urllib.parse

from sqlalchemy import and_, false, func, or_
from sqlalchemy.dialects import postgresql, sqlite
from sqlmodel import create_engine, select

from app.config import get_secret, get_settings, load_env_file


def setup_engine(env_file=None):
    load_env_file(env_file)
    password = get_secret('PGDB_PW')
    if password is None:
        return
    encoded_pw = urllib.parse.quote_plus(password)
    db = get_settings().db
    db_url = f'postgresql+psycopg2://{db.username}:{encoded_pw}@{db.server}/{db.database}'
    engine = create_engine(
        db_url,
        echo=False,
        pool_size=db.pool_size,
        max_overflow=db.max_overflow,
        pool_timeout=db.pool_timeout,
        pool_recycle=db.pool_recycle,
        pool_pre_ping=True,
        hide_parameters=True,
    )
    return(engine)


def dialect_insert(session):
    """The INSERT construct of the session's dialect, which has on_conflict_do_nothing and on_conflict_do_update."""
    return postgresql.insert if session.get_bind().dialect.name == "postgresql" else sqlite.insert


def only_update(session, cls, where, **kwargs):
    statement = select(cls).where(where)
    obj = session.exec(statement).first()
    if not obj:
        return None
    
    for key, value in kwargs.items():
        setattr(obj, key, value)
    session.add(obj)
    return obj


def add_or_update(session, cls, where, **kwargs):
    statement = select(cls).where(where)
    obj = session.exec(statement).first()
    if obj:
        for key, value in kwargs.items():
            setattr(obj, key, value)
    else:
        obj = cls(**kwargs)
    session.add(obj)
    return obj


def offset_page(session, query, limit: int, offset: int) -> tuple[int, list]:
    """The total number of rows the query matches, and the rows of one offset page."""
    total = session.exec(select(func.count()).select_from(query.subquery())).one()
    return total, session.exec(query.offset(offset).limit(limit)).all()


def keyset_after(sort_expressions, position, id_column, last_id, ascending: bool):
    """Rows after (sort position, id) in an order by the sort expressions with NULLs last, then id."""
    predicates, equal_prefix = [], []
    for expression, value in zip(sort_expressions, position):
        if value is None:
            strict, equality = false(), expression.is_(None)
        else:
            strict = or_(expression > value if ascending else expression < value, expression.is_(None))
            equality = expression == value
        predicates.append(and_(*equal_prefix, strict))
        equal_prefix.append(equality)
    predicates.append(and_(*equal_prefix, id_column > last_id if ascending else id_column < last_id))
    return or_(*predicates)


def keyset_order(sort_expressions, id_column, ascending: bool) -> list:
    if ascending:
        return [expression.asc().nulls_last() for expression in sort_expressions] + [id_column.asc()]
    return [expression.desc().nulls_last() for expression in sort_expressions] + [id_column.desc()]
