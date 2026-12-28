"""The command `meydan`. Each topic keeps its own commands. This file only collects them.

Experimental: the commands and their output can change in each release.
"""

import argparse
from collections.abc import Callable, Iterable, Mapping, Sequence

from meydan.auth import cli as auth
from meydan.auth import me
from meydan.cli import app, data, email, numbers

ABOUT = "The official CLI for building applications that are native to communication channels."

# Adds one topic with its commands, and says what runs them: `set_defaults(run=...)`.
# Its `description` is its line on the first screen.
AddTopic = Callable[["argparse._SubParsersAction[argparse.ArgumentParser]"], None]


def main(argv: Sequence[str] | None = None, more: Iterable[AddTopic] = ()) -> None:
    """`more`: an app's own topics, beside meydan's, in one command (docs/auth.md)."""
    args = parser(more).parse_args(argv)
    args.run(args)


def parser(more: Iterable[AddTopic] = ()) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="meydan", description=ABOUT)
    p.add_argument("--api-version", default="v25.0")
    top = p.add_subparsers(dest="area")
    p.set_defaults(run=lambda _: _start(top.choices))
    for add in (auth.add, app.add, *more, numbers.add, email.add, data.add):
        add(top)
    return p


def _start(topics: Mapping[str, argparse.ArgumentParser]) -> None:
    """Only `meydan`: a short answer to "what can I do here?", not an error."""
    print(f"{ABOUT}\n")
    width = max(map(len, topics))
    for name, topic in topics.items():
        print(f"  meydan {name:{width}}  {topic.description or ''}".rstrip())
    with auth.told():
        you = me.me()
    print(f"\nYou are {you.name}." if you else "\nStart here: meydan auth")
    print("Add --help to a command to see more. Experimental: commands can still change.")
