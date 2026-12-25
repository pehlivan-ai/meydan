# Wake (`meydan.wake`)

Available since v0.107.0 (extra: `runtime`). **Status: experimental.** The runtime and the bus use
it by themselves: there is nothing to turn on, and no migration.

The loops that answer, send and handle facts sleep until there is work. They used to ask the
database twice a second. Now what writes the work also wakes them, in the same transaction.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/wake-dark.svg">
  <img alt="Work and a wake-up are written in one transaction. The worker sleeps until the wake-up, until something comes due, until the connection is back, or for 30 seconds, and takes the work from the table itself." src="assets/readme/wake-light.svg">
</picture>

## Efficiency gains

Idle for a minute, with a team review and a watch on who waits (test data, one laptop,
Postgres 18):

| | Queries a second | Processor cores (the app) |
|---|---|---|
| 1 app, before | 14.7 | 0.020 |
| 1 app, now | 0.6 | 0.003 |
| 20 apps, before | 286 | 0.28 |
| 20 apps, now | 12 | 0.017 |

## The idea

**The wake-up is pushed, the work is pulled.** A wake-up only says "look". The work stays in its
table, and the worker takes it from there when it is free. So a wake-up that is lost loses
nothing, one too many costs a look, and a worker that is busy or down finds the work when it is
back.

A worker sleeps until the first of these:

| | When | Why |
|---|---|---|
| wake | something was written | Postgres `NOTIFY`, sent only if the writer's transaction commits |
| due | the next thing that waits comes due | a hold ends, a retry, a follow-up, a takeover runs out: nobody writes anything then |
| back | the connection to Postgres is back | what was said meanwhile is gone, so it looks once |
| fallback | `fallback_s` (30 s) passed | for a wake-up nobody sent. It should find nothing, and what it finds is logged |

**Due, but held by someone else.** A worker skips what another transaction has locked (`FOR UPDATE
SKIP LOCKED`), and letting go of a lock wakes nobody. So work that is due and could not be taken is
looked at again after half a second.

**Hearing is proved, not assumed.** Behind a connection pooler in transaction mode, `LISTEN`
succeeds and nothing ever arrives. So a process sends itself a ping through the app's own
connections, and counts as hearing once it comes back. Until then, and whenever it stops, the
loops look every `poll_s` (0.5 s), as they did before, and the log says so.

## In your app

Nothing changes when you write through meydan. If your code writes to meydan's tables itself (a
row in the outbox), wake the runtime in that transaction:

```python
from meydan.wake import wake

with engine.begin() as conn:
    conn.execute(insert(tables.outbox).values(...))
    wake(conn, "runtime")  # heard once this commits
```

Forgotten, it is found within `fallback_s`, and the log says `found work nobody told it about`.

The same for a table of your own:

```python
from meydan.wake import Waker, wake, work

with engine.begin() as conn:  # where the work is written
    conn.execute(insert(jobs).values(...))
    wake(conn, "jobs")


async def step() -> int:  # do what is due; how much was done (0: sleep)
    ...


waker = Waker(engine)
await asyncio.gather(
    waker.run(stop),
    work(waker.bell("jobs", hears=("wake.jobs",)), step, stop),
)
```

If your work can wait for a time, pass `next_due`: in how many seconds the next one comes due.
Wake also when only that time changes.

## Settings

`RuntimeConfig(fallback_s=30, poll_s=0.5)`, and the same on `Bus`. `poll_s` counts only while
wake-ups can't be heard.

## Meydan App platforms

A Meydan App platform runs many Meydan Apps for many communities, on machines with a known number
of processor cores. meydan supports that on purpose, and a single app pays nothing for it: there
is no platform mode and nothing to turn on. An app that nobody writes to should cost its
neighbours next to nothing.

- One connection per process and database listens, however many loops there are.
- Slow looks are spread (up to a fifth earlier), so apps that start together don't look together.
- A wake-up is heard in its own database only. Give each app its own database: apps that share
  one, even with other table names, wake each other for nothing.
- `NOTIFY` takes one lock for the whole Postgres server when a transaction commits. That is far
  above what conversations need, and one more reason to measure before many busy apps share a
  server.

What wake does not do: share a machine fairly between apps that are busy at once, or give back an
idle app's memory. Today those belong to the platform.

## Shorter stops

Python now and then stops the whole process to look for garbage, and goes through every object in
it. Most are the app's code and libraries, there until the end. When the first runtime starts, they
are left out of that (`RuntimeConfig.gc_freeze`, on). An app with 260,000 objects loaded: the longest
stop went from 128 ms to 8 ms.

The runtime logs the stops each hour (logger `meydan.runtime`; a warning from 100 ms). To compare
in your own app first, run it with `gc_freeze=False` for a day. Start the runtime when the app is
built: what is loaded later is not left out.

## Shapes borrowed

With thanks: [River](https://riverqueue.com), [Graphile Worker](https://worker.graphile.org) and
[Procrastinate](https://procrastinate.readthedocs.io) (a notification with a poll behind it),
[DBOS](https://dbos.dev/blog/postgres-listen-notify-scalability) (the notification is a ping, the
table is the truth), [Kubernetes controllers](https://github.com/kubernetes/sample-controller/blob/master/docs/controller-client-go.md)
(list, then watch; act on the state, not on the event),
[Enterprise Integration Patterns](https://www.enterpriseintegrationpatterns.com/patterns/messaging/EventDrivenConsumer.html)
(event-driven consumer) and the [transactional outbox](https://microservices.io/patterns/data/transactional-outbox.html).
