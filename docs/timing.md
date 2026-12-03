# Timing: send now or wait, and follow up

Available since v0.68.0 (`meydan.timing`, on `meydan.runtime.hold` and
`meydan.runtime.follow_up`). Research: Stephanie2 (arXiv 2601.05657), Time to Talk
(2506.05309), Inner Thoughts (2501.00383), Foundations of Proactive Agents (2609.37267).

People write a thought in pieces, fix typos, step away to check or ask someone, and come back.
An agent that answers each message at once interrupts them; one that never writes again loses
them. Timing makes one decision, the same each time: **send now, or wait, until when, and why**.

## Setting it up

meydan gives the parts and suggests no set: the app says its ways to wait, in its own words.

```python
from meydan.timing import Timing, follow_up_after, reply_after

waits = [
    reply_after("opening", "30s", "only a greeting, no question yet"),
    reply_after("in_pieces", "2m", "one thought sent as short pieces"),
    follow_up_after("their_move", "1h", "the next step is theirs: we asked or offered"),
]
Runtime(..., timing=Timing(model, waits))
```

| You want | Code |
|---|---|
| your ways to wait | `Timing(model, waits)` (a list; add, drop and join them as any list) |
| every wait doubled (`quick`: halved) | `Timing(model, waits, patience="patient")` |
| no follow-ups | `Timing(model, waits, follow_ups=0)` |
| your decider | `Timing(decide, waits)`: any `async (Moment, decision) -> decision` (rules, a small fast model) |
| a decision model of your own | `Timing(model, MyDecision)` (checked by `kinds(MyDecision)`) |
| no timing | no `timing`: answered `debounce_s` (2.5 s) after the last message |
| by hand | `hold(...)`, `follow_up(...)`: your code holds a message or sets a follow-up |

`model` is a Pydantic AI model or its name. `Timing(model)` alone raises and says what to write.

### Operations: switch it without a release

```python
Runtime(..., timing=Timing.from_env(model, waits, clock=clock))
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

| Trigger | `send` | `reply_after` kind | `follow_up_after` kind | `no_answer` kind |
|---|---|---|---|---|
| The person wrote (`message.ingested`) | answer now | hold their message, answer then | answer now, look again then | no turn: their message stays unanswered |
| The agent wrote (`turn.replied`) | no follow-up | no follow-up | follow up then, if they don't write | no follow-up |

A new message from the person decides again: it replaces the hold, and drops a follow-up.
**A follow-up belongs to the newest line.** One decided after the agent wrote is set only if
nothing newer came while it was decided (their message, or another reply of the agent: each
decides again); what code sends after a reply (buttons, a card) decides nothing.
**Only the newest message is decided.** One thought often comes as pieces ("hi" "for doctors"
"what's on"): when a message has a newer one after it, its decision is not asked for, and if the
newer one comes while it is being decided, it is not written. Its hold says `NEWER` ("new message
came: decided with it, both read together"): the state changed, and the newer message's decision,
which reads every line, is the one that counts. Messages that come in one delivery share a time;
their ids order them. `settle_s` (0) waits that long after a message before deciding, for fewer
decider calls in a burst at the cost of every answer that much later. A
follow-up turn has no new messages; `Turn.why` says why it runs (`meydan.agent` tells the model).
At most `follow_ups` (1) follow-ups in a row without an answer. Every time is capped at `most`
(24 h, WhatsApp's reply window).

## Ways to wait

Each has a name, a description the model reads to choose it, and a time:

- `reply_after(name, "2m", description)`: they are still writing. Their message is held until
  then, then answered: after when, from the newest message, waiting longer is pointless.
- `follow_up_after(name, "1h", description)`: the next step is theirs ("I'll ask my partner",
  "back at noon"). The agent answers now and looks again then (or at the time they named,
  `until`), unless they write first.
- `no_answer(name, description)`: nothing to answer. No turn opens and their message stays
  unanswered. A model can take a short answer for a thanks ("ok, I'm a doctor" to "who may
  play?"), and then a person waits with no reply, so add one only where that is what you want.

From the waits, `Timing` makes the Pydantic model the decider fills: `reason` first (written
before the choice), then `next`, a `Send` or a `Wait` of one of them. It checks at start that each
has one time and its own name.

### An example to start from

A set for a chat with people (an example, not a default; change the words to your app's):

```python
from meydan.timing import follow_up_after, reply_after

waits = [
    reply_after(
        "opening",
        "30s",
        "they have not said what they want yet: only a "
        "greeting, a link or picture without a question, or who sent them",
    ),
    reply_after("fixing", "20s", "the newest message has a typo or a cut word: a fix may follow"),
    reply_after(
        "in_pieces",
        "2m",
        "mid-sentence, one thought sent as short pieces, or they said more is coming",
    ),
    follow_up_after(
        "their_move",
        "1h",
        "the next step is theirs: we asked or offered "
        "something, or they will check, decide or ask someone",
    ),
    follow_up_after(
        "named_time",
        "1h",
        "they said when they will come back: answer now, look again then; give that time as until",
    ),
]
```

It has no `no_answer`: every message is answered, now or when its wait ends.

`Timing(clock=)`: the app's clock, the time the model is told and places a named time in (waits
are kept on the database's). In local development `meydan.dev` moves it ahead with the waits it
skips (`meydan.clock.Ahead`), so the agent reads the time it would be then.

## Deciders

`Timing(..., notes=)`: the app's notes, after the instructions: what its people's language does
that a model may misread (a word order where a sentence ends with its reason, words that end a
sentence in one language and only begin one in another).

`model_decider(model)` asks one model (Pydantic AI) with `INSTRUCTIONS` and the conversation's
last lines, the seconds between them, and the time now. Any `async (Moment, decision) -> decision`
works: a rule, a small fast model. One that fails or is late (`timeout_s`, 10) falls back: the
person wrote, answer now; the agent wrote, no follow-up. A channel whose messages are whole
(`meydan.rules`, `in_pieces=False`) answers each at once without asking.

## Not here (yet)

- Outside events as triggers (a payment, an expectation that expired), and a turn that knows
  what happened since.
- Quiet hours.
