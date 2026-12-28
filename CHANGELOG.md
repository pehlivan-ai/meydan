# Changelog

What changed in each release. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [Semantic Versioning](https://semver.org/) (before 1.0, a minor version may change
tables or APIs; the entry says how to upgrade).

## [Unreleased]

## [0.111.0] - 2026-12-28
### Added
- Voice messages (`meydan.speech`, experimental). `Runtime(transcribe=transcriber(model))` writes
  them down as they arrive: the words are the message's text, for the agent, timing, history and the
  team. `handler(audio=True)` gives the recording to an agent whose model hears. A recording that the
  model can't read is converted to MP3 (new extra `speech`)
  ([docs](docs/media.md#voice-messages-meydanspeech)).
- A conversation's line has an `audio` part: the recording, whether it was spoken into the app, and
  the state of its transcription (`writing`, `written`, `none`).
- `GET /observe/media/{key}` answers `Range`, and gives a recording as MP3 with `?as=mp3`.

### Changed
- Telegram: a voice message has the kind `voice` and an audio file `audio`; both were `unknown`.
- Only `meydan` says what you can do, instead of an error.
- `meydan.cli` is a folder now, one file for each topic. `meydan` and `python -m meydan.cli` work as
  before.
- The command is experimental: its commands and their output can change in each release.

No migration.

## [0.110.0] - 2026-12-28
### Added
- What an external system says is a fact on the bus too: every event a live integration accepts, under
  its `type` (`school/1.enrolled`). Outcomes, and through them marketing, and the app's own
  subscribers hear of it beside its handler, each at its own pace. The fact names the integration
  and the message, never what it says: `integrations.message(conn, fact.subject_id)` reads that.
  Nothing is announced on trial ([docs](docs/integrations.md#when-more-than-one-part-cares)).

No migration.

## [0.109.1] - 2026-12-28
### Added
- meydan is on [PyPI](https://pypi.org/project/meydan/): `uv tool install meydan` for the command,
  `uv add meydan` for an app. Each version tag from now on goes there. The tags on GitHub stay.

No migration.

## [0.109.0] - 2026-12-25
Agents and systems can set up meydan apps more easily. This is the first step: a terminal can sign in
to an app.

### Added
- `meydan auth login`, `status` and `logout`: sign in to an app from a terminal. You get a code and
  send it from your phone, as in the browser. No password, and no key to copy
  ([docs](docs/auth.md#sign-in-from-a-terminal)).
- The command `meydan`, installed with the package. `python -m meydan.cli` still works.
- An app can put its own commands beside these: `meydan.cli.main(more=[...])`.
- `GET /auth/session`: who this session belongs to.

### Changed
- `meydan.auth` loads the database driver only when an app uses it. The terminal side needs no extra.

No migration.

## [0.108.1] - 2026-12-25
### Fixed
- Python's garbage collection stopped the whole process to go through all the code and libraries of
  the app. They are now left out of it (`RuntimeConfig.gc_freeze`, on): with 260,000 objects loaded,
  the longest stop went from 128 ms to 8 ms. The stops are logged each hour
  ([docs](docs/wake.md#shorter-stops)).

No migration.

## [0.108.0] - 2026-12-25
Conversation indexes and `last_message_at`: the time to read a conversation, or the list of them,
no longer grows with all the messages there are.

### Efficiency gains
| Test data, milliseconds | Before | Now |
|---|---|---|
| The list, 200 rows: 500 conversations, 10,000 messages | 313 | 19 |
| The list, 200 rows: 2,000 conversations, 100,000 messages | more than 15,000 | 28 |
| The list, 200 rows: 10,000 conversations, 600,000 messages | more than 15,000 | 31 |
| What was said in one conversation: 600,000 messages in all | 57 | 0.4 |

### Added
- Indexes on the inbox (conversation and time, sender, time) and on the outbox (conversation and
  time). Before, every turn that read what was said went through all messages.
- `conversations.last_message_at`: when the last message, either way, was stored. It is written in
  the same statement as the conversation's version, and the list is ordered by it
  ([docs](docs/conversations.md#how-the-list-stays-fast)).
- `conversations.changed(message_at=)`, for code that stores a message itself.

### Changed
- `GET /operator/conversations` keeps the order of `query.conversations`. A draft that waits for
  a review now moves its conversation up there too, as in `GET /observe/conversations`.

### Upgrade
Generate a migration before you run this version: one column, five indexes. Then add this to it,
after the indexes. Without it, all old conversations have the time of the migration:

```sql
UPDATE meydan_conversations c SET last_message_at = coalesce(greatest(
  (SELECT max(received_at) FROM meydan_inbox m WHERE m.conversation_id = c.id),
  (SELECT max(created_at) FROM meydan_outbox m WHERE m.conversation_id = c.id)), c.created_at);
```

- The version before this one runs on the new tables, but does not write the column. If it still
  receives messages after the migration, run the statement once more when it has stopped.
- A plain `CREATE INDEX` stops writes to the table while it runs. With many messages, build the
  four on the inbox and the outbox with `CREATE INDEX CONCURRENTLY` (Alembic:
  `postgresql_concurrently=True`, in an `autocommit_block()`).

## [0.107.0] - 2026-12-24
Efficiency gains: an app that nobody writes to costs next to nothing, and an answer starts as the
message arrives.

### Efficiency gains
| Idle, test data | Before | Now |
|---|---|---|
| 1 app, queries a second | 14.7 | 0.6 |
| 20 apps on one machine, queries a second | 286 | 12 |
| 20 apps on one machine, processor cores | 0.28 | 0.017 |

### Added
- `meydan.wake` ([docs](docs/wake.md)): loops that sleep until there is work. What writes the work
  wakes them in the same transaction (Postgres `NOTIFY`); what waits for a time is done at that
  time; a slow look (`fallback_s`, 30 s) finds what no wake-up told, and logs it. `wake`, `Waker`
  and `work` are there for an app's own tables too.
- Meydan App platforms, many apps on the same machines, are supported on purpose, at no cost to a
  single app ([docs](docs/wake.md#meydan-app-platforms)). Cross-platform interoperability is
  planned.

### Changed
- The runtime's worker, sender and reviews, and the bus, no longer ask the database twice a
  second.
- `RuntimeConfig.poll_s` and `Bus(poll_s=)` count only while wake-ups can't be heard (no
  connection, or a pooler in transaction mode in between): then the loops look as often as before.
- Code of yours that writes to meydan's tables itself should call `wake(conn, "runtime")` there;
  without it the work is found within 30 s instead of half a second.

No migration.

## [0.106.1] - 2026-12-24
A fix for who is waiting, not related to integrations.

### Fixed
- Who is waiting (`waiting`, asked again and again by the runtime) looked for a reply to every
  message ever received, not only to those a turn gave up on (since 0.101.0): its
  cost grew with messages in times messages out. No migration.

## [0.106.0] - 2026-12-24
Developments that make external system integrations easier with Meydan Apps.

### Added
- `meydan.integrations` (experimental): a business's own system connects to a Meydan App by an
  invitation link and a key pair of its own. Then events, queries and requests pass both ways, in
  protocols the developer defines. The system needs no address. Permissions per integration, a trial
  before anything reaches the app, `health()` for each. docs/integrations.md.
- `meydan.integrations.touchpoints` (`TouchpointNews`, `When`): a touchpoint an external system's news
  brings about is written once, in the Meydan App. What the system is asked to say, the checks, the
  choice between touchpoints, their templates' state and the answer back follow from it.
- `meydan.integrations.client`: the external system's side in Python, for tests too.
### What keeps it safe
- Every request is signed with a key that never leaves the external system; an invitation is good
  once. Only what was allowed passes, it starts on trial, and either side can cancel at any time.
  What it does not protect from is written too: docs/integrations.md, "What keeps it safe".
### Upgrade
- Generate a migration before running this version: new tables `bridge_outgoing` and
  `connection_invitations`; new columns on `connections` (`allow`, `trial`, `seen_at`, `ended_at`,
  `ended_by`) and `bridge_events` (`trial`, `answer`). Plain bridges behave as before.

## [0.105.0] - 2026-12-22
The agent waits for the person who is there.

### Added
- `meydan.runtime.review` (experimental): `Runtime(review=Review(...))`. While someone of the team is
  in a conversation (presence), the agent's reply is held (`status="held"`, `wait="review"`). They
  choose what goes, `POST /operator/conversations/{id}/review`, with the agent's words, their own,
  or new ones. It goes by itself when nobody is there any more, or after `at_most`. docs/review.md.
- `Line.wait`, and `Line.pending` on their messages: nobody took it yet.
- `ConversationRow.review`: a reply waits for the team. Its draft isn't the row's last message.
### Fixed
- Writing as yourself is not stopped by a reply that never went (`seen`).

## [0.104.0] - 2026-12-19
How much a model thinks, said once.

### Added
- `LLMSettings.thinking` (`MEYDAN_LLM_THINKING`): `False`, `"low"`, `"medium"`, `"high"` or `"max"`,
  for the model and its fallbacks, on every provider. An agent's own `model_settings` win over it.
  Not set, nothing changes. docs/llm.md.
- docs/llm.md: how to choose a provider, and what to look at when you go between two.
### Fixed
- `vertex-openai:`: `thinking` was dropped without a word. It now reaches
  `deepseek-ai/deepseek-v4.1-flash-1017-maas`, also from an agent's `model_settings`. A model that
  isn't known to take the setting is refused when it is built.

## [0.103.1] - 2026-12-19
What the agent gave up on is answered once the team gives the conversation back.
### Fixed
- A message the agent gave up on is answered after a takeover. It stayed closed: the team gave the
  conversation back, and the person got no answer until they wrote again. Now a takeover puts it
  back among what waits, if nobody answered it and the channel still lets us answer.
  `operator.takeover(..., rules=)`: the channels' rules, for an app that changed them.

## [0.103.0] - 2026-12-19
The agent works beside the person who answers.
### Added
- `meydan.assist` (experimental, extras `runtime` + `agent`): while a person has a conversation, the
  agent drafts what they could say. `Assist(runtime).draft(conversation_id)` is a fork of the app's
  own agent: nothing is sent, and a tool that changes something is listed (`Draft.proposed`) and not
  run. `revise(conversation_id, messages, note)` changes what is on the screen as the person says,
  with an `Editor` of its own if given: code keeps every message it was not told to change.
  `meydan.assist.web.routes` (extra `api`). docs/assist.md.
- `operator.send(..., messages=)`: several messages, or a pin, as the person.
- `Runtime.turn_of(conversation_id)`: the turn a conversation would get now, read only.

## [0.102.0] - 2026-12-19
Where people met the business, and every network told in its own words.

### Added
- `meydan.marketing`: conversions go to several networks, `Signals(..., to=[...])`. Each is told in its
  own words and none holds up another. What a network answers is `marketing.Network`, so an app can
  bring its own.
- `signals.missing()`: what each network still needs, as sentences a person can act on. Meta's asks
  Meta which permissions the token has and says where to turn on the one it lacks.
### Changed
- `marketing.Clicks` is `Encounters`, `Click` is `Encounter`: where someone met the business, of which
  an ad click is the first kind. `source_type` is `kind`; `last()` is `last_click(network=)`.
- `send=` is `MetaConversions`' (it was `Signals`'). `Signals.of()` answers by network.
- **An app that uses `meydan.marketing` runs this migration before this version:**
  ```sql
  ALTER TABLE marketing_clicks RENAME TO marketing_encounters;
  ALTER TABLE marketing_encounters RENAME COLUMN source_type TO kind;
  UPDATE marketing_encounters SET kind = 'ad' WHERE kind IS NULL;
  ALTER TABLE marketing_encounters ALTER COLUMN kind SET NOT NULL;
  ALTER INDEX ix_marketing_clicks_actor RENAME TO ix_marketing_encounters_actor;
  ```

## [0.101.0] - 2026-12-19
Nobody waits unseen.
### Added
- `meydan.runtime.waiting` (experimental): `RuntimeConfig(waiting_after=timedelta(minutes=15))`
  states `person.waiting` once for each wait when nobody answered a person for that long, whatever
  the reason: a conversation someone has and forgot, a handoff, a turn given up, a bug.
  `waiting(conn, t, after)` reads who waits now. Off unless asked. docs/waiting.md.
- `notify.when_waiting(engine, t, kind=, ...)`: a subscriber that rings the team for it.
  `taken_over=False`: only when the agent should have answered.
### Changed
- `Handoff(silent=True)` needs `wait` (ValueError): without one, a person nobody answered never
  heard anything, and a conversation given back could return to the team in silence.
### Fixed
- `meydan.runtime.hold`: a decision to wait was lost, without a word, when the message was being
  marked seen at that moment (both write the same row). The turn then ran as if nobody had decided,
  so the agent could answer a person who was still writing.

## [0.100.2] - 2026-12-19
What takes longer than a week still reaches the ad it came from.
### Fixed
- `meydan.marketing`: a conversion goes with the person's latest ad click however long before it was
  (it was dropped after seven days, so what takes longer than a week, a lesson attended, an
  enrolment, never reached the ad). An event's own seven days stand. Both are now the network's
  (`MetaConversions.event_window`, `click_window`); `Clicks.last(within=)` may be left out.

## [0.100.1] - 2026-12-19
What a person gives back is the agent's to answer.
### Fixed
- `meydan.handoff`: a conversation that a person gave back was handed to them again at once, when
  the agent asked for a handoff in that turn. What already waited is not made to wait again: a
  handoff with `wait` is refused for it (`hand_off` returns False).

## [0.100.0] - 2026-12-19
The agent leaves a conversation to a person.

> **A note from the developer.** Happy meydan v0.100! A meydan is a town square, and in this release
> the agent learns to step aside there and let a person speak. Thank you to everyone who built with
> it, broke it and said so. Here's to many more hundreds. Nice yüzlere!

### Added
- `meydan.handoff` (experimental, extra `runtime`): `Handoff(name, description, wait=, silent=)` is
  one way to hand a conversation to a person, declared by the app; meydan has none of its own.
  `handoff_tool(*kinds)` lets the agent choose from a closed list, `hand_off(kind, note)` is for
  code (inside a tool, or anywhere with `conn`, `tables` and `conversation_id`). With `wait` the
  agent goes on when nobody came, told so (`Turn.handed_off`), once for what waited; without it,
  when a person gives it back. `silent`: the turn's reply is not sent, so a person can be first.
  Made when the turn is recorded. The fact `conversation.handoff`. docs/handoff.md.
- `notify.when_handed_off(engine, t, kind=, ...)`: a subscriber that rings the team.
- The operator's rows, desk and `Takeover` say `handoff` and what the person should know.
### Changed
- New nullable columns `operator_holds.handoff` (String(60)) and `handoff_note` (Text): **an app
  adds them with a migration before it runs this version.**
- `operator.handback` ends the hold and keeps its row (it was deleted).
- `notify.when_taken_over` rings every device while the agent's handoff is nobody's yet.
### Fixed
- `Runtime.health`: a message that waited through a takeover waits since the takeover ended, not
  since it arrived, so a hold that ends is not reported as stuck work.

## [0.99.0] - 2026-12-18
The ads learn who came for more than a conversation.
### Added
- `meydan.marketing` (experimental, extra `runtime`): `Clicks` keeps the ad click a WhatsApp
  message carried (`referral`, `ctwa_clid`) with the person, from `message.ingested`; `Signals`
  sends each conversion the app maps (`send={"app.trial_booked": "LeadSubmitted"}`) to Meta's
  Conversions API for business messaging (`MetaConversions`), once, with the click and nothing
  else about the person. It waits while the dataset, token or account is missing, lets go of
  one too old for Meta (seven days), and keeps what became of each. New tables:
  `marketing_clicks`, `marketing_signals` (`define_tables`). docs/marketing.md.

## [0.98.0] - 2026-12-18
An objective, situational outcome can be interpreted and projected differently by different
actors.
### Added
- `meydan.outcomes` (experimental, extra `runtime`): what something came to, for someone. The
  same thing can be a different outcome for each one it touches; every outcome says whom it is
  for: one of meydan's actors or the app's own kind (`Owner("app.student", id)`), and may say
  whom it is `about=` when that is someone else (the business's conversion is about the person
  who booked). `Conversion` is the business's outcome, the only kind marketing may use, and never
  a person's (refused for a `person` actor). `@outcomes.on("app.enrolled")` turns a fact of the
  bus into the outcomes of every owner, together in one transaction; `outcomes.record(conn, ...,
  source=)` keeps them where they happened. One per (source, name, owner); each new one is the
  fact `outcome.reached`. Read with `of`, `get` and `from_source`. The table is personal data.
  New table: `outcomes` (`define_tables`), created by the app's migrations. docs/outcomes.md.

## [0.97.1] - 2026-12-17
An answer that arrives while its question is being sent.
### Fixed
- `meydan.runtime.expect`: closing an expectation no longer waits for its asking message while the
  sender holds it. The two took the message's and the conversation's rows in opposite order and
  could deadlock (since 0.72.0). When the sender lost, the question had left but was not recorded,
  and went again. A question being sent is now left to the sender: too late to cancel.

## [0.97.0] - 2026-12-17
Two moments every team wants on its phones.
### Added
- `notify.when_new(t, kind=, title=, body=, url=)`: an `on_receive` observer for someone the app
  did not know (every subscribed device).
- `notify.when_taken_over(t, kind=, title=, body=, url=, everyone=False)`: every message in a
  conversation someone on the team has taken over rings whoever took it (a hold's `taken_by`
  is the subscriber), or every device; a hold that has ended rings nobody. A recommended
  practice for any app with takeover: docs/notify.md, docs/operator.md.

## [0.96.0] - 2026-12-17
What the agent knows, kept as data people edit.
### Added
- `meydan.facts` (experimental, optional): facts an agent says that are not data the app's code
  acts on. One live fact per (subject, topic): `says`, `say_when` (bring it up unasked only
  then), `position`. `Facts.put` / `remove` write a version for every change (who, when, what it
  said) and an audit row; saying the same again writes nothing. `of(conn, subjects)` in the order
  asked: what an agent reads. `history`. `routes(facts, engine, auth)`: a team's screen behind
  `facts:read` / `facts:write`. Tables `meydan_facts`, `meydan_fact_versions` (`define_tables`,
  classed catalog). docs/facts.md.

## [0.95.0] - 2026-12-17
A touchpoint with a picture, and one approved with numbered parameters.
### Added
- `Words(header="image")`: a picture above the words, a different one each time:
  `Touchpoints.message(..., media=key)` (a meydan.media key). Missing, or given to a touchpoint
  without an image header: `TouchpointError("media")`. Without a template it goes as the picture
  with its words as the caption.
- Numbered blanks (`{{1}}`, `{{2}}`, …) for templates approved at Meta with positional
  parameters: `whatsapp_payload` writes `parameter_format: "POSITIONAL"` and `body_text`
  examples. One kind of blank per touchpoint, numbered from 1 without gaps, checked when
  `Touchpoints` is built (`TouchpointError("blanks")`).
- `whatsapp_payload(..., header_handle=)`: the HEADER component of an image header.
- `Touchpoints.message(..., recall=, fallback=)`, as on any message.
### Changed
- A touchpoint's digest includes its header: one that gains or loses a picture is synced again.
### Fixed
- `Timing.from_env`: a `TIMING_PATIENCE` or `TIMING_FOLLOW_UPS` the environment does not set no
  longer overrules the app's own (`follow_ups=0` became 1 when nothing was set).

## [0.94.0] - 2026-12-05
Buttons in the app's own message.
### Fixed
- A press was refused as "no longer valid" when the buttons came in a message the app sent itself
  with its own ref (to follow its reads), not through `ask`: the press was matched to the asking
  message by its ref only. It is now also matched by the asking turn.
### Added
- `expect.asked_in(conn, tables, expectation_id, turn_id)`: record the turn whose message carries
  the buttons, when the app sends them itself. docs/expect.md.

## [0.93.0] - 2026-12-05
The reply window runs from when the person wrote.
### Fixed
- The reply window was measured from when a message reached us (`received_at`), not from when
  the person wrote it. A channel delivering hours late (WhatsApp redelivering after an outage)
  left meydan thinking the window was open after it had closed by the channel's clock: free-form
  messages failed (WhatsApp 131047) where a template was needed. Now everything that decides the
  window measures from `wrote_at` (`meydan.runtime.reach.wrote_at`: the channel's timestamp,
  never later than the arrival): `reach`, `reach_many`, `audience.reachable`, the outbox's
  `wait="window"`, `operator.window` and the worker's give-up horizon.
### Upgrade
- Nothing to migrate. Apps computing the window themselves from `received_at` should use
  `wrote_at(inbox)` (tests that write messages with a fixed old date now see a closed window).

## [0.92.0] - 2026-12-05
Answers the agent replies to; several photos at once.
### Added
- `Intercepted(turn=True)`: a message handled (recorded) and still the agent's to answer.
- `expect`: `on_answer` may return `None`: the answer is recorded and the agent answers the
  press as any message (its turn runs), e.g. options the app counts while the agent talks.
- `Outbound.album(keys, caption=, choices=, ...)`: photos one after another, the words (or a
  question with buttons) under the last. docs/reply.md.

## [0.91.0] - 2026-12-05
A photo above choices.
### Added
- `Outbound.choices_message(..., media=)`: a photo (a meydan.media key) above the question; on
  WhatsApp the header of reply buttons, uploaded by the sender like an image; `choice_style`
  refuses it with a list (WhatsApp lists take no picture). docs/reply.md.

## [0.90.0] - 2026-12-05
Narrowing an audience: attributes and conditions.
### Added
- `meydan.audience`: `Attribute` and `Value` (what an audience knows about each member, a list or
  `(conn, params) -> list`), `Condition` (a member's value is one of these, or with `negate` none
  of them; stored as data), `Audiences.members(..., where=, only=)` (all conditions hold; only
  these people; an unknown attribute or value is refused), `Audiences.attributes`,
  `Audiences.facets` (how many have each value). docs/audience.md.

## [0.89.0] - 2026-12-05
A video, as a person sends one.
### Added
- `Outbound.video_message(key, caption=, alt=, ref=, fallback=)`: a video from meydan.media,
  uploaded from the sending number and sent by id on WhatsApp (`type: video`), sent with the file
  on Telegram (`sendVideo`), refused on Instagram (not supported yet, as images). meydan does
  not convert it: docs/media.md says what WhatsApp plays.

## [0.88.0] - 2026-12-05
Audiences: whom something is for.
### Added
- `meydan.audience`: `Audience` (a name, a label, a parameter model and the app's `resolve`),
  `Audiences.members` (resolved when asked: each person once, in the app's order, parameters
  checked), `reachable` (one query: who of them we may write to freely now: `open`, `closed`,
  `never`). docs/audience.md.
- `meydan.runtime.reach.reach_many`: `reach` for many actors in one query.
### Changed
- meydan.visual moved to the repository's root (`visual/`), its own package beside the Python
  framework. Upgrade: take it as `github:pehlivan-ai/meydan#<tag>&path:visual` (was
  `path:src/meydan/visual`). The Python package no longer carries it.

## [0.87.0] - 2026-12-04
Words that wait for the person's window.
### Added
- `enqueue(..., wait="window")`: free-form words for someone outside the reply window are held
  out of the line and go when they next write (a text or a tap, not a reaction), before the
  agent's reply; inside the window they go at once. Released as meydan stores the message
  (`meydan.runtime.outbound.release_window`), nothing of the app in between. docs/templates.md.
- `enqueue(..., not_after=)`: past it a pending or held message (waiting for the window or for a
  template in review) is cancelled, never sent late; the sender sweeps before each round.
### Upgrade
- Two nullable columns on the outbox, `wait` and `not_after`, and two partial indexes
  (`ix_<prefix>outbox_waiting`, `ix_<prefix>outbox_not_after`): generate a migration.

## [0.86.0] - 2026-12-03
The conversation part: a team's conversations, headless.
### Added
- `meydan.visual` `parts/conversation.js`: everything a console does with meydan.conversations,
  with no markup and no skin. The list and the thread read and kept live (ticks in place, the
  agent writing), who on the team is here and writing, the desk (takeover, handback), read
  marks, and the composer with the "answered while you wrote" stop (0.78 `seen`). `connect()`
  gives each part's attributes, roles and handlers (`role="log"` thread, `role="status"` typing,
  `role="alert"` stop, `data-direction`, `data-status`, …); `spread(element, props)` puts them
  on the app's elements. Routes where the app mounted them, texts from the app (English when
  none), the open conversation the part's or the app's (`selected`/`onSelect`).
- `scripts/visual-types.sh`: meydan.visual's `.d.ts` are generated from the JSDoc in its `.js`
  files (`write`), and TypeScript's strict checks run on the JavaScript. Run by hand: meydan.visual
  is experimental and changes often, so it is not part of CI.
### Changed
- meydan.visual names no UI kit.

## [0.85.0] - 2026-12-03
What a reply could not send is told to the next turn.
### Added
- An attachment that resolves to nothing or fails is left out as before, and now named in
  `turn.replied` (`left_out`); the next turn's `Turn.left_out` carries it and `meydan.agent`
  tells the model it never reached them (dev sim: a pay card left out, the agent said it was in
  the chat).

## [0.84.0] - 2026-12-03
The agent sees what waits, and a follow-up belongs to the newest line.
### Added
- `meydan.agent.waiting`, in every turn's view: the questions asked of this person with buttons,
  unanswered and in time (their words, until when), and what they wait for from someone else.
  docs/expect.md, "In the agent's view".
### Fixed
- `meydan.timing`: a follow-up decided after the agent wrote is not set when their message, or
  another reply of the agent, came while it was decided (it outlived the next reply, dev sim
  2026-12-03). What code sends after a reply decides nothing and doesn't count.
- meydan.dev: each message and console line shows on the app's clock as it was then, and a wait
  at the time it will be (`meydan.clock.Ahead` keeps its moves: `by_at`); a reply after time
  was moved showed the real time.

## [0.83.0] - 2026-12-03
meydan.problems: what went wrong, named and written down; the app says whether the agent knows.

Purpose: what an agent reads of a conversation and the conversation that took place should not
drift apart, and closing that belongs in one shared piece of the framework; what an agent need
not know stays out of it. This release closes a second gap: messages that never reached the
person. docs/problems.md.
### Added
- `meydan.problems`: `kind(name, about)` (a dotted name, its owner's prefix first), `record`,
  `Kind.error()` (a problem raised as `ProblemError`), `Policy({kind or "prefix.*": Known(agent=
  "note")})`. meydan's first kind: `message.not_delivered`, recorded once per message by the
  sender (a dead letter) and the receipt handler (`failed`).
- Table `meydan_problems` (`at`, `kind`, `source`, `subject`, `conversation_id`, `message_id`,
  `detail`). Upgrade: generate a migration (it adds the table).
- `meydan.agent.handler(problems=)`: the problems the agent reads, as
  `(System note, not from them: ...)` with what the person says next.
### Changed
- `transcript`: our messages are lines only when on their way or there (`pending`, `sent`,
  `delivered`, `read`); failed, dead, cancelled and superseded ones are not. A held one (a
  template in review) is a note, `direction="note"`; so are the problems the policy lets the
  agent know (`transcript(problems=)`).

## [0.82.0] - 2026-12-03
Forms work with an agent: the next question is always asked.
### Added
- meydan.forms with an agent (docs/forms.md, "With an agent"): `Forms.context` puts the open
  form in the turn's view (answered keys, the next question, its kind and who asks it); after
  the agent's tool gives an answer (or `Forms.begin`), the next question is asked by its kind:
  a text one is owed to the reply and added when the reply asks no question, a choice goes as
  buttons right after the reply, once (`Forms.subscribers`, `Forms.bind`; fact `form.asked`).
  `form.answered` carries `by`; new fact `form.begun`.
- `meydan.agent.owe(key, message, said=None)`: a tool says this turn's reply must carry a
  message; after the model replies, meydan adds it unless `said` (default: its words appear)
  finds it. `turn.replied` names what was added (`filled`). docs/expect.md, "Inside one turn".
### Changed
- `meydan.bus`: subscribers are drained side by side, each in its own order: a slow one (a
  model deciding when to answer, 20 s) no longer holds back another (a form's buttons due right
  after a reply, a pay card, "seen").
- A bubble that only repeats what a card of the same reply says (a choices question, a link's
  text) is left out; `Choices.question` tells the model no bubble says it again.

## [0.81.0] - 2026-12-03
meydan.visual: structure, not skin.
### Added
- `meydan.visual` (src/meydan/visual): the visual parts every app can use, headless and with no
  build step (plain ES modules, `.d.ts` beside them). First: `client/live.js` (`follow`: one live
  stream per browser, none in a hidden tab, `read` once without a stream, the `ready` data to
  every tab) and `client/presence.js` (`presence`: who is at a place, where this tab is, said
  only on change). Apps take them as `@meydan/visual` from the release they use.
- `meydan.visual` layout, structure not skin (no colour, type or shadow; `@layer meydan`,
  `:where()`, custom properties, logical properties): `layout/primitives.css` (stack, cluster,
  center, sidebar, switcher, grid; names from Every Layout) and `layout/canonical.css`
  (list-detail, from Material 3: side by side when its container is wide, one pane at a time when
  narrow, by container queries, so it is right full screen and in a side pane).
- CONTRIBUTING.md: visual parts are headless (layouts for general use, styled by the app).
  CLAUDE.md for coding agents.

## [0.80.0] - 2026-12-03
A location or contact card we sent reads as one in the transcript.

Purpose: what an agent reads of a conversation and the conversation that took place should not
drift apart, and closing that belongs in one shared piece of the framework, not in each app;
what an agent may not read stays out of it (`recall`). This release closes one gap: the kind of
what we sent.
### Changed
- `transcript` (what an agent reads of the conversation): a location or contact card we sent is
  named by its kind, as an incoming one is: `[location] Place\nAddress`, `[contact] Name\n…`.
  Its text alone read like something the agent had typed, and models attached the same pin
  again on later turns. `recall` still wins; what was sent is unchanged. Upgrade: nothing to do.

## [0.79.0] - 2026-12-03
Only the newest message is decided; what a reply carries, drawn in meydan.dev.
### Changed
- `meydan.timing`: when a message has a newer one after it, its decision is not asked for, and
  one that comes back after a newer message arrived is not written: its hold is `NEWER` ("new
  message came: ..."), and the newer message's decision, which reads every line, counts.
  Messages of one delivery are ordered by id (they share a time). `settle_s` (default 0): wait
  that long after a message before deciding, if fewer calls matter more than speed.
- The follow-up turn's prompt (`meydan.agent`): one short, warm line when a step of theirs is
  still open; `Quiet` only when nothing waits on them, or they were reminded since they last
  wrote.
### Added
- `Timing(..., notes=)`: the app's notes after the decider's instructions (its people's
  language: a word order where a sentence ends with its reason, say).
- `turn.quiet` (`{turn_id, why, next}`) when a follow-up turn sends nothing
  (`TurnContext.quiet`).
- meydan.dev draws what a reply carries as the channel does: a link's button, a pin, a contact
  card, a picture (`GET /dev/media/{key}`), a template's name and values, and the touchpoint it
  says; a quiet look and a message decided with a newer one are named in the console.

## [0.78.0] - 2026-12-03
Two replies to one question, stopped before they go.
### Added
- `operator.send(..., seen=)` and `POST /operator/conversations/{id}/messages {seen}`: the last
  line the writer saw. If the agent or someone on the team answered after it, nothing is sent:
  `AnsweredMeanwhileError` / 409 `{reason: "answered_meanwhile", line, author, name}`. The app
  shows it, then sends again without `seen`, edits or gives up. Optional: without `seen` it
  sends as before. `operator.answered_since(conn, t, conversation_id, seen)`.

## [0.77.0] - 2026-12-03
Presence: who is at a thing now, for any thing.
### Added
- `meydan.live.Presence` (docs/live.md#presence-who-is-here). A place is a name and a key
  ("order", ref); a member is who, their name (the server's), their connection and a small
  state. `presence.set` / `leave` / `at`; events `presence.<place>.join | update | leave`.
  Presence is tied to the live stream: when it ends, the member leaves after a 15 s grace.
  Browsers write only on change, never on a timer. Every process keeps a replica; processes
  say they are alive, and a connection nobody vouches for within 120 s leaves.
- `live.web.events(..., presence=, who=, name=)`: `ready` then says `{connection, you, present}`.
- `conversations.reader(person)`, `conversations.reader_name(conn, t, reader)`: the name from the
  server.
### Changed
- Conversations' presence is meydan.live's at the place "conversation": `/observe/stream` is the
  team's presence connection, and `POST /operator/conversations/{id}/presence` takes
  `{connection, doing}` (no `name`: the server's). 409: no such open stream. Only the team hears
  it.
### Removed
- `conversation.presence` (0.72, a tab said it every ~10 s), `conversations.presence()`,
  `PRESENCE_TTL_S`. Upgrade: say presence on change with the stream's `connection`.

## [0.76.0] - 2026-12-03
Something we owe a person: the agent does it at a good moment, the system makes sure.
### Added
- `meydan.runtime.expect.complete_by_key(conn, t, kind=, key=, answer=, by=, evidence=)`: complete
  the live expectation of a kind and key from our own side (the agent's tool, the team's
  action), no token. docs/expect.md has the recipe: an expectation as something we owe, the
  agent's tool completes it, `on_close` runs the app's handling (the system does it, the agent
  is woken, or both).
- `meydan.agent.Quiet`: looking again on its own (a follow-up turn, no new message from them),
  the agent may send nothing and say when to look again (`look_again`, no sooner than
  `LOOK_AGAIN_MIN`, 10 minutes); the runtime keeps that as the conversation's follow-up instead
  of dropping it (`TurnContext.look_again`). A message from the person is always answered.
### Changed
- The follow-up turn's prompt says: write only if it helps them now, otherwise Quiet.

## [0.75.0] - 2026-12-03
Timing has no default: the app says its ways to wait.
### Changed
- `Timing(model, waits)` and `Timing.from_env(model, waits)` need the app's ways to wait: a list
  of `reply_after`, `follow_up_after` and `no_answer` (from `meydan.timing`), or a decision model
  of its own. `Timing(model)` alone raises and says what to write. meydan suggests no set;
  docs/timing.md has an example without `no_answer` (every message answered). Upgrade: write
  your list (the example is 0.74's default without `nothing`).
- After the agent wrote, only a `follow_up_after` kind sets a follow-up. A "still writing" kind
  (`reply_after`) sets none.
- The decider's instructions: a short answer to what the assistant asked is a whole thought.
### Added
- `reply_after(name, "2m", description)`, `follow_up_after(name, "1h", description)`,
  `no_answer(name, description)` and `WaitKind` in `meydan.timing`.
### Removed
- `meydan.timing.Decision` and `meydan.timing.Wait`, the default decision. Its `nothing` kind left
  a message unanswered when a model took a short answer for a thanks.

## [0.74.0] - 2026-12-03
Controls for meydan.live streams.
### Added
- `meydan.live.web.available`: a dependency for stream routes. You can stop all streams without a
  deploy. Set `MEYDAN_LIVE=off` and restart. The routes then send 503, and a browser does not try
  again. Pages read the data one time. `/observe/stream` uses it.
### Changed
- After a restart, browsers connect again at different times. `live.web.events` sends a random
  `retry` of 2-6 s when you do not give `retry_ms`.
### Docs
- live.md shows how to use one stream for each browser (Web Locks and BroadcastChannel). It also
  shows how to close the stream in a tab that is not visible, and what to do when there is no
  stream. A test in Chrome ran this code.
- live.md, operations: the limit of six connections on HTTP/1.1 for all tabs; HTTP/3 without
  UDP 443; how to stop streams; uvicorn `--timeout-graceful-shutdown` and Caddy
  `stream_close_delay` for restarts. conversations.md refers to it.

## [0.73.0] - 2026-12-03
### Added
- `meydan.party`: `Parties.address(conn, seat_id, address, by=, name=None)`: an invited seat
  gets where it may be reached after the invitation (made with a name only, the number given
  later) or a corrected one. Same seat, code and time (a code passed on still works); an ask
  waiting at a replaced address is cancelled; fact `seat.addressed` (data also `by`). The same
  address again states nothing; SeatError "closed" unless the seat is invited.

## [0.72.0] - 2026-12-02
### Added
- **`meydan.conversations`** (docs/conversations.md), experimental: the core every app's console
  uses. meydan gives the data, the actions and the live events; the app gives the screen. The
  parts in one table: the list, the thread, unread counts, the desk, takeover and handback,
  writing as yourself, the stream, presence.
  Every change a console shows is published where it happens as a `conversation.*` event (via
  meydan.live), keyed by the conversation, with its version: `message` (in or out, the line's
  id), `status` (the ticks: pending, held, sent, delivered, read, failed, dead, cancelled,
  superseded), `turn`, `takeover`, `handback`, `read`; and, with no version, `thinking` (a turn
  started) and `presence`. Events carry ids and statuses, never text or addresses.
  `conversations.changed(conn, t, id, name, data)` is the one seam the runtime publishes
  through. A turn publishes only at its commit stage, so a message that arrives while the
  model thinks never waits for it.
- `GET /observe/stream`: the events each reader may hear (everyone's with
  `conversations:read:all`, turns only with agent details; otherwise messages and ticks of their
  own conversations; `conversations.hears`). `POST /operator/conversations/{id}/presence {doing:
  viewing | writing | left, name?}`: who on the team is looking or writing, heard for 30 s. Both
  sit on routes an admin service already mounts: no new prefix for a proxy to route.
- `GET /operator/conversations/{id}/desk` and `operator.desk` / `operator.window`: the compose
  box (may this reader write, the reply window and until when, who has it taken over and their
  name, who on the team wrote here).
- `operator_routes(..., serve={...})`: only the named parts (`list`, `row`, `summary`, `desk`,
  `presence`, `read`, `takeover`, `handback`, `messages`), for an app that serves the rest its
  own way. An unknown name raises.
- `version` on `ConversationRow` and `ConversationDetail`, read before the rest: apply live
  events newer than it.
### Changed
- `POST /operator/conversations/{id}/messages` writes an audit row (`operator:send`, subject
  the conversation: who wrote, never what).
### Upgrade
- A column, `conversations.version` (bigint, default 0): generate your migration. Adding it is
  instant on Postgres 11+.
- An app that served its own desk or audited send can mount meydan's (`serve=`).

## [0.71.0] - 2026-12-02
### Added
- **`meydan.live`** (docs/live.md), experimental: something changed, and everyone watching it
  hears at once. An event states one thing's value and its version (`Event`: name, key,
  version, data), published in the transaction that changed it (`publish(conn, name, data,
  key=, version=)`: heard once it commits, never if it rolls back; shorter than 8000 bytes as
  Postgres requires, so ids and a status, not documents). `publish_now(engine, ...)` is for
  truth from outside the database (a loop reading a source).
  `Hub.of(engine)`: one listening connection per process, each event to the subscriptions it
  matches (`subscribe(names, key=, allow=, latest=, buffer=)`: a name hears what is under it;
  `latest` keeps the newest version per thing for a watcher that is behind). A watcher that may
  have missed something gets `reset` (too far behind, or the connection dropped and came back).
  Subscribing returns only once listening has started, so "subscribe, load while holding events,
  apply newer versions" misses nothing. `LiveUnavailableError` when the database doesn't answer;
  `Hub.stats()` for health checks. Live is for timeliness, never integrity: what must happen is
  a row, a bus subscriber or a message.
  The parts are separate, each with its seam: `events`, `transport` (the `Transport` port,
  `PostgresTransport`), `fanout` (pure: `Selector`, `Fifo` and `Latest` buffers, `Fanout`),
  `hub`, `links`.
  `Links(secret)`: signed, short-lived links to watch one thing without a session (a link in a
  message); `previous=` rotates the secret.
- **`meydan.live.web`** (extra `api`): a subscription as Server-Sent Events on FastAPI's own SSE.
  `ready` first, each event under its name as `{key, version, data}`, then `reset`. `allow=` is
  required on every stream (a rule, or `web.anyone` for what is public on purpose).
  `web.link(links)` is the dependency that opens a link (404 otherwise). docs/live.md has the
  browser side in a few lines.
### Upgrade
- The `api` extra needs `fastapi>=0.135` (for `fastapi.sse`); the `runtime` extra needs
  `psycopg>=3.2.10`.

## [0.70.0] - 2026-12-02
### Added
- `meydan.timing` set up from one line to your own: `Timing(model)` (a Pydantic AI model or
  its name; an async decider still works), `patience="quick"|"normal"|"patient"` (every wait
  halved or doubled), and `Timing.from_env(model, ...)`: what operations set in the environment
  (`TimingSettings`: `TIMING=on|off`, `TIMING_PATIENCE`, `TIMING_FOLLOW_UPS`), None when off.
  docs/timing.md, "Setting it up".
### Fixed
- `Timing(follow_ups=0)` sets no follow-up at all: a time the person names ("back at noon") is
  answered now and not looked at again (it used to set one).
### Upgrade
- `Timing(decide, ...)`: the first argument is now `model`, a model or a decider; positional
  calls are unchanged.

## [0.69.1] - 2026-12-02
### Fixed
- A message answered without a turn (a button press an interceptor answered, meydan expect, so
  `meydan.forms` and `meydan.party` too; a reaction) gets its read receipt like any other: it was
  marked read in the database only, and the channel never heard it (no blue ticks). With
  `Presence(typing=False)` an answered message still gets none, as before.

## [0.69.0] - 2026-12-02
### Added
- **`meydan.forms`** (docs/forms.md), experimental: an app's questions (`Form`, `Field`: kinds
  `text`, `full_name` (two words), `choice`; Pydantic models, so a form an organizer edits is
  plain data) asked on any surface and checked in code (`check`, `Invalid` with a reason code).
  meydan asks, checks and tells; the app keeps: its `Subject` (`answers`, `save`,
  `on_complete`) says what is answered, keeps each checked answer where it wants and decides what
  a complete form means. `Forms(tables, forms)`: forms by name, or a function that finds one when
  asked. `give` (an agent's tool, a page), `missing`, `ask` (the next choice as buttons or a
  list on an expectation of kind `form`; `handler()` gives a press and asks the next),
  `Form.json_schema`. Facts `form.answered` (key and surface, never the value), `form.completed`.

## [0.68.0] - 2026-12-02
### Added
- **`meydan.runtime.hold`** (docs/hold.md): `hold(conn, tables, inbox_id, seconds, reason,
  answer=True)` holds an unanswered message: as the latest one, its turn runs no sooner than
  `seconds` after it arrived. `answer=False`: it opens no turn alone. Deciding when a person has
  finished is left to the app (a rule, a model on the bus); the runtime only holds.
  `RuntimeConfig.hold_new_s`: each new message starts held this long, until something decides.
- Supersede: a message that arrives before the agent's reply has gone out drops what was not
  sent, and the next turn answers everything at once. During the turn: its reply is kept as not
  sent (turn status `superseded`, its cost recorded). After it, while its bubbles still wait
  (paced): the agent's reply waits behind a newer unanswered message, and the next turn takes
  over what was not sent (outbox status `superseded`); answered without a turn, it goes out.
  The next turn is told what was done and what was going to be said (`Turn.done`,
  `Turn.unsent`; `meydan.agent` tells the model), so nothing is done twice or lost. At most
  `RuntimeConfig.max_supersede` (2) times per burst. `meydan.observe.acted(what)` records what a
  turn did (`turns.actions`); `meydan.agent` calls it with the tool's name after each tool that
  returns, unless the tool is marked `@meydan.tools.reads`.
- `meydan.rules`: `in_pieces` (a chat: a thought comes as several messages; an email: whole).
- `Overview.superseded`.
- **`meydan.timing`** (docs/timing.md): `Runtime(timing=Timing(model_decider(model)))`. After
  each message, the person's (`message.ingested`) and the agent's (`turn.replied`), one decision:
  send now, or wait until when and why. A Pydantic `Decision` (`reason` first, then `next: Send |
  Wait`) whose wait kinds each carry a description and a time: `reply_after` (they are still
  writing: hold their message, answer then) or `follow_up_after` (the next step is theirs: answer
  now, look again then). The default: opening 30s, fixing 20s, in_pieces 2m (reply after);
  their_move 1h, named_time (the time they named) (follow up after); nothing. An app writes its
  own (`kinds(decision)` checks it). `Timing(clock=)`: the app's clock, the time the model reads.
  A failed or late decider answers now and sets no follow-up.
- **`meydan.runtime.follow_up`**: `follow_up(conn, tables, conversation_id, at, why)`, `drop`. The
  agent looks at a conversation again at a time unless the person writes first: a turn with no
  messages, `Turn.why` saying why. At most one per conversation; a message drops it.
- `Turn.why`: why a turn runs when something chose its time (the hold's reason, or the
  follow-up's); `meydan.agent` tells the model. `turn.replied` (`meydan.runtime.worker.REPLIED`):
  a turn sent something.
- **`meydan.dev`** (extras `runtime` + `api`): `routes(runtime, to=)`, a local page where a
  developer writes to the app as a synthetic actor from a fictional number (+1 202 555-01xx),
  through `runtime.receive`. Two sides: the conversation as the person sees it (seen, typing,
  replies as sent, choices) and a console (why each message waited, each turn and follow-up with
  its time and cost, what waits now). The console moves time ahead: to the next wait, +1 min,
  +10 min, +1 h (`meydan.dev.skip`), and the app's clock as far (`routes(..., clock=)`).
  "typing…" shows while the channel shows it (`LocalChannel.typing_shown`), and a reply's
  buttons can be tapped: the tap arrives as a pressed button (`reply_payload` reads its id). `?as=<number>` opens an actor. Only with a `LocalChannel`. Parts:
  `meydan.dev.timeline`, `meydan/dev/page/`.
- `meydan.clock.Ahead`: a clock source that can be moved ahead, for local development
  (`meydan.dev` moves it with the waits it skips).
- `meydan.sim.Sandbox(..., purpose="dev")`: a sandbox named for its use, `dev_...` (a developer
  writing to their app) or `sim_...` (a run, the default).
- `meydan.sim.catch_up(engine, tables)`: in a sandbox only (`sim_`, `dev_`), adds the columns and
  replaces the check constraints a newer meydan has, for apps whose migrations are older.
### Fixed
- `import meydan.bus` on its own no longer runs into an import cycle.
### Changed
- For every app, `timing` or not: an agent reply still waiting to go out (its bubbles are paced)
  waits behind a newer unanswered message, and the turn that answers it takes over what was not
  sent. A turn that acted is superseded too (it used to always send); the next turn is told
  what it did (`Turn.done`).
- `RuntimeConfig.max_wait_s` 8 → 30: a held burst may wait longer.
- `observe.problems` lists only `failed` and `gave_up` turns.
### Upgrade
- Migration: `meydan_inbox.reply_after` (timestamptz, null), `meydan_inbox.hold_reason` (text,
  null), `meydan_conversations.follow_up_at` (timestamptz, null), `follow_up_why` (text, null),
  `meydan_turns.actions` (jsonb, null); the `meydan_turns` and `meydan_outbox` status checks
  allow `superseded`.
- A handler may now get a turn with no messages (a follow-up, only with `follow_up` or
  `meydan.timing` in use): read `turn.why`.
- A handler that writes without `meydan.agent` calls `meydan.observe.acted("what")` after a
  change, so that if its reply is not sent the next turn is told (`turn.done`). Mark read-only
  `meydan.agent` tools with `@reads`.

## [0.67.0] - 2026-12-01
### Added
- `meydan.channels.local.LocalChannel`: a channel that sends nothing, for local development. The
  runtime, outbox and every flow work as in production; each message (a sign-in code too) is
  printed where the app runs and its outbox row reads `sent` (ids `local.<hex>`).
  `refuse_in_production(credential=)`: the startup check an app runs when it picks it (a local
  channel next to a real channel credential stops the app). docs/getting-started.md, step 2.

## [0.66.0] - 2026-12-01
### Added
- `meydan.data.operational(sim=counts(...))`: an operational table may offer its counts to a
  simulation too (e.g. which events are paid, by provider), never a row; the app sets up a
  stand-in from them. Secrets still never cross and are never counted.

## [0.65.0] - 2026-12-01
### Added
- `meydan.pay.dues.Dues.unsettle(conn, due_id, who=, note=)`: undo a settle (marked as covered,
  but nobody paid). Only from `settled`; the due becomes `cancelled` (closed, its link expectation
  cancelled, `settled_by` / `settled_note` kept), audited `due:unsettle:<kind>` by `who`, the fact
  `due.unsettled` (with `note`, required) instead of `due.cancelled`. The subject's optional
  `on_unsettled(conn, due)` makes it unpaid again; without one it is refused (`DueError`).

## [0.64.0] - 2026-12-01
### Added
- `meydan.data.sync_role(conn, plan, metadata, role)`: the role a simulation reads through, kept
  by the app's deploy (as the owner, after migrations): made without a sign-in (NOLOGIN), never a
  superuser or a role maker, granted exactly the plan, then audited (`DataError` stops the
  deploy). A class changed in code is held by Postgres on the next deploy, nothing run by hand.
- `open_role(conn, plan, role, password, minutes)` / `close_role(conn, role)`: a run lets the
  role sign in with a password it made itself, for a while (Postgres `VALID UNTIL`, audited
  first), and closes it after. No stored password.
- `python -m meydan.cli data sync|open|close` (the password on stdin, never an argument).

## [0.63.0] - 2026-11-29
### Added
- `meydan.data.audit(conn, plan, role)` / `assert_audited`: what a role can actually do, asked
  of Postgres itself, against what a plan allows. Postgres refuses by default; a role reads more
  only by being a superuser (or bypassing row security, or making roles), owning a relation,
  being a member of another role (`pg_read_all_data` among them), a privilege on a table or
  column (its own or PUBLIC's), or a SECURITY DEFINER function it may run. Each is asked; any
  readable column outside the plan, any write privilege, is a problem. Run it after `grants`
  and before every run that reads through the role.

## [0.62.0] - 2026-11-29
### Added
- **`meydan.data`** (experimental; docs/simulation.md): data classes `personal`, `catalog`,
  `operational`, `secret`, written in `Table.info` (or a column's) next to the columns. Every
  meydan table is classed; only `meydan_touchpoints` and `meydan_templates` may cross into a
  simulation. `plan(metadata, "sim")` says what would cross (marked catalog rows, held-back
  columns, personal tables as counts) and refuses a plan that could carry a person out (a shared
  row pointing at a table that stays). `assert_classified` fails on a table without a class.
  `grants(plan, metadata, role)` is the SQL that lets a database role read exactly that.
- **`meydan.sim`** (experimental): `Sandbox`, a database of its own for one run, dropped after
  it; `fill` copies what a plan lets cross from a source (read only) and returns the counts the
  app turns into synthetic people.
### Upgrade
- Nothing to migrate. An app that wants simulations classes its own tables (an unclassified
  table is refused by `plan`, not by anything else).

## [0.61.0] - 2026-11-29
### Added
- **`meydan.network`** (experimental, optional: nothing in the core uses it; docs/network.md): append-only, typed ties between people
  (`tie`, `ties`, `tied`, `neighbors`). A tie may end at an address until someone owns it; reads
  follow it to its owner. Each tie is a `network.tied` fact. New table via
  `network.define_tables` (`meydan_network_ties`); apps add it with a migration.

## [0.60.1] - 2026-11-29
### Changed
- `meydan_touchpoints` uses `text` columns (Postgres' advice; migration linters flag `varchar`).

## [0.60.0] - 2026-11-29
### Added
- **`meydan.touchpoints`** (experimental, docs/touchpoints.md): the moments an app speaks to
  people, written once (words in each language, buttons or a link, category, purpose) and sent
  on any channel. `Touchpoints.message` makes the Outbound (its template when it has one, with
  its words and button titles), `sync` keeps the new table `meydan_touchpoints` equal to the
  definitions, `whatsapp_payload` makes its template's create request, `drift` lists where
  Meta's copy differs. On WhatsApp the template is the touchpoint's route outside the window.
- `Outbound.titles` (a template's button titles) and `Outbound.touchpoint`; the sender's
  free-form form of a template uses the message's titles first. A channel without templates
  (no reply window) always carries a template message free-form.
### Upgrade
- New table `meydan_touchpoints` (in `define_tables`): apps add it in a migration.

## [0.59.0] - 2026-11-29
### Added
- The sender sends a template as the same words and buttons, free-form, when that reaches the
  person sooner or costs less: inside their reply window while its template is in review, or
  when it is a marketing one; to an address nobody owns yet while in review (free-form first,
  the template its fallback). `RuntimeConfig.template_in_window`: `cheapest` (default),
  `free_form`, `template`. docs/templates.md ("Inside the window") says why, with Meta's pricing.
- `templates.category`, `templates.buttons`.

## [0.58.0] - 2026-11-29
### Added
- `identity.adopt`, run by every active claim: the conversation an address had of its own (a
  contact we started before we knew whose it was) joins the actor's with the same endpoint and
  channel; its messages, turns, participants and hold move over; `conversation.merged` on the
  bus. One endpoint and one person: one conversation.
- `identity.proposed` and `identity.decide`: a person accepts (basis `person_confirmed`,
  `by_actor_id`) or dismisses a proposed claim.
### Fixed
- `expect.ask`: a message's fallback (sent if it can't be: a window closed) carries the same
  `ref`, so it is followed, and cancelled with its expectation, like the message.

## [0.57.0] - 2026-11-29
### Added
- **`meydan.events`** (experimental, docs/events.md): organized events, their crew and roles.
  `Events(tables, [Kind(name, object_type, roles)])`; `assign_role`, `remove_role`, `crew`
  (each member once, with their roles), `events_of`; roles are meydan.access assignments on
  `"<type>:<id>"`, audited, with domain events `event.role.assigned` / `event.role.removed`.
  Participation, tickets and a program are documented seams; a program's places are bookings.
### Removed
- The deprecated alias `meydan.events` for the bus (now meydan.bus), `Runtime.events` and
  `Runtime.events_once` (use `Runtime.bus`, `Runtime.bus_once`).
### Changed
- Docs, docstrings and tests use neutral examples (events, venues, halls) instead of one app's.

## [0.56.0] - 2026-11-28
### Changed
- `meydan.events` is now **`meydan.bus`** (docs/bus.md, which now says what it is in
  event-driven terms: event notification of domain events; a transactional outbox, a durable
  publish-subscribe channel, a polling relay, at-least-once delivery). `Events` -> `Bus`,
  `Event` -> `DomainEvent`; `Runtime.events` -> `Runtime.bus`, `Runtime.events_once` ->
  `Runtime.bus_once`. The tables keep their names.
### Deprecated
- `meydan.events` (the old names, with a DeprecationWarning), `Runtime.events`,
  `Runtime.events_once`: removed in 0.57.0, when `meydan.events` becomes organized events.
### Upgrade
- `from meydan.events import ...` -> `from meydan.bus import ...` (rename `Events`, `Event`).

## [0.55.1] - 2026-11-28
### Changed
- `Dues.settle`: `by` (who paid it, an actor such as an app's partner) also becomes the due's
  payer when it isn't whose it is; `note` is optional.

## [0.55.0] - 2026-11-28
### Added
- `meydan.pay.dues`: who pays may be someone else (`payer_id`, `Due.payer`); notices go to the
  payer by default (`Notice(to="payer"|"owner")`).
- `Dues.settle(due_id, by=, note=, who=)`: paid outside our checkouts (an organization covers it,
  cash, a transfer); state `settled` (`settled_by`, `settled_note`), fact `due.settled`, the app's
  optional `on_settled(conn, due)`. A checkout paid anyway still counts (`settled` -> `paid`).
### Upgrade
- The dues table gains `payer_id`, `settled_by` (both FK actors, nullable), `settled_note`
  (with a length check) and the state `settled` in its CHECK: apps add them in a migration
  (columns first; the CHECK dropped and re-added `NOT VALID`, validated separately).

## [0.54.0] - 2026-11-28
### Added
- `meydan.party`: a party made by someone who arranges it without taking part
  (`create(..., seated=False)`, returns `(party, None)`), and `assign(party_id, actor_id, by=)`:
  door `assigned`, straight into a seat (an organizer pairing people).
### Upgrade
- The seats' `door` CHECK gains `assigned`: apps that created `meydan.party` tables add it in a
  migration (drop and re-add the check, `NOT VALID` then `VALIDATE`).

## [0.53.1] - 2026-11-28
### Fixed
- `expect`: an expectation that closes (answered, cancelled, expired, undeliverable) cancels its
  asking message if it hasn't gone yet (`pending`, or `held` for a template in review): nobody
  can answer it any more. In `meydan.party` this means one door closing the others also stops
  their messages, not only their tokens.
### Added
- `identity.propose(conn, t, identity, actor, basis, evidence)`: a `proposed` claim, once per pair.
- `meydan.party`: a seat taken by someone other than the owner of the address it was given for,
  while nobody owns that address, records a `proposed` claim (basis `invitation`); it never links
  on its own (docs/identity.md).

## [0.53.0] - 2026-11-28
### Added
- `meydan.party` (experimental, docs/party.md): people in something together, each in a seat. A
  party has a kind (the app's, `app.team`), a subject, capacity as data (`Capacity.exactly(2)`,
  a range, no ceiling) and a state (forming, confirmed, cancelled); a seat has a role and a state
  (invited, accepted, declined, expired, left). Three doors to a seat: an address (`ask`,
  `ask_in`, on meydan expect, kind `party`), its short code (`redeem`, `find_code`) and a claim
  (`invited_by`, `accept(door=CLAIM)`). The app's handler per kind runs in the change's
  transaction (`on_accepted`, `on_released`). Facts `seat.*`, `party.confirmed`. Tables
  `define_tables(metadata)`: the app migrates them. Gathering, plan and circle are documented
  seams.

## [0.52.2] - 2026-11-28
### Fixed
- `observe.query.conversations`: newest first by the last message either way (the time the row
  shows), not only by the person's last message; a message or template we sent moves the
  conversation up, and one we started without an answer is no longer at the bottom.

## [0.52.1] - 2026-11-27
### Added
- `Notices.bind(runtime, dues)`: notices built before the runtime (it takes its subscribers when
  built) get it afterwards; until then a fact waits.

## [0.52.0] - 2026-11-27
### Added
- `meydan.pay.notices` (experimental): a due's facts become messages to the person, once per
  (due, notice), right after the agent's reply when a turn is running in their conversation (at
  most `max_wait_s` later), at once otherwise. `Notice(on, name, card, skip=, at=)`, `opened`,
  `paid`, `before_deadline`; `Notices(...).subscribers()` (one per notice). Patterns from Novu
  (dedupe key, `skip`) and Inngest (debounce with a maximum wait, sleep until, cancel when paid).
- `meydan.pay.dues` writes facts (meydan.events) in the change's transaction: `due.opened` (once
  per due), `due.<state>` on each transition.
- `meydan.runtime.reach`: `reach(conn, tables, rules, actor_id)` (where a person last wrote: the
  conversation, our endpoint, their address, whether the reply window is open) and
  `busy(conn, tables, conversation_id)` (a message of theirs not answered yet).

### Upgrading
- No table changes. An app with dues now emits their facts; nothing subscribes until it adds
  notices.

## [0.51.1] - 2026-11-27
### Added
- `Dues(kind=)`: the kind its links' expectations are recorded as (default `pay`), so an app that
  had pay links of its own keeps them working.

## [0.51.0] - 2026-11-27
### Added
- `meydan.pay.dues` (experimental): what an actor owes for one of the app's subjects, until a
  deadline. `define_table(name="pay_dues")` (one open due per subject and payer); the app's
  `Subject` handler per kind (`payable` -> `Payable` / `NotPayable`, `on_paid`, `on_released`);
  `Dues.open` (the live one and the same link when asked again), `link` (the token kept sealed
  with meydan.vault, so the same link goes out again and old buttons keep working), `resolve`
  (open and in time, or paid until `readable_until`: the person's own paid page),
  `checkout_handler` (a checkout of `due:<id>` -> its due, each transition once: paid, late paid,
  refund unless another attempt pays it, withdrawn), `cancel`, `expire`.
- `meydan.runtime.expect.by_token(conn, tables, token, kind=)`: the expectation a token was made
  for, in any state.

### Upgrading
- New table when an app takes `meydan.pay.dues` (its migration adds it). Nothing else changes.

## [0.50.1] - 2026-11-27
### Fixed
- `meydan.pay.checkout.define_table`: the id is made by meydan (`meydan.ids.uuid7`), not by a
  `uuidv7()` server default, which exists only from Postgres 18 (meydan supports 16+).

### Upgrading
- No change for a table created earlier: its server default stays and is not used.

## [0.50.0] - 2026-11-27
### Added
- `meydan.pay` (experimental; `meydan[pay]`), taking a payment for something an app sells from a
  conversation, by its design in docs/pay.md. First part: `meydan.pay.checkout`, one attempt to
  pay through the seller's own provider. `define_table(metadata, prefix=, name="pay_checkouts")`;
  `Checkouts.open` (pending, or refused / error with a `Reason`; a used reference retried once),
  `apply` (a status applied once: an audit row and one call of the subject's handler per change),
  `apply_result` (the browser's result is a hint: the signature with the connection's `hmac`, then
  the status from the provider decides), `refresh`, `sweep` / `run` (open sessions often, paid
  ones daily until `watch_until`). The `Provider` protocol (`needs`, `consents`, `base_url`,
  `open`, `status`, `signed`), `requirements` and `clean` (what the provider needs against what is
  known; phones by libphonenumber), errors by status and code, never a provider's text.
- docs/pay.md: the plan (dues, notices that join the turn, the pay page API, the ledger).

### Upgrading
- New optional extra `pay`. An app that had its own copy of the checkouts table keeps it by
  passing `name=` (the columns, constraints and index names are the same).

## [0.49.0] - 2026-11-26
### Added
- Links: `Outbound.link_message(body, label, url)` (kind `link`): a text with one button that
  opens an https page. WhatsApp sends it as an interactive call-to-action URL button (`cta_url`;
  `whatsapp.check_link`: text up to 1024 characters, label up to 20), Telegram as an inline URL
  button, Instagram as text (`link_text`: the body, then `label: url`). Its `text` (what
  transcripts read) is the body and `[link: label]`, never the address.
- `meydan.reply.Link` attachment (`resolve` -> `LinkRef(url, label, text, recall, ref)`, or
  `Link.of(...)` from a row): the model names the thing, the app's code builds the address; its
  text form goes as the `fallback`.
- `Outbound.template_message(..., url_suffix=)`: a template's URL button variable (WhatsApp:
  button `sub_type` url, after the quick replies).
- `meydan.observe`: a link we sent shows as `Line.link` (`LinkPart`: label, url).
- `meydan.channels.base.is_https`.

### Changed
- `Outbound.from_payload` ignores keys it doesn't know (a row written by a newer release), and
  `to_payload` writes the new `url`, `url_label`, `url_suffix` only when set, so a rollback still
  sends what was queued.

### Upgrading
- No table changes. An app that renders observe lines by kind may show `link` (`line.link`).

## [0.48.0] - 2026-11-26
### Added
- Fact `conversation.read` (`meydan.operator.STAFF_READ`): `operator.mark_read` emits it, with the
  reader. Subscriber `StaffSeen` (meydan.runtime.ingest) marks what is still unread in that
  conversation "seen" on the channel, each message.

### Changed
- While a conversation is taken over, `Seen` no longer marks its messages read: the person writing
  sees "seen" when someone on the team opens the conversation (`operator.mark_read`, e.g. the
  operator route `POST /conversations/{id}/read`), not before nobody has read it.

### Upgrading
- No table changes. Mark a conversation read when a person on the team opens it (the operator read
  route, or `operator.mark_read`) so its writer sees "seen" during a takeover.

## [0.47.0] - 2026-11-26
### Added
- `meydan.events` (docs/events.md): facts and their subscribers. `emit(conn, tables, kind, key=,
  subject_id=, channel=, data=)` writes a fact in the caller's transaction and a delivery for each
  matching subscription; `Subscriber(name, kinds, handle, channel=, delay_s=, max_attempts=,
  lease_s=)`; `Events(engine, tables, subscribers).run(stop)` / `drain_once()`; handler outcomes
  None, `Later(seconds)`, `PermanentError`, any other error (backoff, then dead); `retry`,
  `unsubscribe`, `Events.rescue`, `prune`, `backlog`. Subscriptions are rows, so a subscriber in
  one process gets facts emitted in another.
- `Runtime(..., subscribers=[...])`, `Runtime.events`, `Runtime.events_once()`; `Health.events_s`
  and `events_dead` (counted in `ok`).
- `meydan.runtime.ingest`: a message is *ingested* once its content is in the system: text at once,
  a photo once `Ingest` (subscriber of `message.received`) has kept it. Facts `message.received`,
  `message.ingested`. `RuntimeConfig.ingest_wait_s` (20 s).
- `seen_kind`: an `unsupported` message reads as what WhatsApp says it was (`[album]`).

### Changed
- "Seen" is a subscriber of `message.ingested` (`Seen`), `read_after_s` after arrival: per message
  (an album's photos share one second, so "the latest" was not always the last), only once its
  content is in the system, and a refused read receipt is recorded and tried again.
- A turn waits until its messages are ingested (at most `ingest_wait_s`): a photo is fetched right
  after arrival by `Ingest`, no longer inside the turn.
- `WhatsAppCloud.mark_read` raises when WhatsApp refuses (it swallowed every error).

### Deprecated
- `Runtime.read_once`: runs `events_once` and warns; use `events_once`. To be removed in a later
  release.

### Removed
- The reader loop (`Worker.read_once`, `_due_reads`, `_set_read`) and the worker's in-turn fetch
  (`_keep_media`): replaced by the subscribers above.

### Upgrading
- New tables `<prefix>events`, `<prefix>event_subscriptions`, `<prefix>event_deliveries` and the
  column `<prefix>inbox.ingested_at` (nullable): generate a migration (expand only; the previous
  release runs on it). Optionally mark messages already answered as ingested:
  `UPDATE <prefix>inbox SET ingested_at = received_at WHERE processed_at IS NOT NULL`; unanswered
  older ones wait `ingest_wait_s` once, then go on.
- Nothing else to change: the runtime registers and runs its own subscribers. Give yours with
  `Runtime(subscribers=[...])`.

## [0.46.0] - 2026-11-26
### Added
- `meydan.channels.base.seen_kind(kind, payload)`: a photo sent "as a file" (a document whose
  `document.mime_type` is an image, on WhatsApp and Telegram) is a photo: fetched and kept like
  one (`fetch_media`), read as `[image] caption` in turns and transcripts, shown as an image by
  `meydan.observe`. Other documents are not downloaded.
- Telegram: messages with a document are kind `document` (were `unknown`); `download_media`
  fetches a document's file too.

### Upgrading
- No table changes.

## [0.45.0] - 2026-11-26
### Added
- Photos people send (docs/media.md, "Files people send us"): channels download them
  (`WhatsAppCloud.download_media`, `Telegram.download_media`; optional on the `Channel`
  protocol), the worker keeps them before the turn (`RuntimeConfig.fetch_media`, default
  `{"image"}`), `Inbound.media` / `Said.media` carry the key, and `meydan.observe` shows and serves
  them like the message they came in.
- `meydan.media.prepare_image` (upright, long edge `IMAGE_MAX_EDGE` = 1568 px, JPEG, metadata
  dropped; extra `media`: Pillow), `receive`, `forget_received(conn, tables, older_than)`.
- `RuntimeConfig.keep_received` (None: keep) with an hourly sweep (`media_sweep_s`,
  `Runtime.forget_received_once`); `image_max_edge`.
- `handler(..., images=True, history_images=N)`: the turn's photos go to the model as bytes
  (labelled when several), the last N of the history too; `history(lines, images)`;
  `AgentHandler.content(turn)`.
- Extra `media` (Pillow).

### Upgrading
- Table change: `<prefix>inbox.media` (text, nullable, FK to `<prefix>media.key` ON DELETE SET
  NULL). Add it with your migrations (an Alembic autogenerate picks it up).
- Nothing reaches a model until the app sets `images=True`; set it only for a model that reads
  images. Photos are fetched and kept by default (`fetch_media`); set `fetch_media=frozenset()` to
  keep only text, and `keep_received` to your retention.

## [0.44.0] - 2026-11-26
### Added
- Reactions (an emoji on a message): WhatsApp's `reaction` messages are parsed: `kind`
  "reaction" (`meydan.channels.base.REACTION`), `text` the emoji ("" when taken back),
  `reply_to` the channel id of the message it is on.
- `meydan.channels.base.describe(kind, text, target=None)`: what an incoming message reads as
  where its text alone would mislead or be empty: "[image] caption", "[audio]", a reaction as
  `[reaction 🙏 to "…"]` (`target`: that message's text), plain text as itself.
  `MEDIA_KINDS` lists the kinds whose text is only a caption.
- `RuntimeConfig.answer_reactions` (default False).

### Changed
- A reaction opens no turn: it is stored as consumed (`processed_at`) when it arrives, so nobody
  answers a 🙏. `answer_reactions=True` gives the handler a turn for it like any message.
- `transcript` reads incoming messages through `describe`: a photo is named, a reaction says
  which message it is on (ours: its recall, else its text). Lines that were empty (a photo
  without a caption, a voice note) are no longer dropped from an agent's history.
- `meydan.agent`: the default prompt of a turn reads each message through `describe`
  (`meydan.agent.said(turn)`); an app's own `said` is unchanged.

### Upgrading
- No table changes. An app that wants its agent to answer reactions sets
  `RuntimeConfig(answer_reactions=True)`.

## [0.43.0] - 2026-11-26
### Added
- Connections also hold what we need to call them (`meydan.bridge.connections`): credential
  kinds `token` (what we present to their API: a bearer token, an API key) and `hmac` (a secret
  they sign their results with; the algorithm and what is signed are the app's), usually
  **theirs**. `add_credential(conn, t, keyring, name, kind, value, *, origin="theirs", by=None,
  valid_until=None)` keeps one of any kind (1 to `VALUE_MAX` = 4096 characters, nothing blank
  around it; `whsec` and `whpk` checked as before). `value(conn, t, keyring, name, kind)` opens
  the newest live one; None if there is none or the connection is unknown or off (off stops
  both ways). `listing`, `reveal`, `retire` and `reseal` treat them like any credential.
  `meydan.runtime.tables.INBOUND_CREDENTIAL_KINDS` / `OUTBOUND_CREDENTIAL_KINDS`.
- `meydan.bridge.manage`: `POST /{name}/secrets` takes `{"kind": "token" | "hmac", "secret":
  "..."}`, theirs (never generated, not returned; `manage` as before; audited `token:theirs` /
  `hmac:theirs`). Listing shows them with a fingerprint; reveal is the same opt-in (`reveal=True`,
  audited).
### Fixed
- `connections.credentials` (what `Bridge` verifies requests with) reads only `whsec` and
  `whpk`; before, any other kind would have been taken as a public key. A `token` or an `hmac`
  never verifies a request to us (no earlier release could store one).
### Changed
- `POST /{name}/secrets`: `secret` may be up to 4096 characters (was 200); a `whsec` is still
  24 to 64 bytes.
### Upgrading
- The CHECK constraint on `meydan_connection_credentials.kind` (your prefix) gains `token` and
  `hmac`. Autogenerate does not see check constraints: replace it by hand in a migration.
  Allowed values: `'whsec', 'whpk', 'token', 'hmac'`. Its name: `kind` with a plain
  `MetaData()`; with the usual naming convention (`"ck": "ck_%(table_name)s_%(constraint_name)s"`)
  `ck_meydan_connection_credentials_kind` (check with `\d meydan_connection_credentials`):

  ```sql
  ALTER TABLE meydan_connection_credentials DROP CONSTRAINT ck_meydan_connection_credentials_kind;
  ALTER TABLE meydan_connection_credentials ADD CONSTRAINT ck_meydan_connection_credentials_kind
    CHECK (kind IN ('whsec', 'whpk', 'token', 'hmac'));
  ```

  (With Alembic ops: `op.drop_constraint(op.f(NAME), TABLE, type_="check")` and
  `op.create_check_constraint(op.f(NAME), TABLE, "kind IN (...)")`; `op.f` keeps a naming
  convention from renaming it again.) It only widens, so the previous release runs on it
  (expand). Existing rows pass, so `ADD ... NOT VALID` then `VALIDATE CONSTRAINT` works where a
  linter asks for it. A downgrade must delete `token`/`hmac` rows first.

## [0.42.0] - 2026-11-25
### Added
- `meydan.bridge.manage.routes(bridge, auth, may=, audit=, names=, reveal=False)`: managing
  connections over HTTP for a connection's own page or the team's. The app's `may(principal,
  connection, "read" | "manage")` decides everything (nothing by default, admins included);
  `audit` records each change in its transaction. List, get, events, refused requests, retry, a
  secret of ours (returned once) or theirs, public key, rotate, retire, on/off. Showing a stored
  secret again is off unless `reveal=True` (audited), so an app can keep secrets from its own
  admins.
- Refused requests of a known connection are kept (`meydan_bridge_rejections`: status, reason,
  webhook id; no bodies; pruned after 30 days by `Bridge.run`), so the other side can see why
  while setting up. `Bridge.note_rejection`, `Bridge.prune`.
### Upgrading
- New table `meydan_bridge_rejections`: generate a migration.

## [0.41.0] - 2026-11-25
### Added
- `meydan.bridge.connections` (extra `bridge`): connections and their credentials in the
  database instead of config. A credential is a shared secret (`whsec`, `v1`) or their public key
  (`whpk`, `v2a`), **ours** (we generated it) or **theirs** (they gave it to us), valid from/until
  so old and new work together while rotating. `ensure`, `set_status`, `generate_secret`,
  `add_secret`, `add_public_key`, `rotate`, `retire`, `credentials`, `listing` (fingerprints, no
  values), `reveal`, `reseal`. `Bridge(..., keyring=)` reads them; `secrets=` (config) still
  works and wins for a name it has.
- Standard Webhooks `v2a` (ed25519, the spec's asymmetric scheme): `verify` accepts it with a
  connection's public keys and endpoint id; `new_keypair`, `sign_v2a`, `public_key`;
  `headers(..., signing_key=, endpoint_id=)`. Checked against the spec's own example.
- `meydan.vault.Keyring`: secrets sealed at rest with AES-256-GCM, bound to their row, keys by id
  from `MEYDAN_KEYRING` (`k2:<base64>,k1:<base64>`, first is current) so the key can rotate.
- `python -m meydan.bridge secret | keypair | send URL --type --data`: make credentials, or be the
  other side and send a signed event (secrets from the environment).
### Changed
- `Bridge(...)`: `secrets` is optional (keyword); `verify` takes `Credentials` (or, as before, a
  list of secrets). docs/bridges.md: a "Words" section; meydan names only the technical link.
### Upgrading
- New tables `meydan_connections`, `meydan_connection_credentials`: generate a migration.
- To keep credentials in the database: add the `bridge` extra, set `MEYDAN_KEYRING`, pass
  `keyring=` to `Bridge`, and move secrets from config with `add_secret` (origin theirs) or
  `generate_secret`.

## [0.40.0] - 2026-11-25
### Added
- `meydan.bridge`: events from outside systems (a stakeholder's software, a payment provider, a booking
  tool). A connection is a name and a shared secret; requests are signed with
  [Standard Webhooks](https://www.standardwebhooks.com/) (`webhook-id`, `webhook-timestamp`,
  `webhook-signature`, `v1` HMAC-SHA256; several secrets while one is rotated; ±5 minutes).
  `Bridge.receive` verifies and stores an event once per (connection, event id), before the
  answer; `Bridge.run`/`drain` hand it to the app's handler for (connection, type) in its own
  transaction (a savepoint: a failing handler writes nothing), retry with backoff, then `dead`
  with the reason; `PermanentError` from a handler: dead at once; no handler: `ignored`;
  `Bridge.retry` puts one back. `meydan.bridge.web.routes`: `POST /{connection}/webhooks`.
  Helpers for senders and tests: `new_secret`, `sign`, `headers`, `verify`. docs/bridges.md.
- `expect.complete(...)`: an expectation completed by an outside event that carries its token
  (a reference in a link), once, with the button answer's checks; `NotCompletedError(reason)`.
### Upgrading
- New table `meydan_bridge_events`: generate a migration (`alembic revision --autogenerate`).
- From before 0.37: `meydan.operator.WINDOWS` is gone (0.37 did not say so). A channel's reply
  window is `runtime.rules.of(channel).reply_window` (`meydan.rules.DEFAULT` unless you set
  rules).

## [0.39.0] - 2026-11-22
### Added
- `Outbound.recall`: what the model reads of one of our messages in later turns, instead of its
  text (`transcript` reads it). The outbox keeps the real message for the person and for those
  allowed to see the conversation. `text_message(..., recall=...)`, `template_message(...)`.
- `Outbound.fallback`: sent in a message's place when it cannot go: refused for good (a dead
  letter) or reported `failed` later by a receipt. Queued once; dropped once the message is
  delivered (or sent, on a channel without delivery receipts). `text_message`, `image_message`,
  `template_message` take it.
- docs/privacy.md: what the model reads, the four ways personal data reaches it, what is planned.
  docs/failures.md: "When a message cannot go".

## [0.38.0] - 2026-11-22
### Added
- A template's image header: `Outbound.template_message(..., media=key)`, a file kept in
  meydan.media. The sender uploads it like an image message (once per sending number) and WhatsApp
  gets it as the header's `id`; Telegram sends a photo with the template's text as its caption.
- Numbered template parameters: `**{"1": "Ada"}` for a template approved with {{1}}, {{2}}…; they
  go in order, without names (WhatsApp refuses names for a numbered template).
### Changed
- The outbox uploads the file of any message that carries one (`message.media`), not only images.

## [0.37.0] - 2026-11-22
### Added
- `meydan.channels.instagram`: direct messages to an Instagram professional account (Instagram
  API). `parse_messages` (text, quick-reply taps as kind `button`,
  attachments, replies; echoes, deletions and reactions skipped), `parse_statuses` (reads),
  `Instagram.send` (text, choices as quick replies, a location or a contact card as text;
  templates and images refused with the reason; a text over 1000 bytes goes as several messages,
  cut where a line ends). Unified Login by default (graph.facebook.com, a system user token);
  `host=INSTAGRAM_LOGIN` for the older setup. Addresses `ig:` (our account) and `igsid:`
  (a person, scoped to our account). docs/instagram.md.
- `meydan.rules`: `INSTAGRAM` (24-hour window, 1000 bytes, reads) and `text_bytes_max` for a
  channel that counts bytes.
- `ReplyStyle.max_bytes`: an agent's bubbles fit a channel that counts bytes; the model is told
  to say it shorter instead of the send failing.
- `meydan.channels.meta.verify_signature`: Meta's webhook signature, shared by WhatsApp and
  Instagram.
### Changed
- `meydan.operator` reads a channel's reply window from `meydan.rules` (`runtime.rules`); its own
  copy (`WINDOWS`, WhatsApp only) is gone, so a person on the team can't write into a closed
  Instagram window either.
- `reply_payload` lives in `meydan.channels.base`: a tap's payload is channel-neutral, and
  `expect` and `auth` no longer import from the WhatsApp adapter.
### Upgrading
- Nothing to migrate. `meydan.channels.whatsapp.reply_payload` and `.verify_signature` still
  import from the old place.

## [0.36.0] - 2026-11-20
### Added
- Tool feedback, the result half of the agent-computer interface (docs/tools.md):
  `meydan.agent.tool(fn, context, prepare=)` builds a Pydantic AI `Tool` and sends the return
  schema with it when a field of the returned type has a description (describing a field is
  asking for the model to read it); `undescribed_tool(fn)` and `assert_tool_described(*fns)` for
  tests: a tool with no docstring, parameters with no description, returned fields (nested
  models and lists included) with no description.
### Upgrading
- Nothing to migrate. `as_tool` is unchanged; use `tool` where you built `Tool(as_tool(...))`.

## [0.35.0] - 2026-11-20
### Added
- Observe: each `Line` of a conversation has its `kind` and its parts, as the person saw them:
  `image` (media key, alt, caption), `location`, `choices` (question, options, buttons or list),
  `contact`. A message from the person says whether they `tapped` an option and which line of
  ours it answers (`reply_to`). The parts are hidden with the text.
- `GET /observe/media/{key}` (`query.media`): a file we sent, to a person who sees a conversation
  that it went out in; reads of others' conversations are audited (`read:media`).
  `observe.web.routes(..., media_store=)`.
### Upgrading
- Nothing to migrate.
### Docs
- README rewritten in plain technical English (ASD-STE100 style: short sentences, one term per
  concept, no filler). Every module and its doc in one table, recipes as links. The version is
  in one place: the badge reads the latest tag. The engagement table moved to docs/observe.md,
  the admin service recipe to docs/getting-started.md.
- docs/reply.md: wrap an attachment declared with `.of()` in a class of your own, so the model
  sees its name (`Venue`) in the schema rather than a generated one (`LocationClub`).

## [0.34.0] - 2026-11-20
### Added
- `Location.of(...)`, `Image.of(...)`, `Contact.of(...)`: an attachment declared from a table,
  "find the row with this key, use these columns", without writing `resolve`. Columns,
  `"{column}"` templates or callables for each part; `where` (fixed filters), `visible(ctx,
  row)`; `field` (what the model writes, default the key column's name). One SELECT through the
  Session in `ctx`. Columns of another table fail when the class is made. Needs SQLAlchemy. See
  docs/reply.md#attachments-what-goes-after-the-bubbles.
### Upgrading
- Nothing to migrate.

## [0.33.0] - 2026-11-20
### Added
- Reply attachments: what goes after the bubbles (a map pin, a photo, a contact card, choices).
  `attachments: Attachments[...]` in a `Reply` subclass; primitives `Location`, `Image`,
  `Contact` (implement `resolve`, return `Place` / `ImageRef` / `Person`) and `Choices` (ready;
  the model writes it). The model names a thing, code finds the value. Types are told apart by a
  fixed `type`; `when` is a type's description in the schema. `reply.outbound(ctx)` sends the
  bubbles, then each attachment in the model's order; one that resolves to nothing or fails is
  left out and logged. A reply may be attachments alone; `ReplyStyle.max_attachments` (3).
  See docs/reply.md#attachments-what-goes-after-the-bubbles.
- `assert_described(ReplyClass)` / `undescribed(...)`: for your tests, every field and
  attachment type the model would read without a description.
### Changed
- `Reply.bubbles` may be empty when the reply carries attachments (the schema's `minItems` is 0
  then). A reply class without attachments of its own is unchanged and shows none to the model.
- `ReplyStyle.problems(bubbles, attachments=None)`.
### Upgrading
- Nothing to migrate. Fields your `Reply` subclass added for a pin or a photo can become
  attachment types.

## [0.32.0] - 2026-11-20
### Added
- `meydan.media`: files we send, kept once by their SHA-256 (`media.put`, `media.load`). Where the
  bytes live is the app's choice: `MediaStore`; the default `PostgresStore` keeps them in
  `<prefix>media_blobs` (bytea). `Runtime(media_store=)`. See docs/media.md.
- `Outbound.image_message(key, caption=, alt=)`: an image, as a person sends a photo. The sender
  uploads it from the sending number on WhatsApp (`WhatsAppCloud.upload`) and reuses the media id
  for 29 days (`<prefix>media_uploads`); Telegram gets the file with `sendPhoto`. A key with no
  file is a dead letter.
### Upgrading
- New tables `<prefix>media`, `<prefix>media_blobs`, `<prefix>media_uploads` (autogenerate sees
  them).

## [0.31.0] - 2026-11-19
### Added
- `Outbound.contact_message(name, phone, org=, title=)`: a contact card. WhatsApp: a `contacts`
  message whose phone carries its WhatsApp id ("Message" and "Save contact"); Telegram:
  `sendContact`. `text` keeps the name, title, organisation and number for transcripts.
### Upgrading
- Nothing to migrate.

## [0.30.0] - 2026-11-19
### Added
- `Outbound.choices_message(question, [Choice(id, title, description)], label=)`: a question with
  1-10 options to tap (`meydan.channels.Choice`). WhatsApp shows up to 3 short options as reply
  buttons and anything else as a list (`whatsapp.choice_style` says which, or raises
  `ValueError` when neither fits; such a message fails to send without retries). Telegram: one
  inline button per row. `text` keeps the question and the options for transcripts. See
  docs/reply.md#choices.
### Changed
- `whatsapp.reply_payload` also returns a list row's id (`list_reply`), not only a button's.
- Telegram: a button press's text is the pressed button's label (it was empty).
### Upgrading
- Nothing to migrate. Outbox rows written before keep loading (`choices` defaults to none).

## [0.29.0] - 2026-11-19
### Added
- `notify.Kind` / `notify.Example`: the kinds an app sends, each with an example;
  `notify.test` sends a kind's example to one subscriber's own devices.
- Routes: `GET /notify/kinds`, `POST /notify/test` (`notify:subscribe`), and
  `POST /notify/notifications` (`notify:send`) for another system of the organisation sending
  through the same pipe (declared kinds only, links inside the app).

## [0.28.0] - 2026-11-19
### Added
- `meydan.notify` (extra `notify`): notifications to the team's own devices over Web Push.
  `subscribe`/`unsubscribe`, `enqueue` (in the transaction where the thing happened; one row per
  device), `Pusher` (sends what is due; 404/410 forgets the device, 429/5xx/no answer waits and
  gives up after `ATTEMPTS`, 400/413 never), `Keys` (VAPID). The message is the Declarative Web
  Push shape. See `docs/notify.md`.
- `meydan.notify.web`: `GET /key`, `POST`/`DELETE /subscriptions` (scope `notify:subscribe`;
  the device is the person's, or whom a service acts for).
- `Runtime(on_receive=[...])`: observers told of every new message in its transaction (before
  interceptors), and `Routed.new_actor`: the message is how we met them.
### Upgrading
- New tables `<prefix>notify_subscriptions`, `<prefix>notifications`, `<prefix>notify_deliveries`
  (autogenerate sees them).

## [0.27.0] - 2026-11-18
### Fixed
- `operator`: a takeover now stops the agent's reply even when it lands while the agent is
  thinking: the reply's own transaction checks again, and the agent's replies queued and not yet
  sent are cancelled (outbox status `cancelled`).
- `operator`: messages that arrive while a conversation is taken over are no longer marked
  processed. They wait; what a person answered (`send`) is marked answered; the agent answers
  what is still unanswered once the conversation is handed back or the takeover ends. Health
  does not count them as stuck work.
- `operator.send` never shortens a takeover (one until handed back stays so).
### Added
- `operator.takeover(..., replace=)`: someone else's takeover is not overwritten unless asked
  (`AlreadyTakenError`; HTTP 409, `{"replace": true}` to take it).
- Routes: `GET /operator/conversations/{id}` (one row however far down the list) and
  `GET /operator/summary` (counts only, nothing read, nothing audited). Takeover and handback are
  audited (`operator:takeover`, `operator:handback`, with `on_behalf_of`); unknown conversations
  are 404, not a database error.
- Observe: `Line.code`: a one-time code, marked as such (never inferred from a missing text).
### Upgrading
- The outbox status check gains `cancelled`: replace the constraint in a migration
  (`ALTER TABLE <prefix>outbox DROP CONSTRAINT ...; ADD CONSTRAINT ... CHECK (status IN (...,
  'cancelled'))`); autogenerate does not see check constraints.

## [0.26.0] - 2026-11-18
### Added
- `meydan.operator` (and `meydan.operator.web`, extra `api`): a person on the team stepping into a
  conversation the agent is having. **takeover** (a person takes it over: the agent does not
  answer while it holds; its messages are still received and recorded), **handback** (they give it
  back), writing as yourself (`author="staff"`, through the same queue; WhatsApp's 24-hour window
  enforced), and read marks per reader. Routes under `/operator`; writes need `operator:write`;
  an app's own words about its people come in through `labels`. **handoff** (the agent hands a
  conversation to a person) is named, not built yet. See docs/operator.md.
- `meydan.auth.issue_service_key` / `revoke_service_key`: another application (a dashboard, a back
  end) calls the API as its own actor with exactly the scopes given; the key is shown once, kept
  as a hash. A service may say whom it acts for (`X-On-Behalf-Of`, an identifier in the calling
  app): `Principal.on_behalf_of`, recorded in the audit trail, never authority.
- The outbox records who wrote each message when it is queued (`author`: agent, staff, system;
  `author_actor_id` for staff). A turn id is no proof the agent wrote it.
- Observe: a thread line has an id, its author, and for ours its delivery (receipts win over the
  send status). The conversation list carries the last message either way, its direction, author
  and text, redacted and audited as the thread is.
- Templates keep what they say: the channel's list brings the body and the buttons' labels
  (WhatsApp: `components`). A sent template shows its body filled with that message's parameters;
  an authentication template (a one-time code) never shows any words.
### Upgrading
- Tables change: run your migrations (e.g. `alembic revision --autogenerate`). New: `outbox.author`
  (default `'system'`) and `outbox.author_actor_id`, `audit.on_behalf_of`, `templates.body` and
  `templates.buttons`, and two tables `operator_reads`, `operator_holds`. Past agent replies can be
  marked as the agent's: `UPDATE <prefix>outbox SET author = 'agent' WHERE turn_id IN (SELECT id
  FROM <prefix>turns)`.
- Template bodies fill in at the next template sync (startup).

## [0.25.0] - 2026-11-17
### Added
- `meydan.llm`: `vertex-openai:<publisher>/<model>[@location]`, a partner or open model on Vertex
  AI (Model as a Service: DeepSeek, Llama, Qwen, ...) through its OpenAI-compatible endpoint, e.g.
  `vertex-openai:deepseek-ai/deepseek-v4.1-flash-maas@global`. Google's default credentials (a
  service account on a VM, `gcloud auth application-default login` on a laptop): no API key; the
  token is refreshed before it ends. Same retries, timeouts and concurrency limits as the others.
  Needs `MEYDAN_LLM_GCP_PROJECT`. Measured: the endpoint wants `<publisher>/<model>`; a bare model
  name is refused (400), and meydan refuses it first.
### Upgrading
- Nothing to migrate.

## [0.24.1] - 2026-11-16
### Fixed
- `templates/instance`: the webhook stores what Meta sent in a thread (`asyncio.to_thread`), not on
  the event loop it shares with the runtime's reader, worker and sender. A slow commit held every
  conversation's turn and reply for as long as it took.
### Upgrading
- An app made from the template: move the `with runtime.engine.begin()` block of `receive` into a
  function and `await asyncio.to_thread(...)` it, as the template now does.

## [0.24.0] - 2026-11-16
### Added
- `handler(agent, said=)`: what the model reads of the person's messages, from the turn. Left out,
  it is their text, or a note that there was none, as before. An app that gets contact cards, media
  or locations says what they are (`[Contact card: Ece]`) instead of the model reading a name as a
  message. A first step of [#18](https://github.com/pehlivan-ai/meydan/issues/18).
### Changed
- `handler`: `now(turn)`, `said(turn)` and `messages(output, turn)` run off the event loop, like the
  history. They are the app's and may read its database; one slow query no longer holds every
  other conversation's turn. `run(turn, history, prompt=)` takes a prompt made beforehand.
### Upgrading
- Nothing to migrate. A hook that relied on running on the event loop (calling `asyncio` from
  inside it) must not: they now run in a thread.

## [0.23.0] - 2026-11-16
### Changed
- Postgres 16 and 17 are supported, not only 18: the oldest supported version is now 16. Ids are made by meydan (`meydan.ids.uuid7`: a time-ordered
  UUID, version 7, RFC 9562, monotonic within a process by a 12-bit counter, section 6.2 method
  1) instead of Postgres 18's `uuidv7()`, so `ORDER BY id` stays insertion order, a reply's
  bubbles included. CI runs every test on Postgres 16, 17 and 18. The template's first migration
  no longer asks the database for ids.
### Upgrading
- Nothing to migrate. On Postgres 18 the old `uuidv7()` default stays and does no harm; SQLAlchemy
  supplies the id. An app that inserts into meydan's tables with raw SQL supplies the id itself
  (`meydan.ids.uuid7()`).

## [0.22.0] - 2026-11-16
### Added
- `meydan.reply`: a reply as bubbles, for agents that talk to people on a messaging app. `Reply` is
  structured output (a list of bubbles the model writes) with `outbound()` for the turn's handler;
  `ReplyStyle` is its shape (1 to 3 bubbles, 600 characters each, no markdown a messaging app shows
  as typed, no bubble that ends with ':'), checked where the reply is made, so a reply out of shape
  goes back to the model with what was wrong. Every default can be changed or switched off in a
  subclass, and `ReplyStyle.problems` works on plain strings ([docs/reply.md](docs/reply.md)). Two
  instances each had their own before.
- `meydan.runtime.route_by(resolve, handlers, default=)`: a handler per kind of sender, chosen in
  code. `resolve(turn)` gives a key (a role, the number written to); the turn goes to that key's
  handler. The key is resolved on every turn, a sender with no key goes to `default`, and a failed
  lookup fails the turn instead of answering as a stranger. What stands behind a key is the app's:
  one agent, several, or another `route_by` ([docs/routing.md](docs/routing.md)).
- `Telegram(..., markup="whatsapp")`: text written in WhatsApp's marks (`*bold*`, `_italic_`,
  `~strike~`, code) is sent as Telegram HTML, so one text reads the same on both channels. Left
  out, text goes as it is, as before. Checked against the Bot API's HTML rules: `<`, `>` and `&`
  escaped, marks that would cross are not formatted.
- A runtime takes only its own channel's turns and sends only its own channel's replies
  (`Runtime.serves`, from the channel's `name`; `WhatsAppCloud` and `Telegram` have one). Two
  runtimes on one database, such as a test with a fake channel next to a bot, never take each
  other's work. A channel without a name takes every turn, as before, and says so in the log.
- `templates/instance`: tests run on their own database (the app's name with `_test`, made and
  migrated by `tests/conftest.py`) and never read `.env`; CI runs them. Before, they used the
  database you develop on, and an app built from the template saw a test take a turn a real
  person was waiting for.
- `meydan.eval` (extra `eval`): scenarios for an agent on Pydantic Evals, which runs the cases,
  repeats them and reports. meydan adds what only it knows: `talk(handler, says)` runs a
  conversation through the same handler the runtime uses, and counts what the model was told it
  got wrong and sent again (`SentBack`, a score); evaluators for what an agent did (`Called`,
  `NoCalls`, `Says`, `DoesNotSay`, `MaxBubbles`); `summary(report)`, a line per case for a
  terminal. Two apps had each written their own runner.
- `meydan.agent.handler(agent, ...)`: an agent as a turn handler, what three apps each wrote
  around their agent: history from the transcript, a time limit, the turn's model calls recorded,
  the reply's bubbles sent. What is true only now (`clock`, `now(turn)`) goes at the end of the
  new message, never into the instructions, so the provider's prompt cache keeps the conversation
  (measured: 384 cached tokens on a turn's first call with the time in the instructions, about
  1,536 with it at the end); `NOW_NOTE` tells the model about that block. `handler.run(turn,
  history)` runs it without a database, for tests and evals.
- `meydan.agent.handler(agent, ...)`: an agent as a turn handler, what every app wrote around its
  agent (three apps, three copies): history from the transcript, a time limit, the turn's model
  calls recorded, the reply's bubbles sent. What is true only now (`clock`, `now(turn)`) goes at
  the end of the new message, never into the instructions, so the provider's prompt cache keeps
  the conversation (measured: 384 tokens read from the cache with the time in the instructions,
  about 1,536 with it at the end). `NOW_NOTE` tells the model what that block is.
  `handler.run(turn, history)` runs it without the database, for tests and evals.
- `meydan.rules`: what each channel allows (the WhatsApp reply window, message and button
  sizes, receipts, how "seen" leans), kept in one file, `meydan/rules.py`, each rule with its
  source. meydan's parts read it instead of keeping their own copies (the Telegram button limit,
  the engagement scale's seen bias). An app builds its own with only what it changes
  (`DEFAULT.but(whatsapp={...})`); there is no global setting.
- `Clock.calendar(days, start=)`: a calendar can start on another day than today, e.g. this
  week's Monday, for agents asked about days that already passed this week.
- Telegram: a second reader of the same bot (409) is waited out quietly after a restart, when
  the old long poll is still open, and named plainly in the log when it stays ("run one reader
  per bot"), instead of a stack trace every three seconds.
- `Runtime.health()`: whether due work is being done, read from the tables: the oldest message
  waiting for its turn and the oldest reply waiting to be sent (turns put off on purpose do not
  count), and replies given up in the last hour. The template's `/health` answers 503 when work
  is stuck, so the deploy's health check rolls back or restarts.
- `templates/instance`: a test leaves no work behind (a message waiting, a reply unsent), so the
  next test's app never answers it.
- `meydan.runtime.failures`: a failed turn is put off, tried again or given up by what failed
  (`transient`, `retry`, `human`, `permanent`), read from Pydantic AI's errors or an app's own
  (`TransientError`, `NeedsHumanError`, `PermanentError`). A provider that is down puts the turn
  off and it is answered when the provider is back, within the channel's reply window; credits
  that ran out stop it at once. `on_delay(turn, failure)` is called the first time a turn is put
  off; `on_failure(turn, failure)` when it is given up. Before, a turn was tried three times in a
  row and then dropped, whatever failed ([docs/failures.md](docs/failures.md)).
### Upgrading
- One new column: `meydan_inbox.retry_at` (nullable). Generate a migration
  (`alembic revision --autogenerate`).
- `on_failure`'s second argument is now a `Failure` (its `error` is the exception it used to be),
  and it is called only when a turn is given up. Only `retry` failures count toward
  `max_turn_attempts`.
- A channel's `name` decides which turns a runtime takes; a fake channel in your tests needs one.
- `templates/instance` has the migration for `retry_at`; its meydan pin moves to this release with it.

## [0.21.0] - 2026-11-13
### Added
- `meydan.booking`: the first **primitive**, an optional part an app takes only if it needs it (`meydan[booking]`).
  Appointments: tables for staff, services, shifts, bookings (no two bookings of one member overlap: an exclusion
  constraint, needs `btree_gist`), closures, a waiting list and a ledger of filled gaps; `core` holds, confirms,
  cancels, finds free gaps and offers a freed time to who waits; `policy.OfferPolicy` says when and how such an
  offer may be made (lead time, reply window, quiet hours, a cap per person). It knows nothing about channels or
  agents. Promoted from the lab after a pilot used it; tested against Postgres ([docs/booking.md](docs/booking.md)).
- README: "What you can build today": what an app can do with these parts, how to build one, and what a pilot had
  to build itself.
### Upgrading
- Nothing to migrate. An app that does not import `meydan.booking` is unaffected.

## [0.20.0] - 2026-11-13
### Added
- `meydan.agent`: the Pydantic AI adapter. `as_tool(fn, context)` exposes a `meydan.tools`
  tool to an agent (the person comes from the context, a `ToolError` becomes a result the
  model can explain); `history(lines)` turns a transcript into the messages a model is given
  before a turn. Both were in an instance until a second one needed them.
### Upgrading
- Nothing to migrate.

## [0.19.0] - 2026-11-13
### Added
- `templates/instance` is a small working app: webhook, app factory with the runtime loops,
  settings, Alembic with the first migration, `python -m app.migrate` as a rollback-safe deploy
  step, a `Dockerfile`, tests, and `try.py`, which talks to the app through a fake channel.
- Docs: `docs/getting-started.md` (for app developers and for work on meydan) and
  `docs/bring-up.md` (the accounts, keys and addresses an app on WhatsApp needs, in order).
### Changed
- `templates/instance`: the compose stack has a `migrate` step the app waits for;
  `deploy/deploy.sh` pins it to the release's image and skips it on rollback.
- meydan's own `pytest` collects only `tests/` (the template's tests run in a copy of it).
### Upgrading
- Nothing to migrate. An instance made from the older template keeps working; to take the
  migration step, copy `app/migrate.py`, the `migrate` service and the `pin` function.

## [0.18.0] - 2026-11-13
### Added
- `meydan.channels.telegram`: Telegram as a second channel. `Telegram([tokens], render=)` sends
  text, locations and template messages (rendered by the app into text and inline buttons);
  `parse_messages` turns updates into `Inbound`, a button press in the same shape as WhatsApp's;
  `poll` reads a bot by long polling and moves on only once a batch is stored
  ([docs/telegram.md](docs/telegram.md)). Tested against a fake Bot API, and text, buttons and presses against Telegram.
### Upgrading
- Nothing to migrate. An app that does not use Telegram is unaffected.

## [0.17.0] - 2026-11-06
### Added
- `Auth(received=...)`: an option for the sign-in by a code the person sends themselves
  (`POST/GET /sign-in`). Default `True`: both ways in, as before. An app that wants only sent codes
  (`/sign-in/code`, `/sign-in/verify`) can set it to `False`.
### Upgrading
- Nothing to do.

## [0.16.0] - 2026-11-05
### Added
- `Outbound.location_message(lat, lng, place=, address=)`: a map pin (WhatsApp `type: location`).
  Its `text` holds the place and address, so transcripts show what was sent. Coordinates outside
  WGS 84 raise `ValueError`.
### Upgrading
- Nothing to migrate: the outbox stores messages as JSON, and older payloads still load.

## [0.15.0] - 2026-11-05
### Added
- Sign in by a code we send ([docs/auth.md](docs/auth.md)): `start_code_sign_in` (same answer
  whether or not a code goes out; 3 sends per address per 15 minutes), `send_code` (an
  authentication template where the person talks to us, `ref="signin:<id>"`), `verify_code`
  (6 digits, 5 tries, salted per browser), `reject`. Routes `POST /auth/sign-in/code` and
  `POST /auth/sign-in/verify` when `Auth(parse_address=, send_code=)` are given.
- `sign_in_interceptor(on_reject=, rejected_reply=)`: WhatsApp's "I didn't request a code" button
  cancels the sign-in it answers.
- `Outbound.code_message` / `Outbound.otp`: authentication templates (WhatsApp: the code in the
  body and the copy-code button). The outbox blanks the code once sent (or dead).
### Changed
- Codes sent to the chat confirm only "received" sign-ins (a code we sent is typed in the browser).
### Upgrading
- `meydan_sign_ins`: new columns `method` (default "received"), `attempts`, `rejected_at` and an
  index on (identity_id, created_at): generate a migration in your app.

## [0.14.0] - 2026-11-03
### Added
- Endpoints ([docs/endpoints.md](docs/endpoints.md)): our own numbers and email addresses with
  their latest state (`meydan.runtime.endpoints`: `record`, `sync`, `endpoints`, `get`), read as
  checks (`ok` / `warn` / `fail`) whose worst is the endpoint's health.
- `WhatsAppCloud` number management: `list_numbers`, `number`, `add_number`, `request_code`,
  `verify_code`, `register`, `profile`, `set_profile` (errors as `GraphError`, never the token);
  `whatsapp.number_events(payload)`: accounts whose numbers changed, to sync.
- `meydan.channels.email.dns_health`: MX, SPF, DKIM, DMARC and DMARC reports of an address's
  domain (extra `meydan[email]`, dnspython).
- `python -m meydan.cli`: `numbers list|add|request-code|verify|register|profile|copy-profile`,
  `email check`.
- `observe.query.endpoints` and `GET /observe/endpoints` (visibility item `operations`).
### Upgrading
- New table `meydan_endpoints`: generate a migration in your app.

## [0.13.0] - 2026-11-03
### Added
- Expect and ask ([docs/expect.md](docs/expect.md)): a stored expectation that an incoming
  answer completes once (`pending -> answered | expired | cancelled | undeliverable`).
  `expect(...)` records it (token hashed, `key` + `on_pending`: refuse / resend / allow);
  `ask(...)` sends a template to an address (`plan_contact`) with buttons carrying the token and
  `ref="expect:<id>"` (followed by `interactions` and the engagement scale).
- `Expectations(tables, {kind: Handler})`: `Runtime(expect=...)` matches answers before other
  interceptors (token, the asking message, the address's owner, in time, a valid option; one
  answer) and sweeps overdue ones every `RuntimeConfig.expect_sweep_s` (`Handler.on_close`).
- README: the invite recipe is now `ask` + a handler (half the code).
### Upgrading
- New table `meydan_expectations` (+ two partial indexes): generate a migration in your app.

## [0.12.1] - 2026-11-03
### Changed
- `meydan.runtime.core` (760 lines) split by responsibility, behaviour unchanged: `types`
  (channel, turn, interceptor, config), `inbound` (receive, interceptors, receipts,
  `replied_to`), `outbound` (enqueue, sender, `backoff`), `worker` (seen, turns), `conversation`
  (`Said`, `transcript`). `Runtime` is the one face over them; every name importable before still
  is (`meydan.runtime`, `meydan.runtime.core`). The test suite passes unchanged.

## [0.12.0] - 2026-11-03
### Added
- Engagement: one ordinal scale for every message we send, on every channel
  (`observe.engagement`): 0 none, 1 delivered, 2 seen, 3 answered; `engagement(..., within=)`
  derives the level from kept times at any horizon (nothing stored). Undeliverable messages are
  off the scale. `SEEN_BIAS` says how a channel's "seen" leans (WhatsApp `under`, email `over`).
- `interactions(...)` covers any message, not only templates: by `conversation_id` or
  `turn_id` too, with `engagement`, `answered_at`, `answer` (explicit: it points at the
  message; implicit: they wrote before our next message), `undeliverable`, `seen_bias`, and a
  `within` horizon.
- README: the engagement table (levels per channel).
### Upgrading
- No table changes.

## [0.11.0] - 2026-11-02
### Added
- Following a message we sent ([docs/observe.md](docs/observe.md)):
  - `Outbound.ref`: the app's own key for what a message is about (e.g. `invite:<id>`), kept on
    the outbox row (`text_message(..., ref=)`, `template_message(..., ref=)`).
  - Receipt times on the outbox: `delivered_at` and `read_at`, from the first receipt that
    showed them, in any order (a read counts as a delivery).
  - `Inbound.reply_to`: the id of our message an answer points at (WhatsApp `context.id`,
    parsed by `parse_messages`), stored on the inbox row; `replied_to(conn, tables, message)`
    returns the outbox row and `ref` it answers (`Replied`).
  - Read model `observe.query.interactions(...)` by `ref`, `ref_prefix` or `template`: status,
    times and answers, with visibility rules (button titles always, free text only with
    `message_text`, audited).
### Upgrading
- New columns: `meydan_inbox.reply_to`, `meydan_outbox.ref`, `delivered_at`, `read_at`, and two
  partial indexes. Generate a migration in your app (all nullable: the previous version keeps
  working against the new tables).

## [0.10.0] - 2026-11-02
### Added
- `identity.plan_contact(...)` for contacts we start (invites, reminders to new numbers): settles
  nothing; an unknown address stays unowned, with a conversation of its own, until the channel
  shows whose it is. Returns `Planned(conversation_id, identity_id, actor_id | None, ...)`.
- Receipts say who received a message: `StatusUpdate.recipient` (WhatsApp `recipient_id` +
  `recipient_user_id`), and `runtime.receive` corroborates them (`identity.corroborate`): an
  unowned phone joins the person already known by that BSUID. A receipt creates nobody and merges
  nobody (two owners: `proposed`). `parse_statuses(payload, portfolio=...)` scopes BSUIDs.
- `shared_contacts(message)` for contact cards someone sends (`SharedContact`, `SharedPhone`
  with `.address` when WhatsApp vouches for the number); the message text carries names only.
- `identity.find(...)`: an address's identity without creating one.
- Conversation lists show the name we gave an address nobody owns yet.
### Changed
- The invite pattern in the README uses `plan_contact` and checks the address's owner on the
  press, not the actor stored at sending.
### Upgrading
- No table changes. Pass `portfolio=` to `parse_statuses` if you pass it to `parse_messages`.
- If you started contacts with `route(...)`, switch to `plan_contact(...)` so an unknown number
  doesn't become a new person before they answer.

## [0.9.0] - 2026-10-30
### Added
- Templates: meydan keeps each template's state from the channel (review, pauses, category,
  quality) and the sender checks it: approved or unknown is sent; waiting (PENDING, PAUSED, ...) is
  held out of the conversation's line and sent once the template is sendable again; rejected or
  disabled is given up with the reason ([docs/templates.md](docs/templates.md)).
- `parse_template_updates(payload)` for the three WhatsApp template webhooks; `runtime.receive(...,
  template_updates)`; `WhatsAppCloud.list_templates(account)` and `templates.sync(...)` for a sync
  at startup; read model `observe.query.templates` and `GET /observe/templates`.
### Changed
- `Outbound.template_message(template, language, /, ...)`: the first two arguments are positional,
  so a template parameter may be called `name`.
### Upgrading
- New table `meydan_templates`, and the outbox status `held`: generate a migration in your app
  (the outbox status CHECK constraint changes; autogenerate may not see that, so add it by hand).

## [0.8.0] - 2026-10-29
### Added
- Template buttons that answer back: quick-reply buttons carry a payload you choose when sending
  (`Outbound.template_message(..., buttons=("accept:…", "decline:…"))`), and
  `reply_payload(message)` reads it from the press, so an invite or a confirmation can be matched
  to the person who answered.

## [0.7.0] - 2026-10-29
### Added
- Visibility: what a signed-in person sees (message text, addresses, agent details, costs,
  everyone's conversations or only their own), chosen in one place: `Visibility.need_to_know()`
  (the default) or `Visibility.trusted(scope)` for a small team, then per item. The read models
  apply it inside their queries ([docs/visibility.md](docs/visibility.md)).
### Changed
- Read models and `observe.web.routes(auth, visibility)` take a `visibility`; money now needs the
  `costs` item everywhere (overview, conversations, turns), and phone numbers can be shown in full
  to people with `addresses`.

## [0.6.1] - 2026-10-29
### Fixed
- If OpenFGA lost its data, `Access.start()` creates a new store and rebuilds every open
  assignment from your grants; restarting closes the old client.

## [0.6.0] - 2026-10-29
### Added
- Access: who may do what, on what, with OpenFGA (Apache-2.0) as the engine. Roles live in your
  model file, assignments are rows in your database mirrored to OpenFGA through an outbox, and
  relations already in your data are passed with each question instead of being copied
  ([docs/access.md](docs/access.md)).

## [0.5.0] - 2026-10-29
### Added
- Sign-in by sending a short code from an address meydan already knows (no passwords, no
  templates); sessions and scopes are deny-by-default and stored only as hashes
  ([docs/auth.md](docs/auth.md)).
- Read models (overview, conversations, transcripts with each turn's timeline, costs, problems)
  with an HTTP surface; others' message text is redacted unless allowed, and such reads are audited.
- Interceptors: messages handled before the agent (e.g. sign-in codes).

## [0.4.0] - 2026-10-29
### Added
- Observe: every turn leaves a record (timing, status, tokens and what it cost, exact where the
  provider reports it), written with the reply; one line in your agent reports model usage
  ([docs/observe.md](docs/observe.md)).

## [0.3.1] - 2026-10-28
### Added
- Presence: "seen" about a second after a message arrives, then "typing…" when the reply starts,
  refreshed while a slow reply is still being made; one setting (`presence="human" | "instant" |
  "quiet"` or numbers), and a measurable timeline per turn ([docs/presence.md](docs/presence.md)).

## [0.3.0] - 2026-10-27
### Added
- Who is who: people, agents and organizations are **actors**; their addresses (phone numbers,
  WhatsApp business-scoped user ids, email later) are **identities**, linked only on evidence
  through append-only **claims** ([docs/identity.md](docs/identity.md)).
- A conversation has its own id, so it survives a person hiding or sharing their number; replies
  are one **turn** of one or more messages; `transcript()` reads a conversation on one clock.
### Upgrading
- The tables change: backfill old rows with `meydan.runtime.identity.route` (one rule for old and
  new messages).

## [0.2.1] - 2026-10-27
### Fixed
- If the "typing…" indicator fails, the reply still goes out; errors that retrying can't fix (a
  wrong token, a malformed request) are marked permanent right away.

## [0.2.0] - 2026-10-27
### Added
- The channel and the runtime: meydan holds real WhatsApp conversations, and you only write what
  the agent says back, `reply(turn)`.

## [0.1.0] - 2026-10-27
### Added
- `meydan.llm` (models from spec strings, fallbacks, one retry layer), `meydan.clock`,
  `meydan.tools`, and the instance template (Compose, CI/CD, digest deploy with rollback).

[0.9.0]: https://github.com/pehlivan-ai/meydan/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/pehlivan-ai/meydan/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/pehlivan-ai/meydan/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/pehlivan-ai/meydan/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/pehlivan-ai/meydan/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/pehlivan-ai/meydan/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/pehlivan-ai/meydan/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/pehlivan-ai/meydan/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/pehlivan-ai/meydan/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/pehlivan-ai/meydan/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/pehlivan-ai/meydan/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/pehlivan-ai/meydan/releases/tag/v0.1.0
