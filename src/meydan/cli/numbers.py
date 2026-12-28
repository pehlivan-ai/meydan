"""`meydan numbers`: the WhatsApp numbers of a business account.

    meydan numbers list --account WABA_ID
    meydan numbers add --account WABA_ID --cc 90 --number 5551234567 --name "Brand"
    meydan numbers request-code PHONE_NUMBER_ID [--voice] [--language tr]
    meydan numbers verify PHONE_NUMBER_ID CODE
    meydan numbers register PHONE_NUMBER_ID          # asks for the 6-digit PIN
    meydan numbers profile PHONE_NUMBER_ID [--about ... --website ... ...]
    meydan numbers copy-profile FROM_ID TO_ID

Numbers need a token with whatsapp_business_management in WHATSAPP_ACCESS_TOKEN (never printed).
Bringing a number in: add -> request-code -> verify -> register -> profile; then subscribe the
app to the account's webhooks if it isn't yet, and sync it into the app (endpoints.sync).
"""

import argparse
import asyncio
import getpass
import os
import sys

from meydan.cli.health import show

PROFILE_FIELDS = ("about", "address", "description", "email", "vertical")


def add(top: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    about = "WhatsApp numbers of a business account"
    numbers = top.add_parser("numbers", help=about, description=about)
    numbers.set_defaults(run=_run)
    n = numbers.add_subparsers(dest="cmd", required=True)
    n.add_parser("list").add_argument("--account", required=True, help="WABA id")
    new = n.add_parser("add")
    new.add_argument("--account", required=True, help="WABA id")
    new.add_argument("--cc", required=True, help="country code, e.g. 90")
    new.add_argument("--number", required=True, help="national number, e.g. 5551234567")
    new.add_argument("--name", required=True, help="display name (reviewed by the channel)")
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


def _run(args: argparse.Namespace) -> None:
    from meydan.channels.whatsapp import GraphError

    try:
        asyncio.run(_ask(args))
    except GraphError as e:
        sys.exit(f"Graph API: {e}")


async def _ask(args: argparse.Namespace) -> None:
    cloud = _cloud(args)
    try:
        if args.cmd == "list":
            for u in await cloud.list_numbers(args.account):
                show(u)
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


def _cloud(args: argparse.Namespace):
    from meydan.channels.whatsapp import WhatsAppCloud

    token = os.environ.get("WHATSAPP_ACCESS_TOKEN", "")
    if not token:
        sys.exit("WHATSAPP_ACCESS_TOKEN is not set")
    return WhatsAppCloud(token, api_version=args.api_version)
