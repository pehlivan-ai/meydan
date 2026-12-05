# Expect and ask: waiting for an answer

Available since v0.13.0 (`meydan.runtime.expect`). Research behind it (Inngest waitForEvent,
Trigger.dev waitpoint tokens, Restate awakeables, Temporal signals, Step Functions task tokens,
the durable promise spec, Twilio's Send & Wait for Reply, the EIP Aggregator): a waitpoint is a
stored record with an id and a timeout, completed once from outside, with every outcome explicit.

## The record
`meydan_expectations`: kind (the app's name), channel, the identity that must answer (or none:
anyone), the app's `key` and `data`, the options, the token's hash, `expires_at`, the asking
message's `turn_id`, and the outcome.

```
pending ──► answered (one of its options, by whom, when)
        ├─► expired        (past expires_at: the sweep, or an answer that came too late)
        ├─► cancelled      (cancel(...))
        └─► undeliverable  (the asking message became a dead letter)
```

Each transition happens once (`UPDATE ... WHERE state = 'pending'`, the row locked on answers),
so a webhook delivered twice can't run the app's handler twice.

## Functions
| Function | Does |
|---|---|
| `expect(conn, tables, kind=, channel=, options=, ttl=, identity_id=, data=, key=, created_by=, on_pending=)` | records it; returns `(Expectation, token)`. With a `key`, a live one decides by `on_pending`: `refuse` (PendingError), `resend` (same record, new token and expiry), `allow` |
| `ask(conn, runtime, kind=, channel=, endpoint=, address=, message=, options=, ttl=, ...)` | `plan_contact` + `expect` + the message (`message(buttons)` gets `{option: payload}`), sent with `ref="expect:<id>"` |
| `renew`, `cancel`, `get`, `pending` | a new token and expiry; close as cancelled; read one; the live one for a kind and key |
| `Expectations(tables, {kind: Handler}, replies=, payload_of=)` | `Runtime(expect=...)`: its `intercept` runs before other interceptors; `sweep` runs every `RuntimeConfig.expect_sweep_s` |
| `Handler(on_answer, on_close=, replies=)` | the app's meaning: `on_answer(conn, exp, routed) -> replies`, or `None` (since 0.92.0): the answer is recorded and the agent answers the press as any message (its turn runs); `on_close(conn, exp)` for expired / undeliverable; `Replies` in the app's language |

Button payloads are `expect:<token>:<option>`; only the token's hash is stored.

## Buttons in your own message
`ask` sends the message and ties it to the expectation. An app that sends the buttons itself (its
own ref on the message, to follow its reads) makes the expectation with `expect`, puts
`payload(token, option)` on each button, sends the message, and records its turn with
`asked_in(conn, tables, expectation.id, turn_id)` (since 0.94.0): a press answering that message
is then its answer, and one answering another message is refused.

## In the agent's view
`meydan.agent` puts what waits on someone's answer into each turn (`waiting`): the questions
asked of this person with buttons, unanswered and in time (their words, until when), and what
they wait for from someone else (an invitation they sent: `created_by`). The model never has to
guess whether it asked something. The app adds what it knows beyond meydan (an open form:
`Forms.context`; something it owes) with `now=`.

## Checks on an answer, in order
1. The token is known and its kind has a handler (else `Replies.unknown`).
2. Not cancelled / already answered / closed (each its own reply).
3. In time (else it's closed as expired, `on_close` runs, `Replies.expired`).
4. The press answers the message that asked, when the channel says which (`reply_to`).
5. The sender owns the identity it was asked of (`Replies.not_yours`).
6. The option is one of its options.

## Completed from outside a conversation
`complete_by_key(conn, tables, kind=, key=, answer=, by=, evidence=)`: the live expectation of
this kind and key, completed from our own side (the agent's tool, the team), with no token; the
same states and checks. NotCompletedError "unknown" when none is live.

`complete(conn, tables, token, kind=, answer=, by=, evidence=)`: an event from an outside system
carries the token it was given (a reference in a payment link) and completes the expectation,
once, with the same states and checks as a button answer (known token of this kind, pending, in
time, one of its options). `evidence` (the event's id) is kept in its data. A late one raises and
is closed by the sweep, which runs `on_close`. Raises `NotCompletedError(reason)`. See
docs/bridges.md.

## Something we owe: the agent does it, the system makes sure
Some things are owed to a person: a payment card after they sign up, the place and time on the
day. An agent talking to them is the best judge of *when* (after it answered their question,
together with the next step). But an agent can forget, a conversation can stop, and some things
may not be left to a model's judgment. The pattern: **the agent does it at a good moment; if it
doesn't, the app's chosen handling runs at a set time; either way the agent knows.** It is a race
between the two (workflow pattern Deferred Choice, WCP-16; BPMN's interrupting boundary timer;
"wait for an event, with a timeout" in Inngest's `waitForEvent` or Temporal's `condition`).

meydan has no separate module for it: an expectation is the record, waiting on our side.

| Part | How |
|---|---|
| Owed, by a time, once | `expect(conn, t, kind="card", channel=..., options=("sent",), ttl=..., key="booking:<id>")`, usually from a bus subscriber on the fact that makes it owed |
| The agent does it | a tool of the app's that does the one thing (the app's code makes the message, never the model), then `complete_by_key(conn, t, kind=, key=, answer="sent", by=actor)` |
| The team does it | the same, from a console action |
| The agent knows | the app puts `pending(conn, t, kind, key)` (still owed, until when) and what was done in the turn's context, so the model never guesses |
| Its time comes | the sweep closes it as `expired` and runs the kind's `on_close`: the app's handling |

What `on_close` does is the app's choice, per kind. Three common ones, built from parts meydan has:

- **The system does it:** send it (one outbox `ref`, so it goes once whoever sends it). Before
  that, ask the state again: still owed (paid meanwhile?), possible now (the provider ready?).
  Not possible yet: `expect` again with a short `ttl`. A turn in progress
  (`meydan.runtime.reach.busy`): `expect` again for a few seconds, so it goes right after the
  agent's reply.
- **The agent is woken:** `follow_up(conn, t, conversation_id, at, why)` with why saying what is
  owed. The agent looks again on its own and decides: do it, or stay quiet and look again later
  (`meydan.agent.Quiet`, docs/hold.md).
- **Both:** wake the agent first (`on_close` sets a follow-up and a second expectation); if the
  second expires too, the system does it.

Some are only the system's (a notice that must be read before a step); some are only the
agent's (a word of welcome nobody should send blindly). The app decides per kind.

### Inside one turn: what this reply must carry
Some things are owed in the very reply being written: a tool tells the agent the form's next
question, and the reply must ask it. A model sometimes closes with "Great, let's start" and asks
nothing (rare, and the person then waits for a question that never comes). A tool calls
`meydan.agent.owe(key, message, said=None)`; once the model has replied, meydan adds `message`
after the reply unless `said(reply_text)` says it is there (default: its words appear, any case
and punctuation). The keys it had to add go in `turn.replied` as `filled`: how often a model
leaves them out. When the agent says it, nothing changes.

## Not here (yet)
- Groups (first N of many, backfill): an Aggregator over several asks, with the planner.
- Sign-in codes (text, no outbound message) moving onto `expect`: next.
