# Conversations (`meydan.conversations`)

Available since v0.72.0 (extra `api` for the routes). **Status: experimental.**

Everything a console needs to show a team its conversations, and to act in them, as it happens.
meydan gives the data, the actions and the live events. The app gives the screen: a console
of its own, a dashboard in another application, a page on the owner's phone. An app's console
is then only its UI. Each part below exists already: pick the ones your screen shows.

## Setting it up

Nothing new to mount: the parts live on the routes an admin service already has. The stream is
on observe, and presence is on the operator. Upgrading adds no prefix for your proxy to route.

```python
app.include_router(auth.routes(), prefix="/auth")
app.include_router(observe_routes(auth, visibility), prefix="/observe")
app.include_router(operator_routes(auth, runtime, visibility=visibility), prefix="/operator")
```

Upgrading from 0.71 adds one column, `conversations.version`. Generate your migration as usual.
The column has a constant default, so on Postgres 11+ adding it is instant.

An app may serve only some of the operator's parts and keep the rest its own way:
`operator_routes(auth, runtime, serve={"desk", "takeover", "handback", "read", "messages",
"presence"})`. The parts are `list`, `row`, `summary`, `desk`, `presence`, `read`, `takeover`,
`handback` and `messages`. A name that isn't one of them raises.

## How the list stays fast

A conversation keeps the time of its last message, `last_message_at`. It is written in the same
transaction as the message, so it is never late. The list takes its newest rows from the
conversations alone, then looks into the messages of only those rows.

| You want to | Use | Why |
|---|---|---|
| show the newest conversations | `query.conversations`, or order by `last_message_at` | no message is read to put them in order |
| store a message with code of your own | `changed(conn, t, id, MESSAGE, data, message_at=stored_at)` | without `message_at` the conversation does not move up |
| show a number for each conversation in the list | count only for the rows on the screen | the cost stays that of one page |
| report on past months | a table of your own with one row for each day | a finished day does not change; it is counted once |

A materialized view does not fit a live list: it shows the past until it is refreshed, and each
refresh reads everything again.

## The parts

| Your screen needs | Part | Scope |
|---|---|---|
| the list, newest first, with the last message | `GET /observe/conversations` | signed in; everyone's needs `conversations:read:all` |
| the list with this reader's unread count, the takeover badge and your labels | `GET /operator/conversations` | `ops`, `conversations:read:all` |
| one thread: messages, attachments, ticks, turns | `GET /observe/conversations/{id}` | text needs `messages:read` (audited) |
| the compose box: may I write, is the reply window open (until when), who has it, who on the team wrote here | `GET /operator/conversations/{id}/desk` | `ops`, `conversations:read:all` |
| mark it read for this reader (the person writing then sees "seen") | `POST /operator/conversations/{id}/read` | same |
| take it over (the agent stays quiet), hand it back | `POST /operator/conversations/{id}/takeover`, `/handback` | + `operator:write` |
| write as yourself (audited: `operator:send`); with `seen`, stopped if someone answered after what you saw (two replies to one question) | `POST /operator/conversations/{id}/messages` | + `operator:write` |
| everything above, live | `GET /observe/stream` | signed in (filtered, below) |
| who on the team is looking or writing (say it: `{connection, doing}`, on change only) | `POST /operator/conversations/{id}/presence` | `ops`, `conversations:read:all` |
| what each person may see (text, addresses, costs, agent details) | [visibility](visibility.md) | applied inside every part |
| the team's phones when the tab is closed | [meydan.notify](notify.md) | |

The read models, the operator and visibility each have their own page: [observe](observe.md),
[operator](operator.md), [visibility](visibility.md). Live events follow
[meydan.live](live.md)'s contract.

## Events

Each event's key is the conversation's id. Its version is the conversation's own (raised with
every change), and each snapshot above carries the version it was read at (`version` on a row and
on a thread). Events carry ids and statuses, never text or addresses: what a screen then reads goes
through the routes that check and audit it.

| Event | Data | What a screen does |
|---|---|---|
| `conversation.message` | `message` (`in:<id>` / `out:<id>`, the thread's line id), `direction`, `author`, `status`, `turn` | read the thread again (or that line), move the conversation to the top |
| `conversation.status` | `message` (`out:<id>`), `status`: pending, held, sent, delivered, read, failed, dead, cancelled, superseded | change that line's tick in place: nothing to read |
| `conversation.turn` | `turn`, `status`: replied, failed, gave_up, superseded | stop showing "thinking" |
| `conversation.thinking` | `turn` | show "thinking" (no version: a turn's end always comes as `turn`) |
| `conversation.takeover` | `taken_by`, `until`, `handoff` (the agent handed it off: which one) | show who has it; the compose box reads `desk` again |
| `conversation.handback` | | the agent has it again |
| `conversation.read` | `reader` | that reader's unread count is 0 |
| `presence.conversation.join` / `update` / `leave` | `who`, `name` (the server's), `connection`, `state: {doing}` (viewing, writing), `since` | who on the team is here and what they do ([presence](live.md#presence-who-is-here)); only the team hears it |

Who hears what on `/observe/stream`:
- **A reader who sees every conversation** (`conversations:read:all`) hears every event.
  `turn` and `thinking` reach them only if they also see agent details.
- **Anyone else** hears `message` and `status` for their own conversations. Those are the ones
  they take part in when the stream starts.

## A console, in steps

```
open the stream                      → "ready"
read the list (and the open thread)  → keep each conversation's version
for each event:
    version not newer than yours     → skip it (the snapshot already had it)
    status                           → change the tick
    message                          → read that thread again; bump the conversation in the list
    takeover / handback / read       → change the row; read desk again if that thread is open
    thinking                         → show it for a while
    presence.conversation.*          → who else is here (leave out `you`), "X is writing"
"reset"                              → read the list and the open thread again
opening a thread                     → POST presence {connection, doing: viewing}
typing / stopped typing              → {doing: writing} / {doing: viewing} (only when it changes)
leaving it                           → {doing: left}; a closed tab leaves with its stream
```

Hold events that arrive while you read, then apply the ones newer than what you read
([meydan.live](live.md#the-watchers-contract) has the snippet).

**One stream per browser, none in a hidden tab, read once without one.** See
[a page in a browser](live.md#a-page-in-a-browser-what-keeps-it-light): many open tabs each
holding a stream make every other request wait on HTTP/1.1.

**Keep what is being typed.** A screen that redraws a thread on an event must carry over the
compose box's text and focus, or a reply being written is lost when the person writes again.

**Polling.** Reading the thread again on `message` is one audited read per new message, and that
is what happened: someone looked. A timer would audit reads nobody made, so don't poll.

## Another application's dashboard

A dashboard in another application reads the same routes with a service key, for one of its
users (`X-On-Behalf-Of`, recorded in the audit). Its server can hold the stream with the key in
the `Authorization` header and pass events to its own pages. A browser's `EventSource` can't send
that header, so the key stays on the server.

```python
async with httpx.AsyncClient(
    headers={"Authorization": f"Bearer {key}", "X-On-Behalf-Of": f"crm:user/{uid}"}
) as http:
    async with http.stream("GET", f"{base}/observe/stream") as r:
        async for line in r.aiter_lines():
            ...
```

## Guarantees

Each is a test in `tests/test_conversations.py`.

- An exchange is heard in the order it happened: the message in, "thinking", the reply queued,
  the turn, then sent, delivered and read. Each change has a newer version, and the snapshot
  says the version of the last change.
- A takeover cancels the agent's unsent reply and is heard. So are the handback and a read
  mark, and a handback of something not taken over is not.
- A message that arrives while the agent thinks does not wait for the turn: no change is
  published from the turn's transaction until its commit, so nothing holds the conversation's
  row while the model thinks.
- Events carry no text.

## Not here yet

A UI (each app has its own; a headless client or components may come later), conversation merges
as events.
