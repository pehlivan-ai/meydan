# Timing: send now or wait, and follow up

Available since v0.68.0 (`meydan.timing`, on `meydan.runtime.hold` and
`meydan.runtime.follow_up`). Research: Stephanie2 (arXiv 2601.05657), Time to Talk
(2506.05309), Inner Thoughts (2501.00383), Foundations of Proactive Agents (2609.37267).

People write a thought in pieces, fix typos, step away to check or ask someone, and come back.
An agent that answers each message at once interrupts them; one that never writes again loses
them. Timing makes one decision, the same each time: **send now, or wait, until when, and why**.

## Setting it up, from one line to your own

| Level | Code | What you get |
|---|---|---|
| Nothing | (no `timing`) | answered `debounce_s` (2.5 s) after the last message, as before |
| One line | `Runtime(..., timing=Timing(model))` | the default decision, asked of `model` (a Pydantic AI model or its name) |
| One knob | `Timing(model, patience="patient")` | every wait doubled (`quick`: halved); a time the person named is kept |
| Follow-ups off | `Timing(model, follow_ups=0)` | they are answered, never looked at again on our own |
| Your kinds and times | `Timing(model, decision=MyDecision)` | your `Wait` kinds, each with its description and time |
| Your decider | `Timing(decide)` | any `async (Moment, decision) -> decision`: rules, a small fast model |
| By hand | `hold(...)`, `follow_up(...)` | your code holds a message or sets a follow-up (after sending a payment link) |

### Operations: switch it without a release

```python
Runtime(..., timing=Timing.from_env(model, clock=clock))
```

`Timing.from_env` reads `TimingSettings` from the environment (or `.env`), so a deploy's
environment turns it on step by step and back:

| Variable | Default | |
|---|---|---|
| `TIMING` | `on` | `off`: no timing (None), answered `debounce_s` after the last message |
| `TIMING_PATIENCE` | `normal` | `quick` or `patient` |
| `TIMING_FOLLOW_UPS` | `1` | `0`: no follow-ups; more: that many in a row without an answer |

A careful start: `TIMING=on`, `TIMING_FOLLOW_UPS=0` (waits only); then `1` once the waits read
right. `meydan.dev` shows every wait and follow-up, and moves time ahead to see them.

## When it decides

| Trigger | `send` | `wait` with a time | `wait` with none (`nothing`) |
|---|---|---|---|
| The person wrote (`message.ingested`) | answer now | `reply_after`: hold their message, answer then. `follow_up_after`: answer now, look again then | no turn |
| The agent wrote (`turn.replied`) | (never: it just spoke) | follow up then, if they don't write | no follow-up |

A new message from the person decides again: it replaces the hold, and drops a follow-up. A
follow-up turn has no new messages; `Turn.why` says why it runs (`meydan.agent` tells the model).
At most `follow_ups` (1) follow-ups in a row without an answer. Every time is capped at `most`
(24 h, WhatsApp's reply window).

## The decision

A Pydantic model, `reason` first (written before the choice), then `next`:

```python
class Wait(BaseModel):
    action: Literal["wait"]
    kind: (
        Annotated[
            Literal["opening"],
            Field(
                description="they have not said what they want yet: only a greeting, a link or "
                "picture without a question, or who sent them",
                json_schema_extra={"reply_after": "30s"},
            ),
        ]
        | ...
    )
    until: datetime | None  # a time they named


class Decision(BaseModel):
    reason: str
    next: Send | Wait = Field(discriminator="action")
```

Each kind carries its description and one time ("30s", "2m", "1h"; None: no time), which the
model reads too:

- `reply_after`: they are still writing. Their message is held until then, then answered:
  after when, from the newest message, waiting longer is pointless.
- `follow_up_after`: the next step is theirs ("I'll ask my partner", "back at noon"). A person
  says "sure" now and asks again later: the agent answers now and looks again then (or at the
  time they named), unless they write first.

| Default kind | reply_after | When |
|---|---|---|
| `opening` | 30s | only a greeting, a link or picture without a question, who sent them |
| `fixing` | 20s | the newest message has a typo or a cut word |
| `in_pieces` | 2m | mid-sentence, one thought in pieces, "more is coming" |
| `their_move` | follow up 1h | the next step is theirs: we asked or offered, they will check, decide or ask someone |
| `named_time` | follow up at `until` (1h) | they said when they will come back |
| `nothing` | none | a thanks, a reaction, a goodbye; the conversation is done |

An app writes its own `Wait` and `Decision` (`Timing(decide, decision=MyDecision)`); `Timing`
checks at start that every kind has one of the two (`kinds(decision)`).

`Timing(clock=)`: the app's clock, the time the model is told and places a named time in (waits
are kept on the database's). In local development `meydan.dev` moves it ahead with the waits it
skips (`meydan.clock.Ahead`), so the agent reads the time it would be then.

## Deciders

`model_decider(model)` asks one model (Pydantic AI) with `INSTRUCTIONS` and the conversation's
last lines, the seconds between them, and the time now. Any `async (Moment, decision) -> decision`
works: a rule, a small fast model. One that fails or is late (`timeout_s`, 10) falls back: the
person wrote, answer now; the agent wrote, no follow-up. A channel whose messages are whole
(`meydan.rules`, `in_pieces=False`) answers each at once without asking.

## Not here (yet)

- Outside events as triggers (a payment, an expectation that expired), and a turn that knows
  what happened since.
- Quiet hours.
