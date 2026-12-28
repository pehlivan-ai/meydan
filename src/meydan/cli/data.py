"""`meydan data`: the role a simulation reads through.

    meydan data sync --metadata app.models:Base.metadata [--role sim] [--createdb]
    meydan data open --metadata app.models:Base.metadata [--minutes 60] < password
    meydan data close [--role sim]

`data` (meydan.data, docs/simulation.md) runs as the database's owner (DATABASE_URL): `sync` makes
the role read exactly what the app's data classes let cross and audits it (an app's deploy does
this after its migrations), `open` lets it sign in for a while with the password on stdin (made by
whoever connects; never an argument, never printed), `close` ends that.
"""

import argparse
import os
import sys


def add(top: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    about = "the role a simulation reads through (meydan.data)"
    dat = top.add_parser("data", help=about, description=about)
    dat.set_defaults(run=_run)
    d = dat.add_subparsers(dest="cmd", required=True)
    for name in ("sync", "open", "close"):
        c = d.add_parser(name)
        c.add_argument("--role", default="sim")
        if name != "close":
            c.add_argument("--metadata", required=True, help="module:attr, e.g. app.models:md")
            c.add_argument("--audience", default="sim")
    d.choices["sync"].add_argument("--createdb", action="store_true")
    d.choices["open"].add_argument("--minutes", type=int, default=60)


def _metadata(spec: str):
    import importlib

    module, _, attr = spec.partition(":")
    obj = importlib.import_module(module)
    for part in attr.split("."):
        obj = getattr(obj, part)
    return obj


def _run(args: argparse.Namespace) -> None:
    from sqlalchemy import create_engine

    from meydan import data

    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL: the database owner's URL")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            if args.cmd == "close":
                data.close_role(conn, args.role)
                print(f"{args.role}: closed")
                return
            md = _metadata(args.metadata)
            plan = data.plan(md, args.audience)
            if args.cmd == "sync":
                data.sync_role(conn, plan, md, args.role, createdb=args.createdb)
                print(f"{args.role}: {len(plan.copies)} tables to copy, {len(plan.counts)} "
                      f"counted, {len(plan.stays)} it cannot read; audit clean")  # fmt: skip
            else:
                until = data.open_role(conn, plan, args.role, sys.stdin.readline().strip(),
                                       args.minutes)  # fmt: skip
                print(f"{args.role}: open until {until:%Y-%m-%d %H:%M} UTC; audit clean")
    except data.DataError as e:
        sys.exit(str(e))
    finally:
        engine.dispose()
