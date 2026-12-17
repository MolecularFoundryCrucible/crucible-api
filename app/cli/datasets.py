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
    sizes.set_defaults(handler=_run_sizes)


def _run_sizes(args: argparse.Namespace) -> int:
    from app.api.dependencies import get_engine

    with get_engine().begin() as connection:
        if args.commit:
            changed = connection.execute(text(f"UPDATE public.dataset SET size = files.total FROM (SELECT d.id, files.total {_STALE}) files WHERE dataset.id = files.id")).rowcount
            print(f"Updated the size of {changed} datasets", file=sys.stderr)
        else:
            stale = connection.execute(text(f"SELECT count(*) {_STALE}")).scalar_one()
            print(f"{stale} datasets have a size that differs from their files; run again with --commit to update them", file=sys.stderr)
    return 0
