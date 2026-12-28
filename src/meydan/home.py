"""What the command `meydan` keeps on this computer: `~/.meydan`, or MEYDAN_HOME.

Each file is readable only by this person.
"""

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def home() -> Path:
    return Path(os.environ.get("MEYDAN_HOME") or Path.home() / ".meydan")


def write(file: Path, kept: Any) -> None:
    """All of the file or nothing: a stop in the middle leaves the old one."""
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, draft = tempfile.mkstemp(dir=file.parent)  # 0600: only this person reads it
    with os.fdopen(handle, "w") as out:
        json.dump(kept, out)
    os.replace(draft, file)
