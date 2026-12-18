import argparse
import sys

from sqlalchemy import text


_STALE = """
    FROM public.dataset d
    CROSS JOIN LATERAL (SELECT sum(f.size) AS total FROM public.associatedfile f WHERE f.dataset_id = d.id) files
    WHERE d.size IS DISTINCT FROM files.total
"""


def register(groups: argparse._SubParsersAction) -> None:
    commands = groups.add_parser("datasets", help="Maintain datasets").add_subparsers(dest="command", required=True)
    sizes = commands.add_parser(
        "sizes",
        help="Set each dataset's size to the total size of its files; run once after upgrading to this release",
        description="Reports the datasets whose size differs from the total size of their files. A dry run unless --commit is given; safe to run again.",
    )
    sizes.add_argument("--commit", action="store_true", help="Write the sizes; without it nothing is changed")
    sizes.add_argument("--yes-this-is-production", action="store_true", help="Allow --commit against the production database (ALEMBIC_PRODUCTION_DATABASE)")
    sizes.set_defaults(handler=_run_sizes)


BATCH = 1000


def _run_sizes(args: argparse.Namespace) -> int:
    from app.api.dependencies import get_engine
    from app.cli.db import _refuse_unconfirmed_production

    engine = get_engine()
    with engine.begin() as connection:
        database = connection.execute(text("SELECT current_database()")).scalar()
        stale = connection.execute(text(f"SELECT d.id {_STALE} ORDER BY d.id")).scalars().all()
    if not args.commit:
        print(f"{len(stale)} datasets have a size that differs from their files; run again with --commit to update them", file=sys.stderr)
        return 0
    _refuse_unconfirmed_production(args, database)
    changed = 0
    for start in range(0, len(stale), BATCH):
        ids = stale[start:start + BATCH]
        with engine.begin() as connection:
            # Lock first, so the UPDATE's snapshot includes file changes committed while it waited.
            connection.execute(text("SELECT 1 FROM public.dataset WHERE id = ANY(:ids) ORDER BY id FOR NO KEY UPDATE"), {"ids": ids})
            changed += connection.execute(text(
                "UPDATE public.dataset d SET size = files.total "
                "FROM (SELECT d.id, (SELECT sum(f.size) FROM public.associatedfile f WHERE f.dataset_id = d.id) AS total "
                "FROM public.dataset d WHERE d.id = ANY(:ids)) files "
                "WHERE d.id = files.id AND d.size IS DISTINCT FROM files.total"
            ), {"ids": ids}).rowcount
    print(f"Updated the size of {changed} datasets", file=sys.stderr)
    return 0
