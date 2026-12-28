"""Voice messages (meydan.speech): written down as they arrive, so what reads text reads them; a
model that hears is given the recording too, in a format it reads; the team can play it."""

import asyncio
import io
import math
import struct
import uuid
import wave
from dataclasses import replace

import av
import httpx
import pytest
from conftest import T0, FakeChannel, receive, runtime
from pydantic_ai import Agent
from pydantic_ai.messages import BinaryContent, ModelResponse, ToolCallPart
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from sqlalchemy import func, select, text, update

from meydan import speech
from meydan.agent import handler
from meydan.bus import PermanentError
from meydan.channels.base import Address, Inbound
from meydan.channels.telegram import Telegram, parse_messages
from meydan.llm import LLM, LLMSettings
from meydan.observe.web import _file
from meydan.reply import Reply
from meydan.runtime import Runtime, RuntimeConfig, ingest


def wav(seconds: float = 0.5, rate: int = 16000) -> bytes:
    """A tone: a recording as far as its format goes."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        for n in range(int(seconds * rate)):
            w.writeframes(struct.pack("<h", int(9000 * math.sin(n / 8))))
    return out.getvalue()


def ogg() -> bytes:
    """The same as a voice note: Opus in Ogg, 48 kHz."""
    out = io.BytesIO()
    with av.open(io.BytesIO(wav())) as source, av.open(out, "w", format="ogg") as target:
        stream = target.add_stream("libopus", rate=48000, layout="mono")
        change = av.AudioResampler(format="s16", layout="mono", rate=48000)
        for frame in (*source.decode(audio=0), None):
            for part in change.resample(frame):
                target.mux(stream.encode(part))
        target.mux(stream.encode(None))
    return out.getvalue()


def voice_message(mid: str) -> Inbound:
    payload = {"id": mid, "type": "audio", "audio": {"id": f"media-{mid}", "voice": True}}
    sender, to = Address("tel", "+905550000001"), Address("wa-pnid", "222")
    return Inbound("whatsapp", mid, to, sender, T0, "audio", "", payload)


class VoiceChannel(FakeChannel):
    def __init__(self):
        super().__init__()
        self.data, self.asked = ogg(), []

    async def download_media(self, message):
        self.asked.append(message.message_id)
        return self.data, "audio/ogg"


def hearing(db, transcribe, reply=None, **cfg):
    """A runtime that writes voice messages down with `transcribe`, and the turns it ran."""
    turns = []

    async def keep(turn):
        turns.append(turn)
        return await reply(turn) if reply else []

    rt = runtime(db, keep, channel=VoiceChannel(), **cfg)
    rt = Runtime(rt.engine, rt.t, rt.channel, keep, rt.cfg, transcribe=transcribe)
    return rt, turns


def due_now(rt):
    with rt.engine.begin() as c:
        c.execute(update(rt.t.event_deliveries).values(next_at=text("now() - interval '1 s'")))


async def said(recording):
    return "Yarın açık mısınız?"


# --- formats ------------------------------------------------------------------------------------


def test_a_recording_becomes_mp3_of_the_same_length():
    with av.open(io.BytesIO(speech.to_mp3(ogg()))) as made:
        stream = made.streams.audio[0]
        assert (stream.codec_context.name, stream.rate, stream.channels) == ("mp3float", 16000, 1)
        seconds = sum(f.samples for f in made.decode(audio=0)) / 16000
    assert 0.45 < seconds < 0.7


def test_a_file_that_is_not_audio_is_not_tried_again():
    with pytest.raises(PermanentError, match="can't be read"):
        speech.to_mp3(b"not a recording")


def models() -> LLM:
    return LLM(LLMSettings(model="x:y", openrouter_api_key="k", gcp_project="p", _env_file=None))


def test_each_model_is_given_what_it_reads(monkeypatch):
    llm = models()
    gemini = llm.model("openrouter:google/gemini-3.5-flash")
    deaf = llm.model("openrouter:deepseek/deepseek-v4.1-flash")
    # as `vertex-openai:` makes it, without Google's credentials
    also_deaf = OpenAIChatModel(
        "deepseek-ai/deepseek-v4.1-flash-1017-maas", provider=OpenAIProvider(api_key="k")
    )
    assert speech.takes(gemini) == {"audio/mpeg", "audio/wav"}
    assert not speech.takes(deaf) and not speech.takes(also_deaf)
    assert not speech.takes(FallbackModel(gemini, deaf))  # the deaf one may be the one to answer
    note = ogg()
    assert speech.ready(note, "audio/ogg", gemini)[1] == "audio/mpeg"
    monkeypatch.setattr(speech, "ALL_TAKE", speech.GEMINI_TAKES)
    assert speech.ready(note, "audio/ogg", gemini) == (note, "audio/ogg")  # as it came


def test_a_model_that_does_not_hear_is_refused_at_startup():
    deaf = models().model("openrouter:deepseek/deepseek-v4.1-flash")
    with pytest.raises(ValueError, match="not known to hear"):
        speech.transcriber(deaf)
    with pytest.raises(ValueError, match="not known to hear"):
        handler(Agent(deaf, output_type=Reply), audio=True)
    handler(Agent(deaf, output_type=Reply))  # without it, any model


async def test_the_transcriber_gives_the_recording_and_returns_the_words():
    given = []

    def model(messages, info):
        given.extend(messages[-1].parts[0].content)
        [output] = info.output_tools
        return ModelResponse(parts=[ToolCallPart(output.name, {"words": " Merhaba. "})])

    write = speech.transcriber(FunctionModel(model))
    assert await write(speech.Recording(ogg(), "audio/ogg", voice_message("w1"))) == "Merhaba."
    assert [type(x) for x in given] == [BinaryContent] and given[0].media_type == "audio/mpeg"


# --- channels -----------------------------------------------------------------------------------


async def test_telegram_names_and_downloads_a_voice_note_and_an_audio_file():
    def handle(request):
        if request.url.path.endswith("/getFile"):
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "v/1.oga"}})
        return httpx.Response(200, content=b"sound")

    person = {"id": 9, "first_name": "A"}
    head = {"from": person, "chat": {"id": 9, "type": "private"}, "date": 1}
    notes = [
        {"message": {**head, "message_id": 1, "voice": {"file_id": "v", "mime_type": "audio/ogg"}}},
        {"message": {**head, "message_id": 2, "audio": {"file_id": "a", "mime_type": "audio/mp4"}}},
    ]
    voice, audio = parse_messages("111", notes)
    assert (voice.kind, audio.kind) == ("voice", "audio")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    bot = Telegram(["111:secret"], client=client)
    assert await bot.download_media(voice) == (b"sound", "audio/ogg")
    assert await bot.download_media(audio) == (b"sound", "audio/mp4")


# --- the runtime --------------------------------------------------------------------------------


async def test_a_voice_message_is_its_words_before_the_turn(db):
    heard = []

    async def write(recording):
        heard.append((recording.mime, recording.message.message_id))
        return await said(recording)

    rt, turns = hearing(db, write)
    receive(rt, [voice_message("w1")])
    assert await rt.work_once() == 0  # not before it is written down
    await rt.bus_once()
    await rt.work_once()
    [message] = turns[0].messages
    assert (message.kind, message.text) == ("audio", "Yarın açık mısınız?")
    assert message.media and heard == [("audio/ogg", "w1")]
    with rt.engine.connect() as c:
        [line] = rt.transcript(c, turns[0].conversation_id)
        version = c.scalar(select(rt.t.conversations.c.version))
    assert line.text == "[audio] Yarın açık mısınız?"
    assert version >= 2  # it arrived, then a screen that shows it reads it again


async def test_silence_and_a_recording_that_never_works_leave_it_without_words(db):
    async def write(recording):
        if recording.message.message_id == "w2":
            raise PermanentError("not audio")
        return ""

    rt, turns = hearing(db, write)
    receive(rt, [voice_message("w1"), voice_message("w2")])
    await rt.bus_once()
    await rt.work_once()
    assert [m.text for m in turns[0].messages] == ["", ""]
    with rt.engine.connect() as c:
        lines = rt.transcript(c, turns[0].conversation_id)
        waiting = select(func.count()).select_from(rt.t.event_deliveries)
        d = rt.t.event_deliveries
        mine = waiting.where(d.c.subscriber.startswith("meydan.ingest"), d.c.status != "done")
        assert c.scalar(mine) == 0
    assert [x.text for x in lines] == ["[audio]", "[audio]"]


async def test_a_failure_is_tried_again_without_downloading_again(db):
    tries = []

    async def write(recording):
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("busy")
        return await said(recording)

    rt, turns = hearing(db, write)
    receive(rt, [voice_message("w1")])
    await rt.bus_once()
    assert await rt.work_once() == 0
    due_now(rt)
    await rt.bus_once()
    await rt.work_once()
    assert turns[0].messages[0].text and len(tries) == 2 and rt.channel.asked == ["w1"]


async def test_a_long_recording_does_not_hold_up_the_others(db, monkeypatch):
    monkeypatch.setattr(ingest, "LISTEN_S", 0.05)
    ready, started = asyncio.Event(), []

    async def write(recording):
        started.append(recording.message.message_id)
        if recording.message.message_id == "w1":
            await ready.wait()
        return recording.message.message_id

    rt, turns = hearing(db, write)
    receive(rt, [voice_message("w1"), voice_message("w2")])
    await asyncio.wait_for(rt.bus_once(), timeout=5)

    def texts():
        with rt.engine.connect() as c:
            i = rt.t.inbox
            rows = c.execute(select(i.c.text).order_by(i.c.message_id))
            return [r.text for r in rows]

    assert texts() == ["", "w2"]
    ready.set()
    due_now(rt)
    await rt.bus_once()
    assert texts() == ["w1", "w2"] and started == ["w1", "w2"]  # it went on, not over again


async def test_a_turn_does_not_wait_for_ever(db):
    async def write(recording):
        raise RuntimeError("busy")

    rt, turns = hearing(db, write, ingest_wait_s=0)
    receive(rt, [voice_message("w1")])
    await rt.bus_once()
    await rt.work_once()
    assert [m.text for m in turns[0].messages] == [""]


async def test_without_a_transcriber_nothing_is_downloaded(db):
    rt, turns = hearing(db, None)
    receive(rt, [voice_message("w1")])
    await rt.bus_once()
    await rt.work_once()
    assert rt.channel.asked == [] and turns[0].messages[0].media is None
    assert RuntimeConfig().fetch_media == {"image"}


# --- the agent ----------------------------------------------------------------------------------


def agent_that_keeps(given: list) -> Agent:
    def model(messages, info):
        given.append(messages[-1].parts[0].content)
        [output] = info.output_tools
        return ModelResponse(parts=[ToolCallPart(output.name, {"bubbles": ["Tabii."]})])

    return Agent(FunctionModel(model), output_type=Reply)


@pytest.mark.parametrize(("options", "hears"), [({"audio": True}, True), ({"images": True}, False)])
async def test_only_an_agent_that_hears_is_given_the_recording(db, options, hears):
    engine, t = db
    given: list = []
    reply = handler(agent_that_keeps(given), engine=engine, tables=t, **options)
    rt, _ = hearing(db, said, reply)
    receive(rt, [voice_message("w1")])
    await rt.bus_once()
    await rt.work_once()
    words = "[audio] Yarın açık mısınız?"
    if hears:
        [recording, read] = given[0]
        assert recording.media_type == "audio/mpeg" and read == words  # and its words beside it
    else:
        assert given == [words]


async def test_a_recording_that_cannot_be_converted_leaves_its_words(db):
    engine, t = db
    given: list = []
    rt, _ = hearing(db, said, handler(agent_that_keeps(given), engine=engine, tables=t, audio=True))
    rt.channel.data = b"broken"
    receive(rt, [voice_message("w1")])
    await rt.bus_once()
    await rt.work_once()
    assert given == ["[audio] Yarın açık mısınız?"]


# --- the team's screen --------------------------------------------------------------------------


def lines_of(rt):
    from meydan.auth import Principal
    from meydan.observe import query
    from meydan.visibility import Visibility

    with rt.engine.begin() as c:
        actor = c.scalar(rt.t.actors.insert().values(kind="person").returning(rt.t.actors.c.id))
        reader = Principal(actor, uuid.uuid4(), "ops", frozenset({"ops"}))
        [which] = c.scalars(select(rt.t.conversations.c.id))
        return query.conversation(
            c, rt.t, reader, which, visibility=Visibility.trusted("ops")
        ).lines


async def test_a_screen_is_told_where_the_words_come_from(db):
    async def write(recording):
        return "" if recording.message.message_id == "w2" else await said(recording)

    rt, _ = hearing(db, write)
    receive(rt, [voice_message("w1"), voice_message("w2")])
    assert [(x.audio.transcription, x.audio.media) for x in lines_of(rt)] == [("writing", None)] * 2
    await rt.bus_once()
    # they arrived in one moment, so in no order
    first, second = sorted(lines_of(rt), key=lambda x: x.audio.transcription, reverse=True)
    assert (first.text, first.audio.transcription, first.audio.recorded) == (
        "Yarın açık mısınız?",
        "written",
        True,
    )
    assert (second.text, second.audio.transcription) == ("", "none") and second.audio.media


async def test_an_audio_file_is_not_a_voice_note_and_its_caption_is_not_its_words(db):
    rt, _ = hearing(db, None)
    shared = voice_message("w1")
    shared.payload["audio"]["voice"] = False
    shared.payload["caption"] = "our song"
    receive(rt, [replace(shared, text="our song")])
    [line] = lines_of(rt)
    assert (line.text, line.audio.recorded, line.audio.transcription) == ("our song", False, "none")


async def test_words_that_never_came_are_not_waited_for(db):
    rt, _ = hearing(db, said)
    receive(rt, [voice_message("w1")])
    with rt.engine.begin() as c:
        c.execute(update(rt.t.inbox).values(received_at=text("now() - interval '11 minutes'")))
    assert lines_of(rt)[0].audio.transcription == "none"


def test_a_player_gets_the_parts_it_asks_for():
    def get(wanted):
        r = _file(b"0123456789", "audio/ogg", wanted)
        return r.status_code, r.body, r.headers.get("content-range")

    assert get(None) == (200, b"0123456789", None)
    assert get("bytes=0-1") == (206, b"01", "bytes 0-1/10")  # what Safari asks first
    assert get("bytes=4-") == (206, b"456789", "bytes 4-9/10")
    assert get("bytes=-3") == (206, b"789", "bytes 7-9/10")
    assert get("bytes=8-99") == (206, b"89", "bytes 8-9/10")
    assert get("bytes=10-") == (416, b"", "bytes */10")
    for other in ("bytes=5-2", "bytes=-", "bytes=0-1,4-5", "lines=1-2"):
        assert get(other)[0] == 200


async def test_the_recording_is_served_as_the_message_is(db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from meydan.auth import Principal
    from meydan.observe.web import routes
    from meydan.visibility import Visibility

    rt, _ = hearing(db, said)
    receive(rt, [voice_message("w1")])
    await rt.bus_once()
    key = lines_of(rt)[0].audio.media
    with rt.engine.begin() as c:
        actor = c.scalar(rt.t.actors.insert().values(kind="person").returning(rt.t.actors.c.id))

    class SignedIn:
        engine, t = rt.engine, rt.t
        scopes = frozenset({"ops"})

        def signed_in(self):
            return Principal(actor, uuid.uuid4(), "ops", self.scopes)

    def client(visibility):
        app = FastAPI()
        app.include_router(routes(SignedIn(), visibility), prefix="/observe")
        return TestClient(app)

    team = client(Visibility.trusted("ops"))
    whole = team.get(f"/observe/media/{key}")
    assert (whole.content, whole.headers["content-type"]) == (rt.channel.data, "audio/ogg")
    part = team.get(f"/observe/media/{key}", headers={"Range": "bytes=0-1"})
    assert (part.status_code, part.content) == (206, rt.channel.data[:2])
    mp3 = team.get(f"/observe/media/{key}?as=mp3")
    assert mp3.headers["content-type"] == "audio/mpeg" and mp3.content != whole.content
    assert client(Visibility.need_to_know()).get(f"/observe/media/{key}").status_code == 404
