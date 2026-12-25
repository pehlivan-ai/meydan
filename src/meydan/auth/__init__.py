"""Who may use the app: sign in by proving control of an address, sessions, grants (docs/auth.md).

The core (this package) has no web framework; `meydan.auth.web` (extra `api`) turns it into FastAPI
routes and dependencies, and `meydan.auth.cli` (no extra) signs a person in from a terminal.
"""

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from meydan.auth.core import (
        AuthConfig,
        CodeSignIn,
        CodeToSend,
        Principal,
        SignInStart,
        claim,
        grant,
        issue_service_key,
        principal,
        reject,
        revoke,
        revoke_service_key,
        scopes_of,
        send_code,
        sign_in_interceptor,
        sign_out,
        start_code_sign_in,
        start_sign_in,
        verify_code,
    )

__all__ = [
    "AuthConfig",
    "CodeSignIn",
    "CodeToSend",
    "Principal",
    "SignInStart",
    "claim",
    "grant",
    "issue_service_key",
    "principal",
    "reject",
    "revoke",
    "revoke_service_key",
    "scopes_of",
    "send_code",
    "sign_in_interceptor",
    "sign_out",
    "start_code_sign_in",
    "start_sign_in",
    "verify_code",
]


def __getattr__(name: str) -> Any:
    """Load the core when it is first used: the terminal side needs no database driver."""
    if name == "core" or name in __all__:
        core = importlib.import_module("meydan.auth.core")
        return core if name == "core" else getattr(core, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
