"""Telegram Bot API adapter: bots are our endpoints, private chats are conversations.

    channel = Telegram([token, another_token], render=how_a_template_reads)
    runtime = Runtime(engine, tables, channel, reply)
    asyncio.create_task(poll(channel, bot, receive, stop))      # one per bot

No webhook and no public address: each bot is read by long polling (`getUpdates`, which does
not work while a webhook is set on the bot). A bot needs no review; it is made in a chat with
@BotFather. API reference: https://core.telegram.org/bots/api

How meydan's terms land here:
- our endpoint: `tg-bot:<bot id>` (the digits before ":" in the bot's token);
- a person: `tg:<user id>`; in a private chat the chat id is the user id, so that is `to`;
- a message id: `<bot>:<chat>:<message>`, unique across bots and chats; `send` returns the same
  shape, so a button press links to the message that carried it (`reply_to`);
- a button: Telegram has no templates. A template message is rendered by `render` into a text
  and one label per button; each button carries its payload as `callback_data` (64 bytes at
  most, enough for an `expect` token). A press arrives as kind "button", the way WhatsApp's
  quick replies do, so `Expectations` needs no change.

- text written in WhatsApp's marks (`*bold*`, `_italic_`, `~strike~`, `` `code` ``, code
  blocks) shows those marks as typed on Telegram, which formats only when told how. With
  `markup="whatsapp"` the channel turns the marks into Telegram's HTML, so one text reads the
  same on both channels. Left out, text goes as it is (plain).

Details: docs/telegram.md.
"""

import asyncio
import contextlib
import html
import json
import logging
import re
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from meydan.channels.base import RECEIVED_MAX_BYTES, Address, Inbound, Outbound, SendError
from meydan.rules import TELEGRAM

log = logging.getLogger(__name__)

CHANNEL = "telegram"
ENDPOINT = "tg-bot"  # our side: a bot, by its id
USER = "tg"  # a person, by their Telegram user id
API = "https://api.telegram.org"
POLL_S = 25  # how long Telegram holds a getUpdates call open
# Long enough for a connection that needs a few retransmits: on a lossy path a shorter limit
# gives up on attempts that would have got through.
CONNECT_S = 20
# Telegram answers 409 to getUpdates while another getUpdates is open for the same bot. After a
# restart the old one stays open for up to POLL_S; longer than this, a second process reads it.
CONFLICT = 409
CONFLICT_GRACE_S = POLL_S * 2 + 10
# Bytes a button carries back (Telegram's `callback_data` limit), from meydan's channel rules.
CALLBACK_DATA_MAX: int = TELEGRAM.button_payload_max or 64

Render = Callable[[Outbound], tuple[str, Sequence[str]]]  # template -> text, button labels


def bot_id(token: str) -> str:
    head, sep, _ = token.partition(":")
    if not (sep and head.isdigit()):
        raise ValueError("not a bot token (expected '<digits>:<secret>')")
    return head


# WhatsApp's marks, by its rules: a mark hugs its text (no space just inside it) and stands
# apart from a word (no letter or digit just outside it), so "2*3*4" and "snake_case" stay text.
# Its text holds no "<" or ">": after escaping, those are only our own tags, so a mark never cuts
# across another one (Telegram refuses entities that overlap without nesting).
_MARKS = [
    (
        re.compile(
            rf"(?<![\w{m}]){re.escape(m)}(?!\s)([^{m}\n<>]+?)(?<!\s){re.escape(m)}(?![\w{m}])"
        ),
        tag,
    )
    for m, tag in (("*", "b"), ("_", "i"), ("~", "s"))
]
_CODE = re.compile(r"```(.+?)```|`([^`\n]+)`", re.DOTALL)


def whatsapp_to_html(text: str) -> str:
    """Text in WhatsApp's marks as Telegram HTML (`parse_mode="HTML"`). Everything else is
    escaped, so a "<" in a message is never read as a tag; code is left unformatted inside."""
    out, last = [], 0
    for m in _CODE.finditer(text):
        out.append(_marks(text[last : m.start()]))
        block, inline = m.group(1), m.group(2)
        out.append(f"<pre>{html.escape(block)}</pre>" if block is not None else
                   f"<code>{html.escape(inline)}</code>")  # fmt: skip
        last = m.end()
    out.append(_marks(text[last:]))
    return "".join(out)


def _marks(text: str) -> str:
    text = html.escape(text, quote=False)
    for pattern, tag in _MARKS:
        text = pattern.sub(rf"<{tag}>\1</{tag}>", text)
    return text


def _plain(message: Outbound) -> tuple[str, Sequence[str]]:
    """A template nobody taught us to render: its name and parameters, buttons as options."""
    params = ", ".join(f"{k}: {v}" for k, v in message.params.items())
    return f"{message.template} ({params})", [b.rsplit(":", 1)[-1] for b in message.buttons]


class Telegram:
    name = CHANNEL

    def __init__(
        self,
        tokens: Iterable[str],
        render: Render | None = None,
        client: httpx.AsyncClient | None = None,
        markup: Literal["plain", "whatsapp"] = "plain",
    ):
        self._tokens = {bot_id(t): t for t in tokens}
        self._render = render or _plain
        self._markup = markup
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(POLL_S + 15, connect=CONNECT_S)
        )

    @property
    def bots(self) -> list[str]:
        return list(self._tokens)

    async def call(self, bot: str, method: str, **params: Any) -> Any:
        """One Bot API method. Raises SendError: retryable for rate limits and server errors."""
        token = self._tokens.get(bot)
        if token is None:
            raise SendError(f"no token for bot {bot}", retryable=False)
        try:
            r = await self._client.post(f"{API}/bot{token}/{method}", json=params)
        except httpx.HTTPError as e:
            # The token is in the URL: say what failed, never the request.
            raise SendError(f"{method}: {type(e).__name__}", retryable=True) from None
        data = r.json() if r.content else {}
        if r.status_code == 200 and data.get("ok"):
            return data["result"]
        wait = float((data.get("parameters") or {}).get("retry_after") or 0)
        raise SendError(
            f"{method}: {data.get('description') or r.status_code}",
            retryable=r.status_code == 429 or r.status_code >= 500,
            code=r.status_code,
            min_wait_s=wait,
        )

    async def download_media(self, message: Inbound) -> tuple[bytes, str] | None:
        """The file someone sent in `message`: a photo's largest size, or a document (a photo
        sent uncompressed, among others) or a recording, via `getFile` and the file URL (valid at
        least an hour). None when it carries none."""
        payload = message.payload or {}
        sizes = payload.get("photo") or []
        doc = payload.get("document") or {}
        sound = payload.get("voice") or payload.get("audio") or {}
        if sizes:
            file_id, mime = sizes[-1]["file_id"], "image/jpeg"  # Telegram re-encodes photos
        elif doc.get("file_id"):
            file_id, mime = doc["file_id"], doc.get("mime_type") or "application/octet-stream"
        elif sound.get("file_id"):
            file_id, mime = sound["file_id"], sound.get("mime_type") or "audio/ogg"
        else:
            return None
        bot = message.to.value
        token = self._tokens.get(bot)
        if token is None:
            raise SendError(f"no token for bot {bot}", retryable=False)
        found = await self.call(bot, "getFile", file_id=file_id)
        if int(found.get("file_size") or 0) > RECEIVED_MAX_BYTES:
            raise SendError("getFile: too large", retryable=False)
        try:
            got = await self._client.get(f"{API}/file/bot{token}/{found['file_path']}")
        except httpx.HTTPError as e:
            raise SendError(f"file: {type(e).__name__}", retryable=True) from None  # token in URL
        if got.status_code != 200 or len(got.content) > RECEIVED_MAX_BYTES:
            raise SendError(f"file: {got.status_code}", retryable=got.status_code >= 500)
        return got.content, mime

    async def send(self, from_number: str, to: str, message: Outbound) -> str:
        chat = int(to)
        if message.kind == "location":
            sent = await self.call(
                from_number, "sendLocation", chat_id=chat, latitude=message.lat,
                longitude=message.lng,
            )  # fmt: skip
        elif message.kind == "image":
            if message.media_bytes is None:  # the sender attaches the file (meydan.media)
                raise SendError("image: no file attached", retryable=False)
            sent = await self.call_with_file(
                from_number, "sendPhoto", "photo", message.media_bytes,
                message.media_mime or "image/jpeg", chat_id=chat,
                **({"caption": message.caption} if message.caption else {}),
            )  # fmt: skip
        elif message.kind == "video":
            if message.media_bytes is None:  # the sender attaches the file (meydan.media)
                raise SendError("video: no file attached", retryable=False)
            sent = await self.call_with_file(
                from_number, "sendVideo", "video", message.media_bytes,
                message.media_mime or "video/mp4", chat_id=chat,
                **({"caption": message.caption} if message.caption else {}),
            )  # fmt: skip
        elif message.kind == "contact":
            first, _, last = (message.contact_name or "").partition(" ")
            sent = await self.call(
                from_number, "sendContact", chat_id=chat, phone_number=message.contact_phone,
                first_name=first, **({"last_name": last} if last else {}),
            )  # fmt: skip
        elif message.kind == "choices":
            long = [c for c in message.choices if len(c.id.encode()) > CALLBACK_DATA_MAX]
            if long:
                raise SendError(
                    f"choices: an option id is over {CALLBACK_DATA_MAX} bytes", retryable=False
                )
            # One option per row (titles can be long); the press carries the option's id.
            rows = [[{"text": c.title, "callback_data": c.id}] for c in message.choices]
            sent = await self.call(
                from_number, "sendMessage", chat_id=chat, **self._text(message.body or ""),
                reply_markup={"inline_keyboard": rows},
            )  # fmt: skip
        elif message.kind == "link":
            # An inline button that opens the page (Bot API InlineKeyboardButton `url`).
            sent = await self.call(
                from_number, "sendMessage", chat_id=chat, **self._text(message.body or ""),
                reply_markup={"inline_keyboard": [[{"text": message.url_label,
                                                    "url": message.url}]]},
            )  # fmt: skip
        elif message.kind == "template":
            text, labels = self._render(message)
            if len(labels) != len(message.buttons):
                raise SendError(
                    f"template {message.template}: {len(message.buttons)} buttons, "
                    f"{len(labels)} labels",
                    retryable=False,
                )
            long = [b for b in message.buttons if len(b.encode()) > CALLBACK_DATA_MAX]
            if long:
                raise SendError(
                    f"template {message.template}: a button payload is over "
                    f"{CALLBACK_DATA_MAX} bytes",
                    retryable=False,
                )
            row = [
                {"text": label, "callback_data": payload}
                for label, payload in zip(labels, message.buttons, strict=True)
            ]
            markup = {"reply_markup": {"inline_keyboard": [row]}} if row else {}
            if message.media:  # an image header: the picture, the rendered text as its caption
                if message.media_bytes is None:
                    raise SendError("template header: no file attached", retryable=False)
                if markup:
                    markup = {"reply_markup": json.dumps(markup["reply_markup"])}
                sent = await self.call_with_file(
                    from_number, "sendPhoto", "photo", message.media_bytes,
                    message.media_mime or "image/jpeg", chat_id=chat, caption=text, **markup,
                )  # fmt: skip
            else:
                sent = await self.call(
                    from_number, "sendMessage", chat_id=chat, **self._text(text), **markup
                )
        else:
            sent = await self.call(
                from_number, "sendMessage", chat_id=chat, **self._text(message.text)
            )
        return f"{from_number}:{chat}:{sent['message_id']}"

    async def call_with_file(
        self, bot: str, method: str, field: str, data: bytes, mime: str, **params: Any
    ) -> Any:
        """A Bot API method that takes a file (multipart), e.g. sendPhoto."""
        token = self._tokens.get(bot)
        if token is None:
            raise SendError(f"no token for bot {bot}", retryable=False)
        try:
            r = await self._client.post(
                f"{API}/bot{token}/{method}",
                data={k: str(v) for k, v in params.items()},
                files={field: ("file", data, mime)},
            )
        except httpx.HTTPError as e:
            raise SendError(f"{method}: {type(e).__name__}", retryable=True) from None
        data_ = r.json() if r.content else {}
        if r.status_code == 200 and data_.get("ok"):
            return data_["result"]
        raise SendError(
            f"{method}: {data_.get('description') or r.status_code}",
            retryable=r.status_code == 429 or r.status_code >= 500,
            code=r.status_code,
        )

    def _text(self, text: str) -> dict[str, Any]:
        if self._markup == "whatsapp":
            return {"text": whatsapp_to_html(text), "parse_mode": "HTML"}
        return {"text": text}

    async def typing(self, from_number: str, message_id: str) -> None:
        _, chat, _ = (message_id.split(":") + ["", ""])[:3]
        if chat.lstrip("-").isdigit():  # a button press has no chat in its id
            await self.call(from_number, "sendChatAction", chat_id=int(chat), action="typing")

    async def updates(self, bot: str, offset: int | None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "timeout": POLL_S,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            params["offset"] = offset
        return await self.call(bot, "getUpdates", **params)

    async def acknowledge(self, bot: str, update: dict[str, Any]) -> None:
        """Tell Telegram a button press arrived, so the button stops spinning."""
        press = update.get("callback_query")
        if press:
            await self.call(bot, "answerCallbackQuery", callback_query_id=press["id"])

    async def aclose(self) -> None:
        await self._client.aclose()


def _person(user: dict[str, Any]) -> tuple[Address, str | None, dict[str, Any]]:
    name = " ".join(n for n in (user.get("first_name"), user.get("last_name")) if n) or None
    attrs = {"username": user["username"]} if user.get("username") else {}
    return Address(USER, str(user["id"])), name, attrs


def parse_messages(bot: str, updates: Iterable[dict[str, Any]]) -> list[Inbound]:
    """Messages and button presses from private chats. Anything else is skipped."""
    out, to = [], Address(ENDPOINT, bot)
    for update in updates:
        if press := update.get("callback_query"):
            sender, name, attrs = _person(press["from"])
            asked = press.get("message") or {}
            chat = (asked.get("chat") or {}).get("id")
            mid = f"{bot}:cb:{press['id']}"
            data = press.get("data", "")
            # The pressed button's label, from the message it was on: what the person tapped.
            keys = ((asked.get("reply_markup") or {}).get("inline_keyboard")) or []
            label = next((b.get("text", "") for row in keys for b in row
                          if b.get("callback_data") == data), "")  # fmt: skip
            out.append(
                Inbound(
                    CHANNEL, mid, to, sender, datetime.now(UTC), "button", label,
                    {"id": mid, "button": {"payload": data, "text": label}},
                    sender_name=name, attrs=attrs,
                    reply_to=f"{bot}:{chat}:{asked['message_id']}" if chat is not None else None,
                )
            )  # fmt: skip
        elif (m := update.get("message")) and m.get("chat", {}).get("type") == "private":
            if "from" not in m:
                continue
            sender, name, attrs = _person(m["from"])
            mid = f"{bot}:{m['chat']['id']}:{m['message_id']}"
            kind = (
                "text" if "text" in m else "image" if "photo" in m
                else "document" if "document" in m else "voice" if "voice" in m
                else "audio" if "audio" in m else "unknown"
            )  # fmt: skip
            out.append(
                Inbound(
                    CHANNEL, mid, to, sender, datetime.fromtimestamp(m["date"], UTC), kind,
                    m.get("text") or m.get("caption") or "", {"id": mid, **m},
                    sender_name=name, attrs=attrs,
                )
            )  # fmt: skip
    return out


async def poll(
    channel: Telegram,
    bot: str,
    receive: Callable[[list[Inbound]], None],
    stop: asyncio.Event,
) -> None:
    """Read one bot until `stop`: hand each batch to `receive` (which stores it), and only then
    move past it. A batch that fails to store is asked for again; the inbox drops repeats."""
    offset: int | None = None
    conflict_since: float | None = None  # another process reads this bot (409), since when
    loop = asyncio.get_running_loop()
    while not stop.is_set():
        try:
            batch = await channel.updates(bot, offset)
            if conflict_since is not None:
                log.info("bot %s: the other reader is gone, reading again", bot)
                conflict_since = None
            if not batch:
                continue
            receive(parse_messages(bot, batch))
            offset = batch[-1]["update_id"] + 1
            for update in batch:
                try:
                    await channel.acknowledge(bot, update)
                except SendError:
                    log.warning("could not acknowledge a button press", exc_info=True)
        except asyncio.CancelledError:
            raise
        except SendError as e:
            if e.code != CONFLICT:
                log.exception("reading bot %s failed; trying again", bot)
            elif conflict_since is None:
                # A restart: the old process's long poll is still open, for up to POLL_S.
                conflict_since = loop.time()
                log.info("bot %s: another reader is still open; waiting for it", bot)
            elif loop.time() - conflict_since > CONFLICT_GRACE_S:
                # Not a restart: a second process reads this bot, and each takes updates from
                # the other. Say it plainly, keep trying.
                log.error(
                    "bot %s: another process has been reading this bot for %d s; run one "
                    "reader per bot", bot, loop.time() - conflict_since,
                )  # fmt: skip
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 3)
        except Exception:
            log.exception("reading bot %s failed; trying again", bot)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 3)
