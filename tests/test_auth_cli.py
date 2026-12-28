"""`meydan auth` from a terminal, against an app that really listens on this computer."""

import io
import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import T0, FakeChannel, msg, receive, runtime
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from meydan import cli
from meydan.auth import AuthConfig, sign_in_interceptor
from meydan.auth import cli as auth_cli
from meydan.auth.client import (
    ClientError,
    NotSignedInError,
    Sessions,
    UnreachableError,
    app_url,
    call,
)
from meydan.auth.web import Auth

AYSE = "+15550001001"  # a fake number: this is a public repository


def anyone(_conn, _actor_id, _audience):
    return True


async def silent(_turn):
    return []


@pytest.fixture
def app(db, tmp_path, monkeypatch):
    """The app's address, and the runtime that hears what people send."""
    engine, t = db
    rt = runtime(db, silent, FakeChannel())
    rt.intercept = [sign_in_interceptor(t, allowed=anyone)]
    auth = Auth(engine, t, AuthConfig(audience="app", code_prefix="APP"))
    api = FastAPI()
    api.include_router(auth.routes(), prefix="/auth")

    class Listens(BaseHTTPRequestHandler):
        def answer(self):
            if self.path.startswith("/away"):
                self.send_response(307)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/auth/x")
                self.end_headers()
                return
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            # A new client for each request: only what the terminal sends goes in.
            said = TestClient(api).request(
                self.command, self.path, headers=dict(self.headers), content=body
            )
            self.send_response(said.status_code)
            for name, value in said.headers.multi_items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(said.content)

        do_GET = do_POST = answer  # noqa: N815 (names of http.server)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Listens)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("MEYDAN_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MEYDAN_APP", raising=False)
    monkeypatch.setattr(auth_cli, "ASK_EVERY_S", 0.02)
    yield f"http://127.0.0.1:{server.server_port}", rt
    server.shutdown()
    server.server_close()


def sends_the_code(rt, monkeypatch, capsys, mid="w1"):
    """The person sends the code that the terminal shows, while the terminal waits."""
    wait, shown = auth_cli._wait, []

    def waiting(*args):
        shown.append(capsys.readouterr().out)
        code = re.search(r"APP-\w+", shown[0])[0]
        receive(rt, [msg(mid, code, T0, sender=AYSE)])
        return wait(*args)

    monkeypatch.setattr(auth_cli, "_wait", waiting)
    return shown


def test_login_status_logout(app, monkeypatch, capsys, tmp_path):
    url, rt = app
    shown = sends_the_code(rt, monkeypatch, capsys)
    cli.main(["auth", "login", "--app", url + "/"])
    assert "good for 5 minutes" in shown[0]
    with rt.engine.begin() as c:
        c.execute(update(rt.t.actors).where(rt.t.actors.c.kind == "person").values(name="Ayşe"))

    cli.main(["auth", "login"])  # the last app is the current one
    assert "already, as Ayşe" in capsys.readouterr().out

    file = tmp_path / "home" / "sessions.json"
    token = json.loads(file.read_text())["tokens"][url]
    assert file.stat().st_mode & 0o777 == 0o600
    with rt.engine.connect() as c:
        assert token not in c.scalars(select(rt.t.sessions.c.token_hash)).all()

    cli.main(["auth", "logout"])
    with pytest.raises(NotSignedInError):  # ended in the app, not only forgotten here
        call(url, "GET", "/auth/session", token=token)
    with pytest.raises(SystemExit, match="Which app"):
        cli.main(["auth", "logout"])


def test_logout_when_the_app_ended_the_session_before(app, monkeypatch, capsys):
    url, rt = app
    sends_the_code(rt, monkeypatch, capsys)
    cli.main(["auth", "login", "--app", url])
    with rt.engine.begin() as c:
        c.execute(update(rt.t.sessions).values(revoked_at=text("now()")))
    with pytest.raises(NotSignedInError, match="meydan auth login"):
        call(url, "GET", "/auth/session", token=Sessions().token(url))
    cli.main(["auth", "logout"])
    assert Sessions().current() is None


def test_a_code_that_nobody_sends(app, monkeypatch):
    url, rt = app
    wait = auth_cli._wait

    def too_late(*args):
        with rt.engine.begin() as c:
            c.execute(update(rt.t.sign_ins).values(expires_at=text("now() - interval '1 s'")))
        return wait(*args)

    monkeypatch.setattr(auth_cli, "_wait", too_late)
    with pytest.raises(SystemExit, match="Nobody sent the code in time"):
        cli.main(["auth", "login", "--app", url])
    assert Sessions().current() is None


def test_a_redirect_does_not_get_the_token(app):
    url, _ = app
    with pytest.raises(ClientError, match="307"):
        call(f"{url}/away", "GET", "/auth/session", token="secret")


def test_where_a_session_may_travel():
    assert app_url(" https://app.example.com/ ") == "https://app.example.com"
    assert app_url("http://localhost:8000") == "http://localhost:8000"
    for wrong in (
        "http://app.example.com",
        "http://localhost.example.com",
        "ftp://app.example.com",
        "app.example.com",
        "https://ayse:word@app.example.com",
        "https://app.example.com?x=1",
    ):
        with pytest.raises(ClientError):
            app_url(wrong)
    with pytest.raises(UnreachableError):
        call("http://127.0.0.1:9", "GET", "/auth/session")


def test_an_app_adds_its_own_commands(capsys):
    def add(top):
        top.add_parser("rooms").set_defaults(run=lambda args: print("the garden"))

    cli.main(["rooms"], more=[add])
    assert capsys.readouterr().out == "the garden\n"


def test_only_the_command_says_what_you_can_do(capsys):
    def add(top):
        top.add_parser("rooms", description="the rooms of this app")

    cli.main([], more=[add])
    shown = capsys.readouterr().out
    assert shown.startswith(cli.ABOUT)
    assert "meydan auth " in shown and "the rooms of this app" in shown


def test_who_you_are_on_this_computer(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MEYDAN_HOME", str(tmp_path / "home"))
    file = tmp_path / "home" / "me.json"
    monkeypatch.setattr("sys.stdin", io.StringIO())
    with pytest.raises(SystemExit, match="meydan auth --name"):  # a program gets no question
        cli.main(["auth"])
    assert not file.exists()

    cli.main(["auth", "--name", "Ayşe"])
    first = json.loads(file.read_text())
    assert file.stat().st_mode & 0o777 == 0o600
    cli.main(["auth", "--name", " Ayşe Kaya "])
    assert json.loads(file.read_text()) == {"id": first["id"], "name": "Ayşe Kaya"}

    Sessions().keep("https://app.example.com", "a token")
    capsys.readouterr()
    cli.main(["auth"])
    assert capsys.readouterr().out == "You are Ayşe Kaya.\nSigned in to https://app.example.com\n"


def test_the_terminal_side_needs_no_extra():
    """Signing in must not need a database driver or a web framework."""
    code = (
        "import sys\n"
        "for name in ('sqlalchemy', 'fastapi', 'httpx', 'psycopg'): sys.modules[name] = None\n"
        "from meydan.cli import parser\n"
        "parser().parse_args(['auth', 'login'])\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
