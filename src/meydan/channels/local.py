"""A channel that sends nothing: for local development (docs/getting-started.md, step 2).

The runtime, the outbox and every flow that queues a message work as in production, but nothing
leaves the machine: `send` writes the message to the terminal (sign-in codes included) and returns
an id of its own, so the outbox row reads `sent`.

    channel = LocalChannel() if settings.local_channel else WhatsAppCloud(token, version)

It prints message text and one-time codes, so an app must never use it where real people write.
`refuse_in_production` is the check an app runs at startup: a local channel next to a real
channel credential (a production `.env`) is a mistake, and the app does not start.
"""

import sys
import uuid
from datetime import UTC, datetime
from typing import TextIO

from meydan.channels.base import Inbound, Outbound

PREFIX = "local."  # ids this channel gives; never a real channel's


class LocalChannelError(RuntimeError):
    pass


def refuse_in_production(*, credential: str | None) -> None:
    """Raise when a local channel is asked for while a real channel credential is configured."""
    if credential:
        raise LocalChannelError(
            "a local channel prints messages and codes; it is refused while a channel "
            "credential is set (this looks like production)"
        )


def render(message: Outbound) -> str:
    """What the person would see, in one line."""
    if message.kind == "template":
        if message.otp:
            return f"[template {message.template}] code {message.otp}"
        params = ", ".join(f"{k}={v}" for k, v in message.params.items())
        return f"[template {message.template}] {params}".rstrip()
    if message.kind == "choices":
        options = " | ".join(c.title for c in message.choices)
        return f"{message.body or message.text} [{options}]"
    if message.kind == "link":
        return f"{message.text} [{message.url_label or 'link'}: {message.url}]"
    if message.kind == "location":
        return f"[location {message.place or ''} {message.lat},{message.lng}]"
    if message.kind == "contact":
        return f"[contact {message.contact_name} {message.contact_phone}]"
    if message.kind in ("image", "video"):
        return f"[{message.kind} {message.media}] {message.caption or ''}".rstrip()
    return message.text


class LocalChannel:
    """Sends nothing; prints what would have gone out. `name` is the channel it stands in for."""

    def __init__(self, name: str = "whatsapp", out: TextIO | None = None):
        self.name = name
        self._out = out
        # When "typing…" was last shown, by the message it was shown on: what the person would
        # see now (meydan.dev reads it; a channel drops the indicator after a while or a reply).
        self.typing_shown: dict[str, datetime] = {}

    def _print(self, line: str) -> None:
        print(line, file=self._out or sys.stdout, flush=True)

    async def send(self, from_number: str, to: str, message: Outbound) -> str:
        self._print(f"[local {self.name}] {from_number} -> {to}: {render(message)}")
        return f"{PREFIX}{uuid.uuid4().hex}"

    async def typing(self, from_number: str, message_id: str) -> None:
        self.typing_shown[message_id] = datetime.now(UTC)

    async def mark_read(self, from_number: str, message_id: str) -> None:
        pass

    async def upload(self, from_number: str, data: bytes, mime: str) -> str:
        return f"{PREFIX}media.{uuid.uuid4().hex}"

    async def download_media(self, message: Inbound) -> tuple[bytes, str] | None:
        return None
