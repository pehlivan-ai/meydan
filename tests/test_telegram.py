"""Telegram adapter: request shapes against a fake Bot API (httpx.MockTransport), and updates
parsed into Inbound. Tokens and ids are invented."""

import asyncio
import json

import httpx
import pytest

from meydan.channels.base import Address, Outbound, SendError
from meydan.channels.telegram import Telegram, bot_id, parse_messages, poll, whatsapp_to_html
from meydan.channels.whatsapp import reply_payload

TOKEN = "111:secret-a"


def api(answers: dict[str, object] | None = None, status: int = 200):
    """A fake Bot API: records (path, body) and answers `ok` with a canned result per method."""
    calls: list[tuple[str, dict]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        calls.append((request.url.path, json.loads(request.content)))
        if status != 200:
            body = {
                "ok": False,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 7},
            }
            return httpx.Response(status, json=body)
        result = (answers or {}).get(method, {"message_id": 42})
        return httpx.Response(200, json={"ok": True, "result": result})

    return httpx.AsyncClient(transport=httpx.MockTransport(handle)), calls


def render(message: Outbound):
    return f"{message.params['client']} soruyor", ("Evet", "Hayır")


async def test_text_goes_out_from_the_bot_written_to_and_returns_a_linkable_id():
    client, calls = api()
    sent = await Telegram([TOKEN], client=client).send("111", "900", Outbound.text_message("selam"))
    assert calls == [("/bot111:secret-a/sendMessage", {"chat_id": 900, "text": "selam"})]
    assert sent == "111:900:42"


async def test_a_template_becomes_a_text_with_buttons_that_carry_the_payloads():
    client, calls = api()
    ask = Outbound.template_message(
        "booking_confirm", "tr", buttons=("expect:tok:yes", "expect:tok:no"), client="Ada"
    )
    await Telegram([TOKEN], render=render, client=client).send("111", "900", ask)
    [(_, body)] = calls
    assert body["text"] == "Ada soruyor"
    assert body["reply_markup"] == {
        "inline_keyboard": [
            [
                {"text": "Evet", "callback_data": "expect:tok:yes"},
                {"text": "Hayır", "callback_data": "expect:tok:no"},
            ]
        ]
    }


async def test_a_rate_limit_is_retryable_with_the_wait_telegram_names():
    client, _ = api(status=429)
    with pytest.raises(SendError) as failed:
        await Telegram([TOKEN], client=client).send("111", "900", Outbound.text_message("x"))
    assert failed.value.retryable and failed.value.min_wait_s == 7
    assert "secret" not in str(failed.value)


async def test_an_unknown_bot_or_a_bad_token_fails_loudly():
    client, _ = api()
    with pytest.raises(SendError, match="no token for bot 222"):
        await Telegram([TOKEN], client=client).send("222", "900", Outbound.text_message("x"))
    with pytest.raises(ValueError, match="not a bot token"):
        bot_id("no-colon")


MESSAGE = {
    "update_id": 5,
    "message": {
        "message_id": 7, "date": 1793000000, "text": "merhaba",
        "from": {"id": 900, "first_name": "Ada", "last_name": "Kaya", "username": "ada"},
        "chat": {"id": 900, "type": "private"},
    },
}  # fmt: skip
PRESS = {
    "update_id": 6,
    "callback_query": {
        "id": "cb1", "data": "expect:tok:yes", "from": {"id": 900, "first_name": "Ada"},
        "message": {"message_id": 42, "chat": {"id": 900, "type": "private"}},
    },
}  # fmt: skip
GROUP = {
    "update_id": 7,
    "message": {
        "message_id": 8, "date": 1793000001, "text": "hi", "from": {"id": 901},
        "chat": {"id": -500, "type": "group"},
    },
}  # fmt: skip


async def test_updates_become_inbound_messages_and_presses_link_to_what_asked():
    said, pressed = parse_messages("111", [MESSAGE, PRESS, GROUP])  # the group message is skipped
    assert (said.channel, said.to, said.sender) == (
        "telegram", Address("tg-bot", "111"), Address("tg", "900"),
    )  # fmt: skip
    assert (said.message_id, said.text, said.sender_name) == ("111:900:7", "merhaba", "Ada Kaya")
    assert said.attrs == {"username": "ada"} and said.sent_at.tzinfo is not None
    assert pressed.kind == "button" and reply_payload(pressed) == "expect:tok:yes"
    assert pressed.reply_to == "111:900:42"  # the id `send` returned for the question


async def test_polling_stores_before_it_moves_on_and_acknowledges_presses():
    stop = asyncio.Event()
    client, calls = api({"getUpdates": [MESSAGE, PRESS], "answerCallbackQuery": True})
    channel = Telegram([TOKEN], client=client)
    stored: list[str] = []

    def receive(messages):
        stored.extend(m.message_id for m in messages)
        if len(stored) >= 4:  # two batches seen: enough
            stop.set()

    await asyncio.wait_for(poll(channel, "111", receive, stop), 5)
    polls = [body for path, body in calls if path.endswith("/getUpdates")]
    assert "offset" not in polls[0] and polls[1]["offset"] == 7  # past the last update stored
    assert stored[:2] == ["111:900:7", "111:cb:cb1"]
    acks = [body for path, body in calls if path.endswith("/answerCallbackQuery")]
    assert acks[0] == {"callback_query_id": "cb1"}


async def test_a_button_payload_over_telegrams_limit_is_refused_before_sending():
    client, calls = api()
    ask = Outbound.template_message("x", "tr", buttons=("p" * 65,), client="Ada")
    with pytest.raises(SendError, match="over 64 bytes"):
        await Telegram([TOKEN], render=lambda m: ("?", ("Evet",)), client=client).send(
            "111", "900", ask
        )
    assert calls == []


@pytest.mark.parametrize(
    ("written", "sent"),
    [
        ("*16 Kasım Pazartesi*", "<b>16 Kasım Pazartesi</b>"),
        ("_saat 14:35 itibarıyla_", "<i>saat 14:35 itibarıyla</i>"),
        ("~eski~ yeni", "<s>eski</s> yeni"),
        ("kod: `a_b*c`", "kod: <code>a_b*c</code>"),
        ("```\n*x* < y\n```", "<pre>\n*x* &lt; y\n</pre>"),
        # What WhatsApp would not format stays text, and a "<" is never a tag.
        ("2*3*4 = 24, snake_case_name", "2*3*4 = 24, snake_case_name"),
        ("* not bold *", "* not bold *"),
        ("a < b & c > d", "a &lt; b &amp; c &gt; d"),
        ("*<b>x</b>*", "<b>&lt;b&gt;x&lt;/b&gt;</b>"),
        # Marks that cross would make tags that overlap, which Telegram refuses: one is left.
        ("*a _b* c_", "<b>a _b</b> c_"),
    ],
)
def test_whatsapps_marks_become_telegram_html(written, sent):
    assert whatsapp_to_html(written) == sent


async def test_with_whatsapp_markup_text_goes_as_html():
    client, calls = api()
    channel = Telegram(["111:secret-a"], client=client, markup="whatsapp")
    await channel.send("111", "900", Outbound.text_message("*Salı*\n- 10:00 Bale"))
    assert calls == [
        ("/bot111:secret-a/sendMessage",
         {"chat_id": 900, "text": "<b>Salı</b>\n- 10:00 Bale", "parse_mode": "HTML"})
    ]  # fmt: skip


async def test_a_second_reader_is_waited_out_quietly_then_named_plainly(caplog, monkeypatch):
    """A restart leaves the old long poll open for a while: that is waited out without a stack
    trace. A reader that stays is a second process, and the log says so."""
    import logging

    from meydan.channels import telegram as tg

    monkeypatch.setattr(tg, "CONFLICT_GRACE_S", 0)
    stop = asyncio.Event()
    conflicts = 0

    class Busy(Telegram):
        async def updates(self, bot, offset):
            nonlocal conflicts
            conflicts += 1
            if conflicts >= 2:
                stop.set()
            raise SendError("getUpdates: Conflict", retryable=False, code=409)

    channel = Busy([TOKEN], client=api()[0])
    with caplog.at_level(logging.INFO, logger="meydan.channels.telegram"):
        await asyncio.wait_for(poll(channel, "111", lambda m: None, stop), 10)
    messages = [r.getMessage() for r in caplog.records]
    assert any("another reader is still open" in m for m in messages)
    assert any("run one reader per bot" in m for m in messages)
    assert not any(r.exc_info for r in caplog.records)  # no stack traces for a known case


async def test_choices_become_one_button_per_row_and_a_press_carries_its_label():
    from meydan.channels.base import Choice

    client, calls = api()
    ask = Outbound.choices_message("Seviyen?", [Choice("l1", "Başlangıç"), Choice("l2", "Orta")])
    await Telegram([TOKEN], client=client).send("111", "900", ask)
    [(_, body)] = calls
    assert body["text"] == "Seviyen?"
    assert body["reply_markup"] == {
        "inline_keyboard": [
            [{"text": "Başlangıç", "callback_data": "l1"}],
            [{"text": "Orta", "callback_data": "l2"}],
        ]
    }
    press = {
        "update_id": 9,
        "callback_query": {
            "id": "cb2", "data": "l2", "from": {"id": 900, "first_name": "Ada"},
            "message": {"message_id": 43, "chat": {"id": 900, "type": "private"},
                        "reply_markup": body["reply_markup"]},
        },
    }  # fmt: skip
    [pressed] = parse_messages("111", [press])
    assert reply_payload(pressed) == "l2" and pressed.text == "Orta"
    with pytest.raises(SendError):
        long = Outbound.choices_message("Q?", [Choice("x" * 65, "A")])
        await Telegram([TOKEN], client=client).send("111", "900", long)


async def test_a_contact_card_goes_as_a_telegram_contact():
    client, calls = api()
    card = Outbound.contact_message("Ada Kaya", "+905550000002")
    await Telegram([TOKEN], client=client).send("111", "900", card)
    [(path, body)] = calls
    assert path.endswith("/sendContact") and body["phone_number"] == "+905550000002"
    assert (body["first_name"], body["last_name"]) == ("Ada", "Kaya")


async def test_a_link_goes_as_a_text_with_a_url_button():
    client, calls = api()
    link = Outbound.link_message("Spring Cup", "Pay", "https://pay.example/o/tok")
    await Telegram([TOKEN], client=client).send("111", "900", link)
    [(path, body)] = calls
    assert path.endswith("/sendMessage") and body["text"] == "Spring Cup"
    assert body["reply_markup"] == {
        "inline_keyboard": [[{"text": "Pay", "url": "https://pay.example/o/tok"}]]
    }


async def test_an_image_goes_as_a_photo_with_the_file():
    from dataclasses import replace

    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 43}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    image = replace(Outbound.image_message("k" * 64, caption="Afiş"), media_bytes=b"\xff\xd8j",
                    media_mime="image/jpeg")  # fmt: skip
    await Telegram([TOKEN], client=client).send("111", "900", image)
    [r] = seen
    assert r.url.path.endswith("/sendPhoto")
    assert b'name="photo"' in r.content and b'name="caption"' in r.content


async def test_a_template_with_an_image_header_goes_as_a_photo_with_its_text():
    from dataclasses import replace

    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 44}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    plan = replace(Outbound.template_message("daily_plan", "tr", media="k" * 64, **{"1": "Ada"}),
                   media_bytes=b"\x89PNG", media_mime="image/png")  # fmt: skip
    await Telegram([TOKEN], client=client).send("111", "900", plan)
    [r] = seen
    assert r.url.path.endswith("/sendPhoto")
    assert b'name="photo"' in r.content and b"daily_plan" in r.content  # the caption: its text


async def test_a_video_goes_with_the_file():
    from dataclasses import replace

    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 44}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    video = replace(Outbound.video_message("v" * 64, caption="Köşe"), media_bytes=b"\x00\x00mp4",
                    media_mime="video/mp4")  # fmt: skip
    await Telegram([TOKEN], client=client).send("111", "900", video)
    [r] = seen
    assert r.url.path.endswith("/sendVideo")
    assert b'name="video"' in r.content and b'name="caption"' in r.content
