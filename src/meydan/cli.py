"""meydan's commands: sign in to an app, and look after our own numbers and email addresses.

    meydan                      # what you can do here
    meydan auth login --app https://app.example.com
    meydan auth status
    meydan auth logout

    python -m meydan.cli numbers list --account WABA_ID
    python -m meydan.cli numbers add --account WABA_ID --cc 90 --number 5551234567 --name "Brand"
    python -m meydan.cli numbers request-code PHONE_NUMBER_ID [--voice] [--language tr]
    python -m meydan.cli numbers verify PHONE_NUMBER_ID CODE
    python -m meydan.cli numbers register PHONE_NUMBER_ID          # asks for the 6-digit PIN
    python -m meydan.cli numbers profile PHONE_NUMBER_ID [--about ... --website ... ...]
    python -m meydan.cli numbers copy-profile FROM_ID TO_ID
    python -m meydan.cli email check hello@example.com --selector google [--nameserver 1.1.1.1]
    python -m meydan.cli data sync --metadata app.models:Base.metadata [--role sim] [--createdb]
    python -m meydan.cli data open --metadata app.models:Base.metadata [--minutes 60] < password
    python -m meydan.cli data close [--role sim]

Numbers need a token with whatsapp_business_management in WHATSAPP_ACCESS_TOKEN (never printed).
Bringing a number in: add -> request-code -> verify -> register -> profile; then subscribe the
app to the account's webhooks if it isn't yet, and sync it into the app (endpoints.sync).

`data` (meydan.data, docs/simulation.md) runs as the database's owner (DATABASE_URL): `sync` makes
the role read exactly what the app's data classes let cross and audits it (an app's deploy does
this after its migrations), `open` lets it sign in for a while with the password on stdin (made by
whoever connects; never an argument, never printed), `close` ends that.
"""

import argparse
import asyncio
import getpass
import os
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING

from meydan.auth import cli as auth_cli

if TYPE_CHECKING:
    from meydan.channels.base import EndpointUpdate

ABOUT = "The official CLI for building applications that are native to communication channels."
PROFILE_FIELDS = ("about", "address", "description", "email", "vertical")


def _show(u: "EndpointUpdate") -> None:
    from meydan.runtime.endpoints import checks_of, worst

    checks = checks_of(u.details)
    display = u.display if u.display != u.address.value else ""
    head = [u.address.value, display or "", u.name or "", u.status or "", u.quality or ""]
    if u.limit:
        head.append(u.limit)
    print(f"[{worst(checks) or '?'}] " + "  ".join(h for h in head if h))
    for c in checks:
        if c.level != "ok":
            print(f"    {c.level:4} {c.name}: {c.detail}")


def _cloud(args: argparse.Namespace):
    from meydan.channels.whatsapp import WhatsAppCloud

    token = os.environ.get("WHATSAPP_ACCESS_TOKEN", "")
    if not token:
        sys.exit("WHATSAPP_ACCESS_TOKEN is not set")
    return WhatsAppCloud(token, api_version=args.api_version)


def _numbers(args: argparse.Namespace) -> None:
    from meydan.channels.whatsapp import GraphError

    try:
        asyncio.run(_ask_numbers(args))
    except GraphError as e:
        sys.exit(f"Graph API: {e}")


async def _ask_numbers(args: argparse.Namespace) -> None:
    cloud = _cloud(args)
    try:
        if args.cmd == "list":
            for u in await cloud.list_numbers(args.account):
                _show(u)
        elif args.cmd == "add":
            number = "".join(ch for ch in args.number if ch.isdigit())
            new_id = await cloud.add_number(args.account, args.cc.lstrip("+"), number, args.name)
            print(f"added: {new_id}  next: request-code {new_id}")
        elif args.cmd == "request-code":
            await cloud.request_code(args.id, "VOICE" if args.voice else "SMS", args.language)
            print(f"code sent by {'voice call' if args.voice else 'SMS'}: next: verify {args.id}")
        elif args.cmd == "verify":
            await cloud.verify_code(args.id, args.code)
            print(f"verified: next: register {args.id}")
        elif args.cmd == "register":
            pin = os.environ.get("WHATSAPP_PIN") or getpass.getpass("6-digit PIN (keep it): ")
            if not (len(pin) == 6 and pin.isdigit()):
                sys.exit("the PIN is six digits")
            await cloud.register(args.id, pin)
            print("registered on the Cloud API")
        elif args.cmd == "profile":
            fields = {f: getattr(args, f) for f in PROFILE_FIELDS if getattr(args, f)}
            if args.website:
                fields["websites"] = args.website
            if fields:
                await cloud.set_profile(args.id, **fields)
            for key, value in (await cloud.profile(args.id)).items():
                print(f"{key}: {value}")
        elif args.cmd == "copy-profile":
            source = await cloud.profile(args.source)
            fields = {k: v for k, v in source.items() if k in (*PROFILE_FIELDS, "websites") and v}
            await cloud.set_profile(args.target, **fields)
            print("copied: " + ", ".join(sorted(fields)))
    finally:
        await cloud.aclose()


def _email(args: argparse.Namespace) -> None:
    from meydan.channels.email import dns_health, dns_lookup

    for address in args.address:
        _show(dns_health(address, selectors=args.selector, lookup=dns_lookup(args.nameserver)))


def _metadata(spec: str):
    import importlib

    module, _, attr = spec.partition(":")
    obj = importlib.import_module(module)
    for part in attr.split("."):
        obj = getattr(obj, part)
    return obj


def _data(args: argparse.Namespace) -> None:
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


def _start(topics: Mapping[str, argparse.ArgumentParser]) -> None:
    """Only `meydan`: a short answer to "what can I do here?", not an error."""
    print(f"{ABOUT}\n")
    width = max(map(len, topics))
    for name, topic in topics.items():
        print(f"  meydan {name:{width}}  {topic.description or ''}".rstrip())
    print("\nAdd --help to a command to see more.")


# Adds one topic with its commands, and says what runs them: `set_defaults(run=...)`.
# Its `description` is its line on the first screen.
AddTopic = Callable[["argparse._SubParsersAction[argparse.ArgumentParser]"], None]


def parser(more: Iterable[AddTopic] = ()) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="meydan", description=ABOUT)
    p.add_argument("--api-version", default="v25.0")
    top = p.add_subparsers(dest="area")
    p.set_defaults(run=lambda _: _start(top.choices))
    for add_topic in (auth_cli.add, *more):
        add_topic(top)

    about = "WhatsApp numbers of a business account"
    numbers = top.add_parser("numbers", help=about, description=about)
    numbers.set_defaults(run=_numbers)
    n = numbers.add_subparsers(dest="cmd", required=True)
    n.add_parser("list").add_argument("--account", required=True, help="WABA id")
    add = n.add_parser("add")
    add.add_argument("--account", required=True, help="WABA id")
    add.add_argument("--cc", required=True, help="country code, e.g. 90")
    add.add_argument("--number", required=True, help="national number, e.g. 5551234567")
    add.add_argument("--name", required=True, help="display name (reviewed by the channel)")
    code = n.add_parser("request-code")
    code.add_argument("id")
    code.add_argument("--voice", action="store_true", help="a call instead of SMS (landlines)")
    code.add_argument("--language", default="en_US")
    verify = n.add_parser("verify")
    verify.add_argument("id")
    verify.add_argument("code")
    n.add_parser("register").add_argument("id")
    profile = n.add_parser("profile")
    profile.add_argument("id")
    for f in PROFILE_FIELDS:
        profile.add_argument(f"--{f}")
    profile.add_argument("--website", action="append", help="repeat for two")
    copy = n.add_parser("copy-profile")
    copy.add_argument("source")
    copy.add_argument("target")

    about = "our email addresses"
    email = top.add_parser("email", help=about, description=about)
    email.set_defaults(run=_email)
    e = email.add_subparsers(dest="cmd", required=True)
    check = e.add_parser("check", help="MX, SPF, DKIM, DMARC of each address's domain")
    check.add_argument("address", nargs="+")
    check.add_argument("--selector", action="append", default=[], help="DKIM selector")
    check.add_argument("--nameserver", help="ask this DNS server (e.g. behind a VPN)")

    about = "the role a simulation reads through (meydan.data)"
    dat = top.add_parser("data", help=about, description=about)
    dat.set_defaults(run=_data)
    d = dat.add_subparsers(dest="cmd", required=True)
    for name in ("sync", "open", "close"):
        c = d.add_parser(name)
        c.add_argument("--role", default="sim")
        if name != "close":
            c.add_argument("--metadata", required=True, help="module:attr, e.g. app.models:md")
            c.add_argument("--audience", default="sim")
    d.choices["sync"].add_argument("--createdb", action="store_true")
    d.choices["open"].add_argument("--minutes", type=int, default=60)
    return p


def main(argv: Sequence[str] | None = None, more: Iterable[AddTopic] = ()) -> None:
    """`more`: an app's own topics, beside meydan's, in one command (docs/auth.md)."""
    args = parser(more).parse_args(argv)
    args.run(args)


if __name__ == "__main__":
    main()
