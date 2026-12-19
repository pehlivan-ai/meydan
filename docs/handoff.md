# Handoff: the agent gives a conversation to a person

Use a handoff when a person must answer, not the agent. The agent becomes quiet. A person on the
team answers. The agent can continue later, if you want that.

Status: experimental. Extra: `runtime`.

| Word | Who does it |
|---|---|
| **Takeover** | A person takes a conversation from the agent ([operator](operator.md)). |
| **Handback** | A person gives the conversation back to the agent. |
| **Handoff** | The agent gives the conversation to a person. |

## Start here

1. Declare a handoff. The name is yours. meydan has no handoffs of its own.

   ```python
   from meydan.handoff import Handoff, hand_off, handoff_tool

   REFUND = Handoff("refund", wait="2h")
   ```

2. Call it in a tool.

   ```python
   def ask_refund(ctx: ToolContext, order: str) -> Asked:
       """Ask for a refund."""
       hand_off(REFUND, note=f"order {order}")
       return Asked(then="Tell them that a person looks at it.")
   ```

3. Tell the team. meydan does not send a notification by itself.

   ```python
   Runtime(
       ...,
       subscribers=[notify.when_handed_off(engine, t, kind="handoff")],
       on_receive=[notify.when_taken_over(t, kind="taken_message")],
   )
   ```

## Make three decisions

### 1. Does the agent continue if nobody comes?

| Situation | Use | Reason |
|---|---|---|
| The agent can still say something useful | `wait="10m"` | The person gets an answer, also when the team is busy. |
| The agent must not answer this | no `wait` | Only a person can give the conversation back. |
| You are not sure | `wait` | Without `wait`, a conversation that nobody sees stays quiet. |

Set `wait` to the time in which your team usually answers. If `wait` is too short, the agent
continues before a person can write. If it is too long, the person waits for nothing. On a channel
with a reply window (WhatsApp: 24 hours), make `wait` shorter than the window.

**Caution:** Without `wait`, meydan does not remind the team. If nobody comes, the person waits and
gets no answer. Make sure that the team gets the notification. Or add a sweep that reminds them.

### 2. Does the person get a reply now?

| Situation | Use | Reason |
|---|---|---|
| The team can be slow | nothing (the reply goes) | The person knows that a person has it. |
| There is no `wait` | nothing (the reply goes) | The person does not wait in silence. |
| The team usually answers in minutes | `silent=True` with a short `wait` | The team answers first. The person does not see two voices. |

Do not use `silent=True` without `wait`. If nobody comes, the person never gets a reply.

The reply goes unless you write `silent=True`. If you forget the setting, the person still gets a
reply.

### 3. Who decides to hand off?

| Situation | Use | Reason |
|---|---|---|
| A rule decides: an amount, a limit, a failed payment | `hand_off(...)` in your code | Code applies a rule each time. A model does not. |
| A tool finds that there is no answer | `hand_off(...)` in that tool | The tool already knows it. The model does not decide again. |
| You must read the message to know: danger, anger, a request for a person | `handoff_tool(...)` | The model understands language. Code does not. |
| It starts outside the conversation: a webhook, a sweep | `hand_off(..., conn=, tables=, conversation_id=)` | There is no turn. The handoff is part of your transaction. |

You can use all of these in one app.

**If a missed handoff is dangerous, use two checks.** A model can forget to call a tool. A word list
does not know all the words. Together they miss less, but they do not find every case.

1. Give the handoff to `handoff_tool`.
2. Check each message in your turn handler, before the agent runs:

   ```python
   async def handle(turn: Turn) -> Sequence[Outbound]:
       if EMERGENCY_WORDS.search(turn.text):
           hand_off(URGENT, note=turn.text)
           return [Outbound.text_message("Call 112 now. A person on our team sees this too.")]
       return await agent_handler(turn)
   ```

**Outside a turn**, `wait` and the handoff work in the same way. When the time ends, the agent looks
at the conversation again. It writes, or it stays quiet if it has nothing to add. `silent` has no
effect there, because there is no reply.

## Examples

| App | Declaration | Why |
|---|---|---|
| A school. The agent does not know the answer. | `Handoff("unsure", wait="10m", silent=True)` | The office answers in minutes. After that, the agent says that it will find out. |
| A shop. A refund is above the limit. | `Handoff("refund", wait="2h")` | The customer knows that a person looks at it. After two hours, the agent looks again. |
| A clinic. The message describes an emergency. | `Handoff("urgent", "they describe an emergency")` | The agent must not continue. There is no `wait`. |

When the agent decides, the description tells it when. Give the handoff to `handoff_tool`:

```python
URGENT = Handoff("urgent", "they describe an emergency")
agent = Agent(model, tools=[tool(handoff_tool(URGENT), context)])
```

Write the description as a fact about the person's message. The agent can choose only from your
list, and it cannot choose a time. `handoff_tool` refuses a handoff that has no description.
`hand_off` in your code does not need one.

## When not to use it

| Situation | Use this instead |
|---|---|
| The person did not finish the message | [timing](timing.md) |
| You wait for an answer to a question with buttons | [expect](expect.md) |
| The team must know, but the agent can answer | [notify](notify.md), without a handoff |

## What occurs

| Event | Result |
|---|---|
| The turn is recorded | The handoff starts. The reply and the handoff are in one transaction. |
| The person writes during the handoff | The message waits. The agent does not answer. |
| A person on the team writes | The conversation is theirs. The agent does not answer that message. |
| The `wait` time ends, and nobody wrote | The agent continues. `Turn.handed_off` tells it why. |
| A person gives it back, and nobody wrote | The same. |
| A handoff with `wait` is asked for, for a message that already waited: for a handoff, or for a person who gave it back | `hand_off` returns `False`. The agent must reply. |
| A handoff without `wait` is asked for, for such a message | It starts, unless it is the same handoff. |
| It is asked for again, for a new message | A new handoff starts. |
| A person has the conversation already | Nothing changes. |
| One turn asks for two handoffs | There is one handoff. It has the longer wait and both notes. |

With `silent=True`, meydan keeps the reply that it did not send. The agent reads it in its next turn
(`Turn.unsent`).

In an eval there is no turn. `hand_off` then returns `True`, writes a warning to the log, and
changes nothing.

## Show it to the team

| Where | What |
|---|---|
| `GET /operator/conversations`, `/desk` | `taken_by` is `"agent"`. `handoff` is the name. `handoff_note` is the note. |
| The fact `conversation.handoff` ([bus](bus.md)) | `data` is `{name, note, until}`. `subject_id` is the conversation. |
| `notify.when_handed_off` | One notification when the handoff starts. |
| `notify.when_taken_over` | One notification for each message after that: to all devices first, then only to the person who has it. |

`handoff` and `handoff_note` become empty when a person writes.

## Upgrade

The columns `operator_holds.handoff` and `operator_holds.handoff_note` are new. Add them with a
migration before you run this version.
