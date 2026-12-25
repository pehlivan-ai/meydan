"""The other side of `meydan.auth.web`: a program on a person's computer, signed in to an app.

Only Python, no extra. The session token is kept in one file that only this person can read
(`~/.meydan/sessions.json`, or MEYDAN_HOME). It is sent only to the app that gave it: over https, or
to this computer, and never on to where a redirect points.
"""

import json
import os
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

THIS_COMPUTER = ("localhost", "127.0.0.1", "::1")
TIMEOUT_S = 30


class ClientError(Exception):
    """The message tells the person what to do."""


class UnreachableError(ClientError):
    pass


class NotSignedInError(ClientError):
    pass


@dataclass(frozen=True)
class Reply:
    data: Any
    cookies: dict[str, str] = field(default_factory=dict, repr=False)


def app_url(typed: str) -> str:
    """The address of an app, checked: a session must not travel where others can read it."""
    url = typed.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment:
        raise ClientError(
            f"{typed!r} is not the address of an app. Example: https://app.example.com"
        )
    if parts.username or parts.password:
        raise ClientError("Leave the name and the password out of the address.")
    if parts.scheme == "http" and parts.hostname not in THIS_COMPUTER:
        raise ClientError("Use https. Plain http is only for an app on this computer.")
    return url


class _StayHere(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: Any) -> None:
        return None  # The redirect comes back as an error, and the token goes nowhere.


_opener = urllib.request.build_opener(_StayHere)


def call(
    app: str,
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: Any = None,
    cookies: dict[str, str] | None = None,
) -> Reply:
    headers = {"Accept": "application/json", "User-Agent": "meydan-cli"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if cookies:
        headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in cookies.items())
    if body is not None:
        headers["Content-Type"] = "application/json"
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(app_url(app) + path, data, headers, method=method)
    try:
        with _opener.open(request, timeout=TIMEOUT_S) as answer:
            text = answer.read()
            jar: SimpleCookie = SimpleCookie()
            for line in answer.headers.get_all("Set-Cookie") or []:
                jar.load(line)
            given = {name: morsel.value for name, morsel in jar.items() if morsel.value}
            return Reply(json.loads(text) if text else None, given)
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise NotSignedInError(
                f"You are not signed in to {app}. Run: meydan auth login"
            ) from error
        raise ClientError(f"{app} refused: {_why(error)}") from error
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        raise UnreachableError(
            f"{app} does not answer: {getattr(error, 'reason', error)}"
        ) from error
    except ValueError as error:
        raise ClientError(f"{app}{path} did not answer as a meydan app does.") from error


def _why(error: urllib.error.HTTPError) -> str:
    try:
        why = json.loads(error.read())["detail"]
    except (ValueError, KeyError, TypeError):
        why = None
    return why if isinstance(why, str) else f"{error.code} {error.reason}"


class Sessions:
    """The apps this person is signed in to. The last one is the current one."""

    def __init__(self, file: Path | None = None):
        home = Path(os.environ.get("MEYDAN_HOME") or Path.home() / ".meydan")
        self.file = file or home / "sessions.json"

    def current(self) -> str | None:
        return self._read()["current"]

    def token(self, app: str) -> str:
        found = self._read()["tokens"].get(app)
        if not found:
            raise NotSignedInError(
                f"You are not signed in to {app}. Run: meydan auth login --app {app}"
            )
        return found

    def keep(self, app: str, token: str) -> None:
        kept = self._read()
        self._write({"current": app, "tokens": {**kept["tokens"], app: token}})

    def drop(self, app: str) -> None:
        kept = self._read()
        tokens = {a: t for a, t in kept["tokens"].items() if a != app}
        current = kept["current"] if kept["current"] != app else None
        self._write({"current": current, "tokens": tokens})

    def _read(self) -> dict[str, Any]:
        try:
            return json.loads(self.file.read_text())
        except FileNotFoundError:
            return {"current": None, "tokens": {}}
        except ValueError as error:
            raise ClientError(f"{self.file} cannot be read. Remove it, then sign in.") from error

    def _write(self, kept: dict[str, Any]) -> None:
        self.file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle, draft = tempfile.mkstemp(dir=self.file.parent)  # 0600: only this person reads it
        with os.fdopen(handle, "w") as out:
            json.dump(kept, out)
        os.replace(draft, self.file)
