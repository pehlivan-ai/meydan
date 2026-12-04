# Live (`meydan.live`)

Available since v0.71.0 (extras: `runtime` to listen, `api` for the HTTP edge). **Status:
experimental.**

Something changed, and everyone watching it hears at once: an order is ready, the queue moved,
a place opened, a price moved, a payment came in. `meydan.live` carries those moments from where
they happen to the people and screens watching them. A change is published in the transaction
that made it, and every process that serves watchers hears it from Postgres, with no other server
to run. Each watcher gets only what it subscribed to and may see.

```
 any process of the app                   each process that serves watchers          browsers, screens,
 ──────────────────────                   ─────────────────────────────────          other services
 with engine.begin() as conn:             Hub: one listening connection
     ... the change, version + 1 ...       │ each event to the subscriptions
     live.publish(conn, "order.status",    │ it matches (name, key, allow)
         {"status": "ready"},              ├─► subscription ──► GET /orders/stream     (SSE)
         key=ref, version=v)          ──►  ├─► subscription ──► GET /watch/{link}      (SSE)
 commit ──► pg_notify (only if it commits) └─► subscription ──► your own code
 live.publish_now(engine, ...)  (truth from outside: a loop reading a source)
```

## The idea

Your database is the record. Everything a person sees (a page, a screen, the chat) is derived
from it. Live extends that derivation to the person's device: the first state comes from a read,
and every change after it comes as an event (Kleppmann, *Designing Data-Intensive Applications*,
ch. 12–13). Three rules follow from that:

1. **An event states a value, with a version.** "Order A1 is ready, version 7", not "one more
   ready order". A watcher that sees an event twice, or after a snapshot that already had it,
   ends up the same. Keeping only the newest per thing (`latest`) loses nothing. The version is
   the thing's own, raised in the same UPDATE (a counter column, or a time in microseconds).
2. **Live is for timeliness, never integrity.** An event reaches the watchers connected when it
   commits, at most once. A watcher that may have missed one hears `reset` and reads again, so
   a missed event costs a moment of staleness, never a wrong state. What must happen whatever
   goes wrong is a row, [a bus](bus.md) subscriber or a message, never only a live event. Counts
   and sums come from the state, never from counting events.
3. **Events are published, not captured.** `publish` names an event and gives it a shape of its
   own, in the transaction (an outbox). Your tables stay yours to change. The event names and
   their data are the contract your pages read.

## What it promises

| | |
|---|---|
| A change is heard only if it committed | `publish` writes `pg_notify` in the caller's transaction |
| Watchers hear events in the order they committed | one Postgres queue, read by one connection per process |
| One slow watcher never holds up another, and no commit waits for one | each subscription has its own buffer; behind, it is reset, never waited for |
| A watcher never silently misses something | too far behind, or the connection dropped and came back: `reset` |
| Nothing is lost between reading the state and watching | subscribing returns only once the hub listens; the watcher holds events while it loads |
| A watcher sees only what it may | `allow`, per event; the HTTP edge requires it on every stream |

There is no replay: nothing is kept, and `Last-Event-ID` is not read. A watcher that missed
events reads the state again.

## The watcher's contract

```
subscribe → "ready" → load the state, holding events that arrive meanwhile
          → apply the held events newer than what was loaded → apply each event newer than what you have
"reset"   → load again, the same way
```

Hold events while loading. A change that commits after your read but arrives before the read
returns would otherwise be applied and then overwritten by the older state. A change already in
the state arrives too, and its version says it is not newer.

In a browser (no library needed):

```js
function watch(url, load, apply) {
  let state = null, held = [], loading = false;
  const versions = new Map();                              // key -> version you have
  const newer = (e) => e.version == null || e.version > (versions.get(e.key) ?? -1);
  const use = (e) => { if (newer(e)) { versions.set(e.key, e.version ?? -1); apply(state, e); } };

  async function reload() {
    loading = true; held = [];
    state = await load();                                   // your read: { ..., versions: {key: v} }
    versions.clear();
    for (const [k, v] of Object.entries(state.versions ?? {})) versions.set(k, v);
    held.forEach(use); held = []; loading = false;
  }
  const source = new EventSource(url);                      // the session cookie goes with it
  source.addEventListener("ready", reload);
  source.addEventListener("reset", reload);
  return { source, on(name) {
    source.addEventListener(name, (m) => {
      const e = { name, ...JSON.parse(m.data) };            // { key, version, data }
      loading ? held.push(e) : use(e);
    });
  } };
}
```

## Publishing

```python
from meydan import live

with engine.begin() as conn:  # where it happened
    v = conn.scalar(
        update(orders)
        .where(orders.c.id == ref)
        .values(status="ready", version=orders.c.version + 1)
        .returning(orders.c.version)
    )
    live.publish(conn, "order.status", {"status": "ready"}, key=ref, version=v)

live.publish_now(engine, "price.changed", {"value": "2987.40"}, key="XAU", version=seq)
```

- **name**: lowercase words joined by dots (`order.status`, `queue.moved`). A subscription to
  `order` hears `order` and everything under it. `ready` and `reset` are meydan's own.
- **key**: the thing it is about (an order, a queue, a symbol). One line, up to 200 characters.
- **version**: a whole number, 0 or more, that grows with each change of that thing. Optional,
  but without it a watcher can't tell an old event from a new one.
- **data**: a JSON object. UUIDs, decimals and times travel as text. Anything else raises.
- **Small**: the whole event must be shorter than 8000 bytes (Postgres's limit for a
  notification). Above it `publish` raises with what to do instead: send ids and a status,
  and let the watcher read the rest through routes that check and audit what they show (the
  claim check pattern).
- **`publish_now` is for truth that lives outside your database** (a loop reading a price
  source). After a write of your own, publish in that write's transaction. Two writers that
  write and then publish separately can be heard in the opposite order, and a watcher would
  stay on the older value (a dual write).

## Watching from code

```python
from meydan.live import Hub, RESET

async with Hub.of(engine).subscribe("order", key=ref) as sub:
    state = load()
    async for event in sub:
        if event.name == RESET:
            state = load()
        elif event.version > state.version:
            state = state.with_(event)
```

`Hub.of(engine)` is the process's hub for that database. It starts listening on the first
subscription and keeps listening. A dropped connection is retried with backoff (up to 30 s),
and the connection is checked every 30 s when idle. Once the hub listens again, every
subscription gets `reset`. If the database doesn't answer within 10 s (`connect_timeout_s`),
subscribing raises `LiveUnavailableError`. `await hub.close()` stops it (an app's shutdown).

| `subscribe(...)` | |
|---|---|
| `names` | a name or several; each hears itself and what is under it |
| `key=` | one thing only |
| `allow=` | `(event) -> bool`, run for each event. A rule that raises hides the event (logged, counted). It runs in the event loop, so it must be quick and must not touch the database |
| `latest=True` | while the watcher is behind, keep only the newest version per thing: a board of prices shows current values, not every tick |
| `buffer=` | how far behind a watcher may fall before `reset` (256) |

`hub.stats()` says whether the hub is listening, for how many watchers, and how many events,
resets, failed rules, reconnects and undecodable notifications it has seen. Put it in your
health check: a page that keeps resetting is a watcher too slow, or a connection that keeps
dropping.

## Watching from a browser (`meydan.live.web`)

FastAPI's own Server-Sent Events (0.135+) handle the wire: a keep-alive comment every 15 s, no
caching, no buffering in proxies, and the stream stops when the browser leaves. `live.web.events`
adds the hub, `ready` and `reset`:

```python
from typing import Annotated
from fastapi import Depends
from fastapi.sse import EventSourceResponse
from meydan.live import web


@router.get("/orders/stream", response_class=EventSourceResponse)
async def orders(person: Annotated[Principal, Depends(auth.signed_in)]):
    mine = lambda e: e.data.get("owner") == str(person.actor_id)
    async for e in web.events(engine, "order", allow=mine):
        yield e
```

Give every stream route `dependencies=[Depends(web.available)]`: operations can then turn streams
off with `MEYDAN_LIVE=off` and a restart, no deploy (below).

Each event arrives under its own name, as `{"key", "version", "data"}`, with its id. **Who may
watch is said on every stream.** `allow=` is required: a rule, or `web.anyone` for what is
public on purpose (a screen in a shop, a score board). Checks that need the database (is this
person on the team, does this order exist) go in the route's dependencies, before the stream
starts.

### A page in a browser: what keeps it light

`meydan.visual` has this ready for any app (the `visual/` folder at the repository root, no build step, plain ES modules):
`client/live.js` follows a stream as below (one per browser, none in a hidden tab, reading once
when there is no stream) and `client/presence.js` keeps who is at a place and says where the tab
is, only when it changes. The snippet below shows what they do.

A stream is a request that stays open. Three habits keep pages fast however many are open:

- **One stream per browser, not per tab.** The tab that holds a lock opens the stream and passes
  each event to the other tabs. When it closes, the browser hands the lock to the next tab, which
  opens the stream and reads again on its `ready`.
- **No stream in a hidden tab.** Close it when the tab is hidden, open it again when it is seen.
  The new `ready` reads the state again, and that read is one someone made: they came back.
- **Read once when there is no stream.** An EventSource that gets anything but 200 (a 401 after
  the session ended, a 503 while live is off) stops. Read once and offer "refresh".

```js
// One stream per browser (Web Locks + BroadcastChannel), none while hidden.
function follow(url, names, onEvent) {          // onEvent({ name, key, version, data } | "ready" | "reset")
  const bc = new BroadcastChannel(url);
  bc.onmessage = (m) => onEvent(m.data);         // what the leader heard
  let source = null, release = null, waiting = null;
  const open = () => {
    if (source || waiting) return;
    waiting = new AbortController();               // a hidden tab stops waiting for the lock
    navigator.locks.request(url, { signal: waiting.signal }, () => new Promise((done) => {
      waiting = null; release = done;              // the lock is held until done()
      source = new EventSource(url);
      const pass = (e) => { onEvent(e); bc.postMessage(e); };
      source.addEventListener("ready", () => pass("ready"));
      source.addEventListener("reset", () => pass("reset"));
      for (const n of names) source.addEventListener(n, (m) => pass({ name: n, ...JSON.parse(m.data) }));
      source.onerror = () => { if (source.readyState === EventSource.CLOSED) close(); };
    })).catch(() => {});                           // aborted while waiting
  };
  const close = () => {
    waiting?.abort(); waiting = null;
    source?.close(); source = null; release?.(); release = null;
  };
  document.addEventListener("visibilitychange", () => (document.hidden ? close() : open()));
  if (!document.hidden) open();
}
```

A tab that isn't the leader still needs its own state: it reads on load, and on each `ready` or
`reset` the leader passes on.

### Links: watching one thing without a session

A person who opens a link from a message (their order, their place in a queue) has no session.
`Links` signs what the link may watch and until when, with the app's secret (the valet key
pattern). Nothing is stored.

```python
links = live.Links(os.environ["LIVE_LINK_SECRET"])  # 32+ bytes: secrets.token_urlsafe(32)
url = f"https://example.com/track/{links.token('order', ref, timedelta(hours=6))}"


@router.get("/watch/{token}", response_class=EventSourceResponse)
async def watch(link: Annotated[live.Link, Depends(web.link(links))]):  # 404 if not valid
    async for e in web.events(engine, link.name, key=link.key, allow=web.anyone):
        yield e
```

A link opens events only. The page reads the data behind them through routes that check the link
again. A link can't be taken back one by one: keep it short-lived, and rotate the secret to end
them all (`Links(new, previous=[old])` opens the old ones until you drop the old secret).

## Presence: who is here

Who is at a thing now, and what they are doing there: the team on a conversation, two people on
one order, a class's students on a board. A **place** is a name and a key, like an event's
(`"order", ref`); the app names its places. A **member** is someone there: who, their name (the
server's, never the browser's), their connection, their small state (`{"doing": "editing"}`,
at most 1 KB) and since when.

```python
from meydan.live import Presence, web

presence = Presence.of(engine)  # one per process and database


@router.get(
    "/orders/{ref}/stream",
    response_class=EventSourceResponse,
    dependencies=[Depends(web.available)],
)
async def watch(person: signed_in, ref: str):
    async for e in web.events(
        engine,
        ["order", "presence.order"],
        key=ref,
        allow=staff_only,
        presence=presence,
        who=str(person.actor_id),
        name=person_name,
    ):
        yield e  # ready {connection, you, present}, then order.* and presence.order.*


@router.post("/orders/{ref}/presence", status_code=204)
async def here(person: signed_in, ref: str, body: Here):  # Here: connection, state
    await presence.set(body.connection, str(person.actor_id), "order", ref, body.state)
```

| The browser | |
|---|---|
| `ready` | `connection` (pass it to your presence route), `you` (leave yourself out), `present` (who is at the places you watch, now) |
| on a change only | enters a place, its state changes (started typing), leaves: POST it. Never on a timer |
| `presence.<place>.join` / `update` / `leave` | someone came, changed, went |

How it stays right:

- **Tied to the stream.** When a stream ends, its member leaves every place after a grace (15 s):
  a dropped connection or a new leader tab doesn't make them blink out. Saying "left" is at once.
- **Every process knows.** Each keeps a replica of everyone's presence from the events. Processes,
  not browsers, say they are alive; a connection nobody vouches for within `ttl_s` (120 s, a
  process that died) leaves. A process that starts, or missed events, asks the others to say
  their members again.
- **Nobody speaks for another.** A connection is bound to who opened it (`PermissionError`), and
  the name comes from the server.
- **Ephemeral.** Nothing is stored: who looked at what, and when, is the audit's job.
- `presence.at(place, key)`: who is there now, for code (send a nudge only if nobody's looking).

## What you can build with it

The moments between people and a business that are worth seeing as they happen. A message
carries what must arrive ("your order is ready"). A live page shows everything in between,
without a message for each step.

| | Published | Watched by |
|---|---|---|
| A queue (a barber, a clinic, a service desk) | `queue.moved` per queue | each person's link shows their place; a screen at the desk |
| Preparing an order (a café, a tailor, a repair) | `order.status` per order | the customer's link; the workshop's screen |
| A place opening (a court, a chair, a class, a cancelled booking) | `slot.opened` | an availability board; the waiting list's code |
| A live event (a tournament, a class starting, results) | `match.score`, `class.started` | a public page (`anyone`); the organizer |
| Live prices and stock (a jeweller, an exchange office, a daily menu) | `price.changed` (`latest=True`) | a screen in the shop; a public page |
| A payment at the counter | `payment.paid` | the till's screen; the payer's page |
| Gathering a group (four players, a shared order) | `party.changed` | the group's link |
| The owner's phone | counts that changed | a dashboard |
| A long job (an import, a bulk send, a simulation) | `job.progress` | whoever started it |

Two patterns cover most of them. The first is **a message with a live link**: the conversation
carries the moments that matter, and the link shows the rest. The second is **a screen in the
shop**: any browser on a cheap display, a public stream, no sign-in.

Data you redistribute from someone else (market prices, say) may need their license. That is
between your app and its source.

### Streaming one answer

To stream a single response (a reply as it is written, a job's progress to the person who started
it), you don't need a hub: yield from your route with FastAPI's `EventSourceResponse`. The hub is
for changes that happen elsewhere, in another request or another process.

## The parts, and where meydan grows

| Part | Pattern | Grows here when an app needs it |
|---|---|---|
| `events.Event` | an event states a value and its version | typed events per name (a data contract) |
| `publish` | an outbox: published in the transaction, not captured from tables | |
| `transport.Transport`, `PostgresTransport` | port and adapter for how events travel | history to recover from instead of `reset`; storage for large events |
| `fanout.Selector`, `allow` | selective consumer, message filter | selectors on content |
| `fanout.Fifo`, `fanout.Latest` | slow consumers: buffer, then drop with a notice; compaction | other policies |
| `fanout.Fanout`, `hub.Hub` | one listener per process, fan-out inside it | |
| `links.Links` | valet key | revocable links (a row) |
| `web` | an edge adapter (SSE) | WebSocket, push, a channel message |
| `Hub.stats()` | trust, but verify | health and metrics |
| `presence.Presence` | presence tracked by connection, replicated by processes (Phoenix Presence) | claims (soft locks: "Ada is answering"), signals (cursors), a replica in Postgres for many processes |

`Fanout` and its buffers are pure (no I/O). Test your own rules against them without a database,
or drive a `Hub` with a transport of your own.

## Operations

- **Proxies**: Caddy's `reverse_proxy` flushes `text/event-stream` at once, and since 2.11.7 its
  `encode` (compression) streams it too; on an older Caddy, keep `encode` off stream routes
  (it held events back to fill its buffer). nginx honours the
  `X-Accel-Buffering: no` that FastAPI sets. Keep idle timeouts above 15 s (the keep-alive).
  `ready` is sent first, so a stream that never shows `ready` is being held by something between.
- **HTTP/2**: over HTTP/1.1, browsers allow only 6 connections per host, across all tabs, open
  streams included ("won't fix" in Chrome and Firefox). Serve over HTTP/2 (any TLS proxy does),
  and keep one stream per browser anyway: something between (a VPN, a corporate proxy) can bring
  a browser back to HTTP/1.1. If your proxy offers HTTP/3, open UDP 443 too, or turn it off
  (Caddy: `servers { protocols h1 h2 }`): a browser told about HTTP/3 it can't reach loses time.
- **Turning it off**: `MEYDAN_LIVE=off` and a restart make every route that depends on
  `web.available` answer 503. Browsers stop retrying and pages read once, as before live.
- **Restarts and deploys**: an open stream keeps a request running, so a server waits for it on
  shutdown. Give uvicorn `--timeout-graceful-shutdown 5`: streams end, and browsers come back to
  the new process. They wait a random 2-6 s (`retry`), so they don't arrive all at once. Caddy's
  `stream_close_delay` does the same for its own config reloads.
- **Connections**: one Postgres connection per process that serves watchers, however many
  watchers it has. Publishing uses the caller's connection.
- **Load**: at commit, Postgres takes a lock to keep notifications in commit order, which
  serializes transactions that notify. That is fine for changes people watch (a few per second);
  it is not a pipe for thousands of writes a second.
- **Databases**: notifications stay in their database, so a simulation's database never
  reaches production watchers.

## Why this shape

- **Postgres, not another server.** Every meydan app already has it, the notification is part of
  the transaction, and Rails' Action Cable has run the same design (one `LISTEN` per process,
  fan-out inside it) for years. When one technology does what you need, use it: building for a
  scale you don't have is premature (DDIA ch. 13).
- **Hints and a snapshot, not a log.** A log read by position skips transactions that commit
  late, or stalls every reader while a long one is open, and a meydan turn keeps one open while
  the model thinks (see [the bus](bus.md#why-this-shape)). Versions plus "read again" give a
  watcher the right state without keeping a log (Thialfi, Google, SOSP 2011; Centrifugo's
  document sync).
- **A rule on every stream.** A live route without one is refused, so a public stream is always
  a choice someone made (Laravel's channel authorization, Phoenix's `join`).

## Not here yet

Subscriptions that tell a person on their channel when
something happens (a stored subscription joined with events), waking the bus at once instead of
polling, and recovering missed events from history. Each will be its own release.
