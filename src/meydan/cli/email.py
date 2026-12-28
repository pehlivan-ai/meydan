"""`meydan email`: the health of our email addresses.

meydan email check hello@example.com --selector google [--nameserver 1.1.1.1]
"""

import argparse

from meydan.cli.health import show


def add(top: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    about = "our email addresses"
    email = top.add_parser("email", help=about, description=about)
    email.set_defaults(run=_check)
    e = email.add_subparsers(dest="cmd", required=True)
    check = e.add_parser("check", help="MX, SPF, DKIM, DMARC of each address's domain")
    check.add_argument("address", nargs="+")
    check.add_argument("--selector", action="append", default=[], help="DKIM selector")
    check.add_argument("--nameserver", help="ask this DNS server (e.g. behind a VPN)")


def _check(args: argparse.Namespace) -> None:
    from meydan.channels.email import dns_health, dns_lookup

    for address in args.address:
        show(dns_health(address, selectors=args.selector, lookup=dns_lookup(args.nameserver)))
