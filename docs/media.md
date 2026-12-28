# Media: files we send, and files people send us

Send an image the way a person sends a photo:

```python
from meydan import media
from meydan.channels import Outbound

with runtime.engine.begin() as conn:
    key = media.put(conn, tables, jpeg_bytes, "image/jpeg")  # SHA-256 of the bytes, hex

Outbound.image_message(key, caption=None, alt="Spring Cup poster")
```

- **One file, one key.** `media.put` keeps a file once, keyed by its SHA-256: the same bytes twice
  are one file. `<prefix>media` holds what meydan must know (type, size, which store has the
  bytes); the bytes are the store's.
- **Where the bytes live is the app's choice.** `MediaStore` (`name`, `put`, `get`, `delete`,
  each given the caller's connection). The default, `PostgresStore`, keeps them in
  `<prefix>media_blobs` (bytea): nothing else to run, and they are in the database's backups. Right
  for a few files; many or large ones belong in object storage, behind your own `MediaStore`,
  passed to the runtime (`Runtime(..., media_store=)`) and to `media.put`. Each file records its
  store, and is read only from that one.
- **The sender does the channel's part when the message leaves.** WhatsApp: the file is uploaded
  from the sending number (`WhatsAppCloud.upload`, Cloud API "Media"), and its media id is kept in
  `<prefix>media_uploads` and reused for that number until 29 days have passed (Meta keeps uploads
  30 days; an id works only from the number that uploaded it). Telegram: the file goes with the
  message (`sendPhoto`). Neither id nor bytes are ever stored on the outbox row.
- **Transcripts** show `[image: <alt>]` (and the caption), so an agent reading the conversation
  knows what it sent.
- A key with no file is a dead letter (no retry helps).
- WhatsApp takes JPEG, PNG and static WebP images up to 5 MB, 8-bit RGB(A), at most 4096 px on an
  edge: prepare the file before `media.put`.

## A video (since v0.89.0)
`Outbound.video_message(key, caption=None, alt=None)` goes the same way: kept with `media.put`,
uploaded from the sending number (WhatsApp) or sent with the message (Telegram `sendVideo`),
shown in transcripts as `[video: <alt>]` and the caption. meydan does not convert videos: the app
gives the file the channel plays. WhatsApp takes MP4 (or 3GPP) up to 16 MB with H.264 video and
AAC audio (one audio stream or none); Android's WhatsApp does not play H.264 High profile with
B-frames, so encode main profile without them. A phone's own video (an iPhone's is HEVC in a
QuickTime file) needs converting first, e.g. ffmpeg:
`-c:v libx264 -profile:v main -bf 0 -pix_fmt yuv420p -c:a aac -movflags +faststart`, scaled and
with a bitrate that keeps it under the size limit. Large files belong in object storage, behind
your own `MediaStore`.

## A video from a web page: convert it on the phone (a recipe)
A team member picks a video on their phone in the app's web page. Converting it on the server
would cost a small machine a minute of both cores for a short clip, while it also runs the
agent. Do what a messaging app does instead: convert it on the device, before it is uploaded
(**client-side transcoding**). The server only checks the result and keeps it.

Why it is needed: since iOS 13.6.1 Safari gives a page the camera roll's original file, often
HEVC in a QuickTime (`.mov`) file, which WhatsApp does not take. A messaging app compresses on
the device as it sends; an app sending through an API is that sender, so the step is the app's.

The browser has the codecs (WebCodecs: `VideoDecoder`, `VideoEncoder`; iOS Safari since 16.4,
with `AudioEncoder` since 26). What a page needs on top is opening the file (demux) and writing
the MP4 (mux). [Mediabunny](https://mediabunny.dev) does all of it in one call (MPL-2.0: fine
as an unmodified dependency of an Apache-2.0 or closed app). ffmpeg.wasm also works, in software
only (slow on a phone; its H.264 encoder, libx264, is GPL).

```ts
import {
  ALL_FORMATS, BlobSource, BufferTarget, Conversion, Input, Mp4OutputFormat, Output, Quality,
  canEncodeAudio,
} from "mediabunny";
import { registerAacEncoder } from "@mediabunny/aac-encoder";

const MAX_BYTES = 15 * 1024 * 1024; // WhatsApp: 16 MB; keep room for the container
const MAX_SECONDS = 60;

export async function prepareVideo(file: File, onProgress?: (p: number) => void): Promise<Blob> {
  if (!(await canEncodeAudio("aac"))) registerAacEncoder(); // Safari before 26: AAC in WASM
  const input = new Input({ formats: ALL_FORMATS, source: new BlobSource(file) });
  const seconds = await input.computeDuration();
  if (seconds > MAX_SECONDS) throw new Error(`at most ${MAX_SECONDS} seconds`);
  const audio = 128_000;
  const video = Math.min(8_000_000, (MAX_BYTES * 8) / seconds - audio); // bits per second
  const edge = video >= 4_000_000 ? 1920 : 1280; // short clips 1080p, longer ones 720p
  const track = await input.getPrimaryVideoTrack();
  if (!track) throw new Error("no video in this file");
  const wide = (await track.getDisplayWidth()) >= (await track.getDisplayHeight());
  // only the long edge is set: the other follows the video's own aspect ratio (portrait too)
  const size = wide ? { width: edge } : { height: edge };
  const output = new Output({ format: new Mp4OutputFormat({ fastStart: "in-memory" }),
                              target: new BufferTarget() });
  const conversion = await Conversion.init({
    input, output,
    video: { codec: "avc", ...size, quality: new Quality({ bitrate: video }),
             forceTranscode: true },
    audio: { codec: "aac", quality: new Quality({ bitrate: audio }) },
  });
  if (!conversion.isValid) throw new Error("this video can't be converted here");
  conversion.onProgress = (p) => onProgress?.(p);
  await conversion.execute();
  return new Blob([output.target.buffer!], { type: "video/mp4" });
}
```

- **Size from the duration.** The bitrate is the size budget divided by the length: a short clip
  gets 1080p, a longer one 720p, and nothing goes over the limit. Cap the length (60 s here).
- **Show progress and keep the page open**: the work happens on the phone; leaving the page stops
  it.
- **The server still checks** what arrives: an MP4 with H.264 video and AAC audio, under the
  limit. Android's WhatsApp does not play H.264 High profile with B-frames: look at the codec
  string of the output (`avc1.4d…` is Main, `avc1.42…` Baseline) on the phones you support.
- **No fallback to the server.** A browser that can't convert (older iOS) says so; the app does
  not quietly move the work back to its machine.
- **Measure first.** Whether iOS uses its hardware encoder through WebCodecs is not documented:
  time a 20 to 30 second clip on a real phone before relying on it.
- Shot in the page instead of picked (`MediaRecorder` on a camera stream): Safari writes MP4 with
  H.264 and AAC itself; set `videoBitsPerSecond` from the same budget.

## Files people send us

A person sends a photo; the agent should see it, the team should be able to open it, and it should
not be kept forever. meydan does the part every app needs, the same way on every channel:

```python
Runtime(engine, tables, channel, reply, RuntimeConfig(keep_received=timedelta(days=30)))
reply = handler(agent, engine=engine, tables=tables, images=True)  # a model that reads images
```

| Step | Who | What |
|---|---|---|
| Download | the channel (`download_media(message) -> (bytes, type)`) | WhatsApp: GET the media id, then its URL (5 minutes) with the token; ids from webhooks live 7 days. Telegram: `getFile`, the largest size |
| Keep | `Ingest`, a subscriber of `message.received` (meydan.bus) right after arrival; the turn waits for it up to `ingest_wait_s` (`RuntimeConfig.fetch_media`, default `{"image"}`; a photo sent as a file counts, `seen_kind`) | `media.receive`: a photo is made upright, its long edge at most `image_max_edge` (1568 px), JPEG, its metadata (camera, location) dropped (`prepare_image`, extra `media`: Pillow); kept like any file (`MediaStore`); the inbox row points at it (`media`). A file that can't be fetched leaves the message as it was: the turn still runs |
| Read | the agent (`handler(images=True, history_images=N)`) | the turn's photos go to the model with the text, as bytes; `history_images` puts the last N back into the history; the rest are `[image] caption` lines (`describe`) |
| Show | `meydan.observe` | `Line.image.media` for a received photo; `media()` serves it like the message it came in (own conversation, or someone who may read others' messages: audited `read:media`) |
| Forget | the runtime, hourly (`keep_received`) or `media.forget_received(conn, tables, older_than)` | the file goes, the message stays (`media` set to null). A file still used elsewhere (sent by us, or referenced by the app, e.g. a poster) stays |

Why this shape (the research behind it):

- **Bytes, not URLs or provider file ids.** A provider's file id saves re-sending, but it is tied to
  one provider; an agent that falls back across providers can't use it. A URL means a public
  endpoint for private photos. Bytes work with every provider and leak nothing.
- **Resize before keeping.** A model's cost follows pixels (Anthropic: 28 px patches, standard tier
  scaled to 1568 px; OpenAI: 32 px patches, "high" to 2048 px). A phone photo is 12 MP: kept at
  1568 px it costs about 1.5k input tokens wherever it goes.
- **History is a budget, not a rule.** Chat products keep every image in the context and resend it
  each turn. In a messaging conversation the photo matters most in its own turn; `history_images`
  decides how many come back, and the rest stay as a line of text.
- **Opt in.** Only a model that reads images should get them (OpenRouter lists `input_modalities`
  per model); `images` is off by default.
- **Keep it yourself.** Neither WhatsApp (7 days) nor Telegram promises to keep a file; the team
  may want to see it later, and retention is the app's decision.

## Voice messages (`meydan.speech`)

People speak instead of typing. meydan handles the recording in two ways, and an app can use both:

```python
from meydan.speech import transcriber

listener = transcriber(llm.model("vertex:gemini-3.5-flash@global"), settings={"thinking": False})
Runtime(engine, tables, channel, reply, transcribe=listener)  # its words are the message's text
reply = handler(agent, engine=engine, tables=tables, audio=True)  # the agent hears it itself
```

**A transcription is a stand-in, not the best way to understand someone.** It keeps what was said and
loses how: tone, hesitation, irony, emotion, two people speaking. A model that hears gets these;
one that reads the transcription can't know that they were there. Speech benchmarks show that loss
([WildSpeech-Bench](https://arxiv.org/abs/2506.21875)). Hearing is not better at everything: models
often reason worse over speech than over the same words as text
([SAKURA](https://arxiv.org/abs/2505.13237), [a study of the gap](https://arxiv.org/abs/2603.01502)).
So give an agent that hears both: the recording, and its words beside it.

| Your situation | Use | Why |
|---|---|---|
| the agent's model hears | both | the agent gets how it was said and the words; timing, history and the team read the words |
| the agent's model reads only text | `transcribe=` | the agent answers what was said. Tell it that it did not hear the voice, so that it says nothing about the tone. Where tone decides (a complaint, someone upset, a language or singing lesson), use a model that hears, or let a person listen |
| the recordings may not go to a model | neither | the agent sees `[audio]`: say in its instructions what to do then |
| only `audio=True` | not advised | everything but the agent's own turn sees an empty message |

- **The agent reads `[audio] the words`** (`[voice]` on Telegram). `[audio]` alone: there are no
  words. Tell the agent what to say then, such as asking the person to write.
- **The turn waits for the words** up to `ingest_wait_s` (20 s unless you set it). Set it higher
  when you use `transcribe=` (45 s, for example). `transcribe_timeout_s` (60 s) ends one try. A long
  recording does not hold up other people's messages.
- **Nothing is guessed.** The transcriber is not given a list of words to expect: with one, a
  model wrote whole sentences for a recording with nothing in it.
- **Your own transcriber** is an async function from a `Recording` to its words. Raise
  `PermanentError` when trying again can't help.

**Formats.** A voice note is Ogg (Opus). An audio file that someone shares can be AAC, AMR, M4A or
MP3. meydan keeps what was sent, and gives a model a copy in MP3 only when that model does not read
the type (`speech.ready`; extra `speech`, PyAV). Behind `openrouter:` and `vertex-openai:` nothing
says that a model is deaf, so only models that were heard to hear are accepted (`CHAT_HEARS`);
another one is a `ValueError` at startup.

**On a screen.** The line has an `audio` part ([observe](observe.md#a-conversation-as-the-person-saw-it)):

| Field | Says |
|---|---|
| `media` | the recording's key; null when it is not kept (`keep_received`) |
| `recorded` | true: spoken into the app; false: a file they shared |
| `transcription` | `writing`: show that it is being written down; `written`: `text` is what is said, so say that it was written from the recording, and let the reader play it; `none`: no text, show the player alone |

`GET /observe/media/{media}` plays it. It answers `Range`, which Safari needs and which moving
inside a recording needs. Safari plays Ogg only since 18.4: offer `?as=mp3` as the second source.

```html
<audio controls preload="none">
  <source src="/observe/media/KEY" type="audio/ogg; codecs=opus">
  <source src="/observe/media/KEY?as=mp3" type="audio/mpeg">
</audio>
```

Keep `preload="none"`: opening someone else's recording is audited, so load it when it is played.

Not here yet: other kinds (documents, video: `fetch_media` takes their names once a channel
downloads them and an agent can use them), Instagram attachments, and cleaning up files we sent
that are no longer used.
