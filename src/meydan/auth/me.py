"""Who you are on this computer: a name that you say, before any app knows you.

You get an id with your name. The name can change, the id stays: a platform or an app can later know
you by it. It is a label and proves nothing. A sign-in proves who you are, to one app.
"""

import json
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from meydan import home
from meydan.auth.client import ClientError


@dataclass(frozen=True)
class Me:
    id: str
    name: str


def me() -> Me | None:
    try:
        return Me(**json.loads(_file().read_text()))
    except FileNotFoundError:
        return None
    except (ValueError, TypeError) as error:
        raise ClientError(f"{_file()} cannot be read. Remove it, then run: meydan auth") from error


def call_me(name: str) -> Me:
    name = name.strip()
    if not name:
        raise ClientError("A name cannot be empty.")
    known = me()
    now = Me(known.id if known else str(uuid.uuid4()), name)
    home.write(_file(), asdict(now))
    return now


def _file() -> Path:
    return home.home() / "me.json"
