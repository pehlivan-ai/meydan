"""What an ad network answers, so that a conversion can be told to it (meydan.marketing).

Everything particular to one network is behind these: its events' names, its click id, its time
limits, what it needs to be set up. `Signals` knows none of it. meydan has Meta's (`meta`); an app
may bring its own.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol


class SignalError(Exception):
    """A network refused or could not be reached; `retryable` says whether trying again helps.
    Never carries the token."""

    def __init__(self, reason: str, *, retryable: bool):
        super().__init__(reason)
        self.retryable = retryable


@dataclass(frozen=True)
class Signal:
    """One conversion as it goes to a network."""

    event_name: str
    event_id: str  # the outcome's id: the network takes the same event once
    at: datetime
    click_id: str
    value: Decimal | None = None
    currency: str | None = None


class Network(Protocol):
    """An ad network. Build it with the events it is to be told; it refuses at once a name the
    network would refuse later."""

    network: str  # its name, as encounters carry it ("meta")
    events: Mapping[str, str]  # the app's conversion -> the network's event; the rest stay home
    event_window: timedelta  # how old an event may be when it is told
    click_window: timedelta | None  # how long before the event its click may be; None: however

    @property
    def ready(self) -> bool:
        """What it needs is given. Until then signals wait."""
        ...

    async def send(self, signal: Signal) -> dict[str, Any]:
        """The network's answer, or SignalError."""
        ...

    async def missing(self) -> list[str]:
        """What still has to be set up, each as a sentence a person can act on; asks the network.
        Empty: nothing. Never carries a secret."""
        ...
