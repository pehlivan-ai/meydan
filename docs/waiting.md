# Waiting: a person whom nobody answered

A person wrote. Nobody answered. The reason can be anything: a person on the team has the
conversation and forgot it, a handoff that nobody saw, a turn that failed, a bug. This part does not
find the reason. It tells the team that a person waits.

Status: experimental. Extra: `runtime`.

## Start here

```python
Runtime(
    ...,
    config=RuntimeConfig(waiting_after=timedelta(minutes=15)),
    subscribers=[
        notify.when_waiting(engine, t, kind="waiting", title=lambda w: "Waits for an answer")
    ],
)
```

Without `waiting_after`, meydan does not look.

## Which time to use

| Situation | Use | Reason |
|---|---|---|
| You want to know that the agent did not answer | a few minutes, and `when_waiting(..., taken_over=False)` | The agent answers in seconds. A longer wait is a fault. |
| You also want to find conversations that the team forgot | 10 to 20 minutes | A person on the team needs more time than the agent. |
| The team has office hours | the same time, and choose the hours in your subscriber | The wait is real also at night. Only the notification can be late. |

## When not to use it

| Situation | Use this instead |
|---|---|
| A person on the team has the conversation, and wants each new message on a phone | `notify.when_taken_over` ([notify](notify.md)) |
| You want to know that the process is stuck | `Runtime.health` |
| A person did not answer **you** | a follow-up ([hold](hold.md)) |

## What counts

| | |
|---|---|
| A message waits | No turn and no person on the team took it. Or a turn gave up on it, and no reply went after that. |
| A reply that was not sent | It is not an answer. |
| One wait | It starts at the first message without an answer. It ends when someone answers. |
| A handoff with `wait` | It is not a wait. It ends by itself. After that, the time starts again for the agent. |
| A person gives the conversation back | The time starts again for the agent. |
| `person.waiting` ([bus](bus.md)) | One fact for one wait, and one more if it changes hands. `data` is `{since, messages, held_by}`. `subject_id` is the conversation. |
| `notify.when_waiting` | One notification for one wait. There is none if someone answered before it goes. |

To show the list on a screen, read it: `meydan.runtime.waiting.waiting(conn, t, after)`. The longest
wait is first. `held_by` says who has the conversation. `None` is the agent.

A "thank you" that a person on the team does not answer also counts. The team can close it: give
the conversation back to the agent.
