"""`meydan auth`: who you are. First on this computer, then to an app.

    meydan auth                   # who you are, and where you are signed in
    meydan auth --name Ayşe       # say it without a question, or change it
    meydan auth login --app https://app.example.com
    meydan auth logout

Only `login` and `logout` need a network. `login` proves who you are, by a code from your phone.
For the person at the keyboard, and for an agent that sets up an app for them: the agent runs
`login` and shows the code, the person sends it. The app serves `Auth(...).routes()` under /auth.
"""

import argparse
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress

from meydan.auth import me
from meydan.auth.client import (
    ClientError,
    NotSignedInError,
    Sessions,
    UnreachableError,
    app_url,
    call,
)

ASK_EVERY_S = 2


def add(top: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    about = "who you are, here and in the apps you sign in to"
    auth = top.add_parser("auth", help=about, description=about)
    auth.add_argument("--name", help="your name, to set it or to change it")
    auth.set_defaults(run=who)
    commands = auth.add_subparsers(dest="cmd")
    for name, run, about in (
        ("login", login, "sign in: you get a code, and send it from your phone"),
        ("logout", logout, "end the session"),
    ):
        command = commands.add_parser(name, help=about)
        command.add_argument("--app", help="the app's address (default: MEYDAN_APP, or the last)")
        command.set_defaults(run=run)


def signed_in(app: str | None = None) -> tuple[str, str]:
    """The app and the session token, for a command that needs a signed-in person."""
    sessions = Sessions()
    chosen = _app(app, sessions)
    return chosen, sessions.token(chosen)


def who(args: argparse.Namespace) -> None:
    with told():
        known = me.me()
        if known and args.name is None:
            print(f"You are {known.name}.")
        else:
            now = me.call_me(_ask() if args.name is None else args.name)
            print(f"Hello {now.name}. This is kept only on this computer.")
        for app in Sessions().apps():
            print(f"Signed in to {app}")


def _ask() -> str:
    if not sys.stdin.isatty():  # A program cannot answer a question.
        raise ClientError("Nobody yet. Run: meydan auth --name YOUR_NAME")
    try:
        return input("What is your name? ")
    except EOFError:
        raise ClientError("Stopped.") from None


def login(args: argparse.Namespace) -> None:
    with told():
        sessions = Sessions()
        app = _app(args.app, sessions)
        try:
            print(f"You are signed in to {app} already{_as(app, sessions.token(app))}.")
            return
        except NotSignedInError:
            pass
        started = call(app, "POST", "/auth/sign-in")
        minutes = round(started.data["expires_in_s"] / 60)
        print(f"Send this code from your phone:\n\n    {started.data['code']}\n")
        if started.data.get("link"):
            print(f"Or open: {started.data['link']}\n")
        print(f"Waiting. The code is good for {minutes} minutes.", flush=True)
        token = _wait(app, started.cookies, started.data["expires_in_s"])
        sessions.keep(app, token)
        print(f"Signed in to {app}{_as(app, token)}.")


def logout(args: argparse.Namespace) -> None:
    with told():
        app, token = signed_in(args.app)
        with suppress(NotSignedInError):  # It ended before: only the token here is left.
            call(app, "POST", "/auth/sign-out", token=token)
        Sessions().drop(app)
        print(f"Signed out of {app}.")


def _wait(app: str, secret: dict[str, str], seconds: int) -> str:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        time.sleep(ASK_EVERY_S)
        try:
            answer = call(app, "GET", "/auth/sign-in", cookies=secret)
        except UnreachableError:
            continue  # The code stays good while the network is away.
        if answer.data["status"] == "signed_in":
            return next(value for name, value in answer.cookies.items() if name not in secret)
        if answer.data["status"] == "expired":
            break
    raise ClientError("Nobody sent the code in time. Run: meydan auth login")


def _as(app: str, token: str) -> str:
    """The name that the app knows. It can know none: then nothing is said."""
    name = call(app, "GET", "/auth/session", token=token).data["name"]
    return f", as {name}" if name else ""


def _app(typed: str | None, sessions: Sessions) -> str:
    chosen = typed or os.environ.get("MEYDAN_APP") or sessions.current()
    if not chosen:
        raise ClientError("Which app? Add --app, for example --app https://app.example.com")
    return app_url(chosen)


@contextmanager
def told() -> Iterator[None]:
    """A failure is one plain line and exit code 1, not a traceback."""
    try:
        yield
    except ClientError as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        sys.exit("Stopped.")
