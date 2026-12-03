# Hold and supersede

Available since v0.68.0 (`meydan.runtime.hold`).

A turn should answer a whole thought. The runtime holds a person's messages until something
decides they have finished, and drops a reply that a newer message made stale. Deciding when a
person has finished (end of turn) is not the runtime's: an app or an agent part does it and
calls `hold`; `meydan.timing` is one (docs/timing.md).

## Follow-up

`follow_up(conn, tables, conversation_id, at, why)`: the agent looks at the conversation again at
`at`, unless the person writes first (their message drops it). One per conversation
(`conversations.follow_up_at`, `follow_up_why`). When it is due and nothing from them waits, the
worker runs a turn with no messages and `Turn.why`; a message arriving during it takes over
unless the turn acted. A follow-up that fails is recorded and dropped, never retried. Each turn
that sends something records `turn.replied` (`meydan.bus`).

Looking again, the agent may stay quiet (`meydan.agent.Quiet`, only in a turn with no new
message from them): nothing is sent, and its `look_again` ("30m", "2h") becomes the
conversation's next follow-up, no sooner than `LOOK_AGAIN_MIN` (10 minutes); without it the
follow-up is dropped. A message from them is always answered (their next message drops the
follow-up and decides). It is told to write one short, warm line when a step of theirs is still
open (an offer to help, no pressure, nothing it sent repeated) and to stay quiet only when nothing
waits on them or it already reminded them since they last wrote. A quiet look states
`turn.quiet` (`{turn_id, why, next}`), which meydan.dev's console shows.

## When a turn starts

| Step | Setting |
|---|---|
| A new message starts held `hold_new_s` after it arrived (none: `debounce_s`) | `RuntimeConfig.hold_new_s`, `debounce_s` (2.5) |
| Something holds it: `hold(conn, tables, inbox_id, seconds, reason)`, from its arrival | `inbox.reply_after`, `inbox.hold_reason` |
| The turn runs once the latest unanswered message's hold has passed | |
| ...or once the first has waited this long | `max_wait_s` (30) |

`hold(..., answer=False)`: the message opens no turn alone. It is consumed unless other messages
of its conversation wait; then it joins their turn. `hold` returns False for a message already
answered, or one a turn holds now.

Whatever decides usually runs on the bus (`meydan.bus`, after `message.ingested`), so it may call
out (a model). Set `hold_new_s` longer than it takes, so the turn does not start before it decides.

## Supersede

The person writes again before the agent's reply has gone out. What was not sent is dropped,
and the next turn answers everything at once, as a person would:

- During the turn (the agent is thinking): its reply is not sent; the turn is recorded as
  `superseded` (its model calls still cost money) and its reply kept as `superseded` in the
  outbox, never sent and never in the transcript.
- After it, while its bubbles wait to go out (paced like typing): an agent reply waits behind a
  newer unanswered message. If a turn runs for that message, it takes over what was not sent
  (`superseded`); if none does (the message needed no answer), the reply goes out.

The next turn is told what was done and what was going to be said: `Turn.done` (what turns did
since the last reply that went out, `turns.actions`) and `Turn.unsent`. `meydan.agent` tells the
model both, so a booking is not made twice and not left unsaid. `meydan.agent` records a tool's
name after any tool that returns, unless it is marked `@meydan.tools.reads`; a handler that
writes without it calls `meydan.observe.acted("what")`.

A burst is superseded at most `max_supersede` (2) times; then the reply goes out. It is a guard,
not a behaviour: a person pasting a long text in pieces while each turn runs, or two agents
writing to each other, would otherwise never get a reply and cost a model call each time.

## Channels

`meydan.rules` says whether people send a thought in pieces on a channel (`in_pieces`: a chat) or
each message is whole (an email), for whatever decides the hold.

## Measuring

`inbox.received_at`, `reply_after`, `hold_reason` and `typing_at` give each message's hold and
its reason; `Overview.superseded` counts dropped replies.
