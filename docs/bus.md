# The bus: domain events and their subscribers

Available since v0.47.0 as `meydan.events`; `meydan.bus` since v0.56.0 (extra `runtime`). The
old name imports with a DeprecationWarning until 0.57.0, when `meydan.events` becomes organized
events (an occasion with organizers, participation and a program).

## What it is, in event-driven terms
"Event-driven" names four different patterns (Fowler, 2017): event notification, event-carried
state transfer, event sourcing and CQRS. The bus is the first: **event notification of domain
events**, inside one app and across its processes:

- a **transactional outbox**: `emit` writes the event in the caller's transaction;
- a **durable publish-subscribe channel**: one delivery row per subscriber, so none misses one
  and none waits for another;
- a **polling relay**: each subscriber claims its rows (`FOR UPDATE SKIP LOCKED`), commits, then
  handles;
- **at-least-once delivery** with idempotency keys, retries with backoff and a dead letter.

It is not event sourcing (state isn't rebuilt from it), not event-carried state transfer (events
carry ids, not copies of data) and not a broker between services. Events from outside systems
(partners' webhooks) are integration events: `meydan.bridge` takes them in, with its own inbox.
What a live [integration](integrations.md#when-more-than-one-part-cares) accepts becomes a domain
event here, once it was checked at the door.
It is cross-cutting infrastructure (like `meydan.vault` or `meydan.clock`), not a part of the
conversation runtime: pay, party, the bridge's management and the operator use it too. The
runtime hosts its loop (`Runtime.bus`) and its tables live in the runtime's set for now.

Something happened (a message arrived, a photo was kept, a payment came in) and several parts of
the app care, each in its own way and at its own pace: mark it seen, notify the team, tell a
partner. `meydan.bus` is the one place for that: a fact is written once, where it happened, and
every subscriber that wants it gets its own copy to handle, retried until it is done.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/bus-dark.svg">
  <img alt="Someone writes, your app does something, or another system says that something happened there. Each is written once on the bus. The subscribers that asked for it hear of it and decide what follows: pick the moment to answer, reach out first, bring in a person, teach the ads who came, or anything else." src="assets/readme/bus-light.svg">
</picture>

```python
from meydan.bus import Bus, Later, PermanentError, Subscriber, emit


async def tell_the_team(event):  # at least once: make it idempotent
    ...  # return None (done) or Later(seconds); raise to retry


bus = Bus(engine, tables, [Subscriber("team", ("message.ingested",), tell_the_team)])
await bus.run(stop)  # the runtime runs its own (Runtime.bus)

with engine.begin() as conn:  # where it happened, in that transaction
    emit(conn, tables, "payment.paid", key=ref, data={"amount": 1500})
```

With the runtime, pass your subscribers to it: `Runtime(..., subscribers=[...])`; its loop runs
them with its own (`Runtime.run`), and `await runtime.bus_once()` runs one pass in tests.

## What it promises

| Promise | How |
|---|---|
| A fact exists only if the change it belongs to committed | `emit` writes in the caller's transaction |
| Every matching subscriber gets it, once each | one delivery row per subscription, `UNIQUE (subscriber, event_id)`, written in that same statement |
| A late commit is never skipped, a long transaction never stalls anyone | there is no shared log read by position: each subscriber claims its own rows by state |
| One slow or failing subscriber never holds up another | separate rows, separate claims |
| Nothing is lost when a handler fails or a process dies | failures retried with backoff (15 s + 2^n, up to an hour, +10% jitter), dead after `max_attempts` with the reason; a claim whose lease ran out is taken back |
| A handler never runs inside a held transaction | the claim commits first; the handler runs after |
| The same fact twice is one fact | `key`: one fact per `(kind, key)` |
| A fact emitted in one process reaches a subscriber in another | subscriptions are rows (`register`, at start and before the first message the runtime receives) |

Delivery is **at least once**: a handler may see a fact again (it acted, then crashed before its
finish was recorded). Make handlers idempotent; `event.delivery_id` is a key for what they do
outside.

## A handler's outcomes

| It | The delivery |
|---|---|
| returns `None` | `done` |
| returns `Later(seconds)` | back to `pending` then, the attempt not counted (not yet: a row a turn holds, a time not reached) |
| raises `PermanentError(reason)` | `dead` now, with the reason |
| raises anything else | `pending` after `backoff(attempts)`, the error kept; `dead` after `max_attempts` |
| runs past `lease_s` | cut off (a timeout: retried); a process that died mid-handler leaves a claim that `rescue` takes back |

`bus.retry(conn, tables, delivery_id)` puts a dead one back; `bus.unsubscribe(conn, tables,
name)` removes a subscriber you no longer run (its deliveries go with it). `Bus.backlog()` and
`Runtime.health()` (`events_s`, `events_dead`) say whether work is waiting.

## Options

`Subscriber(name, kinds, handle, channel=None, delay_s=0, max_attempts=8, lease_s=120)`:
`channel` takes that channel's facts and channel-less ones; `delay_s` holds each delivery until the
fact's time plus that (the runtime's "seen" is a second after arrival). The loop sleeps until
a fact is written or comes due ([wake](wake.md)). `Bus(..., poll_s=0.5, fallback_s=30, batch=20,
keep_done=7 days, keep_dead=30 days, keep_events=30 days)`: finished deliveries and old facts are
pruned hourly, in batches.

## The runtime's own subscribers (meydan.runtime.ingest)

```
receive ─► inbox row ─┬─ text: ingested now ──────────────────────────► message.ingested
                      └─ a photo: message.received ─► Ingest (download, keep) ─► message.ingested
message.ingested ─► Seen: read_after_s after arrival, the channel's read receipt (each message);
                   not while a person has the conversation (meydan.operator takeover)
conversation.read ─► StaffSeen: someone on the team opened it (operator.mark_read): what is still
                   unread is marked seen. A fact emitted by the ops process, handled by the app's
worker: a turn waits for its messages to be ingested (at most ingest_wait_s, then goes without)
```

"Seen" follows what is in the system, not a timer: a photo is marked seen once it is kept, and a
refused read receipt is recorded and tried again. Neither subscriber ever waits on a message a turn
holds (the turn's transaction is open while the model thinks): they skip it.

## Why this shape

- **Copies, not a shared log read by position.** A log read by `position > last` skips a
  transaction that commits late (a sequence number is taken before commit). The usual fix, reading
  only below the oldest open transaction (`pg_snapshot_xmin`), stalls every reader while any
  transaction is open, and a meydan turn keeps one open while the model thinks. Snapshot diffs (PgQ)
  avoid both but need a ticker. A copy per subscriber, claimed by state, has neither problem.
- **Shapes borrowed**: the claim, commit, handle cycle and the dead letter kept in place (Oban,
  River); the time as a key column of the claim index and the attempt fence on finish (pg-boss);
  emitting inside the caller's transaction (River); copies per subscriber (pg-boss,
  `meydan.notify`).

## Not here yet

Strict order per key, and moving meydan's own queues (bridge events, notify, the access outbox,
expectation sweeps) onto it: each will be its own release.
