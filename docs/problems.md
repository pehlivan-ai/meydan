# Problems: what went wrong, and who knows

Available since v0.82.0 (`meydan.problems`).

Purpose: what an agent reads of a conversation and the conversation that took place should not
drift apart, and closing that belongs in one shared piece of the framework, not in each app.
Things go wrong in many places (a channel doesn't deliver a message, a payment is declined after
the turn, an app's own rule says no); each is a problem with a name, written down, and the app
decides who knows. meydan uses it for its own problems; an app uses the same piece for its own.

## A problem and an error

A problem is what happened, named and written down. An error is how code says it in the moment.
Not every problem is raised (a channel reports a message failed long after the turn), and not
every exception is a problem (one caught and handled where it happens). `Kind.error()` is a
problem raised as an exception.

## Kinds

A kind is a dotted name, its owner's prefix first, declared once with a few words on what it
means (what an agent reads in a note):

```python
from meydan import problems

CAPACITY_FULL = problems.kind("myapp.capacity_full", about="no place left in the event")
DECLINED = problems.kind("myapp.payment_declined", about="their payment was declined")
```

meydan's own:

| Kind | When | Recorded by |
|---|---|---|
| `message.not_delivered` | our message did not reach the person: a dead letter, or the channel reported it `failed` | the sender and the receipt handler, once per message (`message_id`; `detail`: channel, reason) |

## Writing one down

```python
problems.record(
    conn,
    tables,
    DECLINED,
    source="provider",
    subject=f"checkout:{cid}",
    conversation_id=conversation_id,
)
raise CAPACITY_FULL.error(subject=f"event:{event_id}", left=0)  # in the moment
```

`meydan_problems`: `at`, `kind`, `source` (`model`, `channel`, `provider`, `app`), `subject` (the
app's words), `conversation_id` (where an agent may read it), `message_id` (our message it is
about), `detail` (for the team). Every problem is written down, whoever else knows.

## Who knows: the app's policy

```python
policy = problems.Policy(
    {
        "message.not_delivered": problems.Known(agent="note"),
        "myapp.*": problems.Known(agent="note"),
        "myapp.internal_retry": problems.Known(),  # the exact name wins over a prefix
    }
)
handler = meydan.agent.handler(agent, engine=engine, tables=tables, problems=policy)
```

`agent="note"`: the agent reads it. A kind the policy doesn't name: the agent doesn't know
(technical problems stay quiet unless the app says so).

## What the agent reads

The transcript (`meydan.runtime.conversation.transcript`) is what took place:

- Our messages are lines only when they are on their way or reached the person (`pending`,
  `sent`, `delivered`, `read`). Dead, failed, cancelled and superseded ones are not lines.
- A message held back (a template in review) is a note: `Waiting to be sent, they have not
  seen it yet: "..."`.
- A problem the policy lets the agent know is a note at its time:
  `message.not_delivered: the channel did not deliver this message; they have not seen it: "..."`.

`meydan.agent` gives notes to the model as `(System note, not from them: ...)`, read with what
the person says next; notes after the last thing said go with this turn's message. A note is
never something the person or the agent said.

## Later

Telling the person (a touchpoint) and the team (`meydan.notify`) per kind; meydan's other
problems (turn failures in `runtime.failures`, `pay.checkout.Reason`) under kinds of their own.
