import argparse
import sys


def register(groups: argparse._SubParsersAction) -> None:
    commands = groups.add_parser("workers", help="List and retire deployments of workers").add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="List the deployments of workers, what each declares and how many of its workers are live")
    listing.set_defaults(handler=_run_list)
    forget = commands.add_parser(
        "forget",
        help="Remove a deployment that is no longer deployed",
        description="Removes what the deployment declares; its ingestors and pipelines that nothing else offers are retired, and requests and runs still waiting for them fail. Stop its workers first. A dry run unless --commit is given; succeeds when there is no such deployment.",
    )
    forget.add_argument("deployment")
    forget.add_argument("--commit", action="store_true", help="Remove it; without it nothing is changed")
    forget.set_defaults(handler=_run_forget)
    retire = commands.add_parser(
        "retire",
        help="Retire one ingestor or pipeline",
        description="Takes it out of every deployment and fails the requests or runs still waiting for it. A live worker that still offers it keeps it, and nothing fails: stop or upgrade that worker first. A dry run unless --commit is given.",
    )
    retire.add_argument("kind", choices=("ingestion", "postprocessing"))
    retire.add_argument("name")
    retire.add_argument("--commit", action="store_true", help="Retire it; without it nothing is changed")
    retire.set_defaults(handler=_run_retire)


def _run_list(args: argparse.Namespace) -> int:
    from sqlmodel import Session

    from app.api.dependencies import get_engine
    from app.services.workers.registry import list_deployments

    with Session(get_engine()) as session:
        for deployment in list_deployments(session):
            names = ",".join(capability.name for capability in deployment.capabilities) or "-"
            print(f"{deployment.name}\t{deployment.kind}\tlive={deployment.running}\tscales_to_zero={deployment.scales_to_zero}\tlast_seen_at={deployment.last_seen_at.isoformat()}\t{names}")
    return 0


def _run_forget(args: argparse.Namespace) -> int:
    from app.api.dependencies import get_engine
    from app.services.workers.retirement import remove_deployment

    result = remove_deployment(get_engine(), args.deployment, commit=args.commit)
    if not result.removed:
        print(f"No deployment {args.deployment}", file=sys.stderr)
        return 0
    _report(args.commit, f"remove deployment {args.deployment}", result.retired)
    return 0


def _run_retire(args: argparse.Namespace) -> int:
    from app.api.dependencies import get_engine
    from app.services.workers.retirement import retire_capability

    retired = retire_capability(get_engine(), args.kind, args.name, commit=args.commit)
    _report(args.commit, f"retire {args.kind} {args.name}", retired)
    if not retired:
        print(f"{args.name} is still offered by a live worker; nothing was retired", file=sys.stderr)
        return 1
    return 0


def _report(commit: bool, action: str, retired) -> None:
    print(("done: " if commit else "dry run, would ") + action)
    for item in retired:
        print(f"retired {item.kind} {item.name}: {item.failed} waiting {'failed' if commit else 'would fail'}")
