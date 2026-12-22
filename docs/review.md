# Review: the agent waits for the person who is there

When a person on the team is in a conversation, the agent's reply waits for them. They see it
before the customer does. They send it, change it or leave it out. When nobody is there, the agent
answers at once, as before.

Status: experimental. Extra: `runtime` (the route: `api`).

## Start here

```python
from datetime import timedelta
from meydan.runtime.review import Review

Runtime(..., review=Review(at_most=timedelta(minutes=10)))
```

Your console says who is in a conversation: `POST /operator/conversations/{id}/presence`
([conversations](conversations.md)). It says `left` when the person leaves, and also when they
stop using the page.

## What occurs

| Situation | What occurs |
|---|---|
| Nobody is in the conversation | The reply goes at once. |
| Somebody is in it | The reply is held. The thread shows its lines with `status="held"` and `wait="review"`. |
| They choose what goes | `POST /operator/conversations/{id}/review`. The agent keeps the conversation. |
| They take the conversation over | The held reply is cancelled. |
| The customer writes again | The held reply is superseded. The next turn writes a new reply for all of it. |
| They leave, or stop using the page | The held reply goes. |
| It waited `at_most` | The held reply goes, also if somebody is still there. |
| The check of who is there fails | The reply goes. A broken check does not keep a person waiting. |

## Choose what goes

```http
POST /operator/conversations/{id}/review
{"messages": [{"line": "out:…"}, {"line": "out:…", "text": "Other words"}, {"text": "A new one"}]}
```

| In `messages` | Result |
|---|---|
| A `line`, without `text` | It goes as the agent wrote it. |
| A `line`, with `text` | It goes with these words. The author is the person (`staff`). |
| Only `text` | A new message, from the person. |
| A line that is not in the list | It does not go. |

`409`: no reply waits any more, or a line does not wait. Read the conversation again.

A line that never went keeps `wait="review"`: a console can show it as a draft that was not chosen,
not as a message that failed.

## Make two decisions

### 1. How long can a reply wait?

| Situation | Use | Reason |
|---|---|---|
| Your console says `left` when a person stops using the page | `at_most` of some minutes | A page that stays open cannot keep the customer waiting. |
| A person must always decide | `at_most=None` | The reply waits as long as somebody is there. |

### 2. Who is "there"?

| Situation | Use | Reason |
|---|---|---|
| Your console uses meydan's presence | `Review()` | The team's presence decides. |
| You know it in another way | `Review(here=lambda conversation_id: ...)` | Your function decides. It runs in the event loop. |

## When not to use it

| Situation | Use this instead |
|---|---|
| A person must answer, not the agent | [handoff](handoff.md) |
| The person writes, and the agent only suggests | [assist](assist.md) |

**Caution:** Only the messages wait. A tool that the turn ran (a booking, for example) has already
run. To hold an action too, ask for it in the tool ([assist](assist.md) lists what a turn would do).
