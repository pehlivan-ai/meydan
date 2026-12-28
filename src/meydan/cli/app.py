"""`meydan app`: the app that you build.

meydan app create pilates     # a folder with a small app that works
"""

import argparse
import re
import shutil
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

TEMPLATE = Path(__file__).parent / "template"
# One way to put an app on a server (Google Cloud), for who wants it. A new app has no server yet.
LATER = (".github", "deploy", "scripts")


def add(top: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    about = "the app that you build"
    app = top.add_parser("app", help=about, description=about)
    app.set_defaults(run=lambda _: app.print_help())
    commands = app.add_subparsers(dest="cmd")
    new = commands.add_parser("create", help="a folder with a small app that works")
    new.add_argument("name", help="its name and its folder, for example pilates")
    new.set_defaults(run=create)


def create(args: argparse.Namespace) -> None:
    name = args.name
    if not re.fullmatch(r"[a-z][a-z0-9]*(-[a-z0-9]+)*", name):
        sys.exit("Use small letters a-z, numbers and dashes, for example ayse-pilates.")
    folder = Path.cwd() / name
    if folder.exists():
        sys.exit(f"{name}/ is here already. Nothing changed.")
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix=f".{name}-") as draft:
        made = Path(draft) / name  # The folder shows only when it is complete.
        shutil.copytree(TEMPLATE, made, ignore=_left_out)
        _fill(made, name)
        made.rename(folder)
    print(f"Created {name}/\n")
    print("  app/agent.py   what your app says")
    print("  app/tables.py  what it remembers")
    print(f"\nNext: {name}/README.md says how to talk to it.")


def _left_out(folder: str, names: list[str]) -> set[str]:
    made_by_tools = {"__pycache__", ".venv", ".ruff_cache", ".pytest_cache", "uv.lock", ".env"}
    return made_by_tools | (set(LATER) if Path(folder) == TEMPLATE else set())


def _fill(made: Path, name: str) -> None:
    (made / "gitignore").rename(made / ".gitignore")
    shutil.copy(made / ".env.example", made / ".env")
    _write(made / "README.md", "# app\n", f"# {name}\n")
    _write(made / "pyproject.toml", 'name = "app"', f'name = "{name}"')
    # The template fits this release. A newer one can need a migration (its CHANGELOG says so).
    _write(
        made / "pyproject.toml",
        '"meydan[api,runtime]"',
        f'"meydan[api,runtime]=={version("meydan")}"',
    )


def _write(file: Path, old: str, new: str) -> None:
    text = file.read_text()
    if old not in text:
        raise RuntimeError(f"the template changed: {old!r} is not in {file.name}")
    file.write_text(text.replace(old, new, 1))
