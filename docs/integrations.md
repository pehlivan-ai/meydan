# Integrations: a Meydan App and an external system

Status: **experimental** (extras `bridge`, `api`). `meydan.integrations`, on top of
[bridges](bridges.md): the same tables, the same worker, the same sealed keys.

A business often has a system of its own already: an enrolment desk, an order book, a calendar. It
stays the record of what it owns. The Meydan App is where people are talked to. An integration
connects the two **once**; after that a developer adds what they say to each other, one small
definition at a time, without touching the connection.

Two sides, always by these names: the **Meydan App** and the **external system**.

## What keeps it safe

| What if… | |
|---|---|
| someone else sends messages in its name? | Every request is signed (ed25519, Standard Webhooks `v2a`) with a key that never leaves the external system. The Meydan App keeps only the public half, so nothing there can be used to sign |
| a request is caught and sent again, or changed? | The signature covers the body, the time and the place. After 5 minutes it is worth nothing, and a message's `id` is handled once |
| the invitation link gets out? | It is good once, for 24 hours. If someone else used it, the real system can't connect, and you see it: `cancel` and invite again |
| it asks for more than it should? | Only what was allowed passes, both ways, checked on every message |
| it is set up wrong? | It starts on trial: everything is checked, and no handler that reaches people runs until you say `go_live` |
| you want out? | Either side cancels, at any time, and nothing passes after it |
| people's data? | The external system sends only what is asked for. Refusals never repeat a value. What finished messages said is emptied after 30 days |
| something is down? | Messages are kept until handled or read, in order. Each says how long it is worth anything (`lives`), so nothing stale goes out |

**What it does not do.** It can't tell a system that was broken into from the real one: whoever holds
its key speaks for it, within what you allowed, until you cancel. It doesn't check that what the
system says is true. Serve it over HTTPS: the signature proves who wrote, it doesn't hide the words.

## The three primitives

Everything the two sides say is one of three. Either side may say any of them.

| | It means | Comes back | Changes something? |
|---|---|---|---|
| **event** | this happened | nothing | the one who hears decides |
| **query** | what is true now? | the answer | no |
| **request** | please do this | done, or a refusal | yes, at the side that was asked |

Which one? If the other side can't say no, it is an event. If asking twice does no harm and
changes nothing, it is a query. If the other side may refuse, it is a request.

### What people build with them

**Not a complete list.** meydan knows none of these: they are examples to start from, and your own
protocol names its own messages. Many production uses turn out to be one of the three, or a few
of them in a row.

| Use | external system → Meydan App | Meydan App → external system |
|---|---|---|
| Enrolment, membership | event `enrolled`, `ended` | query `still_true` before writing to someone |
| Appointments, lessons | event `moved`, `cancelled` | query `free_hours`; request `book`, `cancel` |
| Orders, delivery | event `shipped`, `delivered` | query `where_is_it`; request `return` |
| Payments | event `paid`, `overdue` | query `what_is_owed`; request `payment_link` |
| Stock, prices | event `back_in_stock` | query `how_many_left`, `price` |
| Reaching people | request `reach` (may be refused) | event `delivered`, `replied`, `not_sent` |
| New people | query `do_you_know` | event `someone_asked`; request `open_record` |
| Handing over to staff | event `staff_replied` | request `take_over` |

Some shapes that come back often:

- **Say little, ask late.** An event carries an id and what is needed now. Before acting on it later,
  ask whether it is still true (event, then query).
- **Do, then tell.** A request answers "accepted"; what became of it comes later as an event.
- **Ask, then do.** Look (`free_hours`), let the person choose, then `book`. Between the two the
  hour may go: `book` must be able to say no.

What does not fit: files and media (send an id or a link), streams, copying a whole table, and
anything both sides must commit at the same moment.

## In a Meydan App

```python
from pydantic import BaseModel

from meydan.bridge import Bridge
from meydan.integrations import Integrations, Protocol, RefusedError
from meydan.integrations.web import routes as integration_routes
from meydan.vault import Keyring


class Hour(BaseModel):
    at: str


class Hours(BaseModel):
    free: list[str]


class Moved(BaseModel):
    lesson: str
    to: str


# 1. The language: a name and version, two roles, and the messages.
lessons = Protocol("lessons/1", roles=("school", "assistant"))
moved = lessons.event("moved", by="school", data=Moved, about="A lesson has a new hour")
free = lessons.query("free", by="assistant", answer=Hours, about="Which hours are open?")

# 2. The meaning, in this Meydan App.
bridge = Bridge(engine, tables, handlers={}, keyring=Keyring.from_env())
integrations = Integrations(bridge, plays={lessons: "assistant"})


@integrations.on(moved)
def tell(conn, msg):  # msg.data is a Moved, msg.integration the system's name
    integrations.send(conn, msg.integration, free)  # goes if this transaction commits


@integrations.on_answer(free)
def offer(conn, msg): ...  # msg.data is an Hours, msg.re the question's id


# 3. The door, and the worker (in the app's lifespan).
app.include_router(integration_routes(integrations, url="https://app.example/link"), prefix="/link")
asyncio.create_task(bridge.run())

# 4. Connect one: hand its developer https://app.example/link/invite/<code>
code = integrations.invite(conn, "acme", allow=[lessons])
```

An event is handled by the worker and tried again when it fails. A query or a request is answered
at once, in one transaction: `return` the answer, or `raise RefusedError("why")`.

A new use is a new message in the protocol and a handler. An integration that was given the whole
protocol (`allow=[lessons]`) may say it at once; one that was given single messages needs
`integrations.allow(conn, "acme", [...])`. Nobody connects again. A change that breaks the other side is a new version
(`lessons/2`), and both may be spoken for a while.

### When more than one part cares

An event has one handler. Whoever else cares hears of it on the [bus](bus.md): each event a live
integration accepts is a fact there, named by its `type`. So "someone enrolled" can welcome them,
and be an [outcome](outcomes.md) the ads learn from, and neither knows of the other.

```
                          ┌─► its handler (`on`), or its touchpoint
 external system ─► event ┤
                          └─► the bus: "school/1.enrolled" ─► outcomes ─► marketing
                                                          └─► the app's own subscribers
```

```python
@outcomes.on(enrolled.wire)
def joined(fact, conn):
    msg = integrations.message(conn, fact.subject_id)  # None once it was forgotten
    if msg:
        yield Conversion("app.enrolled", BUSINESS, about=whose(conn, msg.data.phone), at=msg.at)
```

- The fact carries the integration's name and which message it is, never what it says: that may be
  about people, and is emptied where it is kept.
- `msg.at` is when it happened; the fact's own time is when it was accepted.
- On trial nothing is announced.
- A message sent again is announced once. One that was accepted stays announced: its handler
  failing, or a later `cancel`, does not take it back.

Which one? What the event is for: its handler. What should also happen, and must not hold that up:
the bus.

### Try it before there is a system

`meydan.integrations.client` is the external system's side in Python. In a test, no server:

```python
with TestClient(app) as http:
    system = Client.pair("/link", code, http=http)
    system.say(moved, Moved(lesson="l1", to="17:00"))
    bridge.drain()
    [question] = system.read()
    system.answer(question, Hours(free=["17:00"]))
```

## Touchpoints: when the news is a message to someone

Often an event means one thing: write to this person. That is a [touchpoint](touchpoints.md), and it
is written in one place, the Meydan App. No protocol, no handler:

```python
from meydan.integrations.touchpoints import TouchpointNews, When

news = TouchpointNews(
    points,  # the app's Touchpoints
    {
        "welcome": When("enrolled", sending=True),
        "welcome_family": When("enrolled"),  # says more: it goes when more was given
    },
    protocol="school/1",
    roles=("records", "secretary"),
    language="en",
    deliver=deliver,  # (conn, phone, message): from which of the app's endpoints, at which hours
)
integrations = Integrations(bridge, plays={news.protocol: "secretary"})
news.join(integrations)
```

```
  a touchpoint   words, blanks, template, When(event)
       │ from it follow
       ├─ what the external system is asked to say, with which fields   GET /protocols
       ├─ the check on what arrives
       ├─ which one goes: the one that uses the most of what was given
       ├─ whether it can go: integration live · `sending` on · its template approved
       └─ what is told back: event `outcome`; query `touchpoints`, for a screen
```

Who writes code, and when:

| Change | Meydan App | External system |
|---|---|---|
| The words of a touchpoint | the touchpoint | nothing |
| A new touchpoint about something already said | the touchpoint | nothing |
| A field nobody asked for before | the touchpoint | nothing, if it already offers it |
| Something the system never said before | the touchpoint | one place: where it becomes true |

So the external system writes each event **once, with all it knows**, and sends the types and fields
`/protocols` lists at that time. What nobody asks for never leaves it.

A touchpoint with buttons, a picture or a link that changes needs more than an event can carry: send
it from a handler of the app's own. An event's touchpoints are checked when the app starts: if it
isn't clear which one would go, the app doesn't start.

## In the external system

Nothing of meydan is needed there, and any language will do. The invitation link is a page written
from the protocol: the steps, how to sign, each message with its schema. Give it to the developer,
or to the coding agent that works in that system.

The external system **makes every call**. It needs no public address and no open port. A question
from the Meydan App reaches it at once, because its read may wait for one (`"wait": 25`).

## Connecting, step by step

```
invite(name, allow)        a link, good once, for 24 hours
      │  the system makes a key pair and answers with the public key
      ▼
on trial                   everything is checked and recorded; no handler runs
      │  go_live(name)     (on_trial handlers do, to show what an answer looks like)
      ▼
live ──── allow(name, …)   more or less may pass
      │  cancel(name)      either side, at any time; nothing passes after it
      ▼
ended                      a new invitation starts again, and it comes back as it was
```

## Its state and its health

One row per integration in the Meydan App's own database (`meydan_connections`).
`integrations.health()` gives each one's state (`trial`, `live`, `off`, `ended`), when its system
was last heard, how much waits at each side, what was given up on and refused in the last day, and
`ok` with `why`. It is read from the messages themselves, so it can't disagree with them.

Show it to people; **don't make the app's own health check depend on it**: an external system that is
down is no reason to restart the Meydan App.

## Limits

- One integration's messages are handled one after another. Right for a business's own system; not
  measured under heavy load.
- `send` holds the integration until your transaction commits: keep that transaction short.
- A lost answer to `/pair` needs a new invitation with `replaces=True`.
- Calling an external system at an address of its own is the app's code for now
  (`connections.value`, [bridges](bridges.md)).

## When not to use it

- The other side already sends signed webhooks in its own format, and that is all you need: a
  [bridge](bridges.md).
- An agent's own tool that calls a public API: a tool.
