# Assist: the agent drafts, a person sends

A person on your team has a conversation ([takeover](operator.md)). The agent is quiet. But the
person does not always know what to write. With assist, the agent writes a draft. The person changes
it, says what to change, or ignores it. Nothing is sent until the person sends it.

Status: experimental. Extras: `runtime`, `agent`, and `api` for the routes.

## Start here

```python
from meydan.assist import Assist, Editor
from meydan.assist.web import routes as assist_routes

quick = {"thinking": False}
assist = Assist(runtime, editor=Editor(model, settings=quick), settings=quick)
app.include_router(assist_routes(auth, assist), prefix="/assist")
```

| Route | What it does |
|---|---|
| `POST /conversations/{id}/draft` | The agent writes what could be said now. |
| `POST /conversations/{id}/revise` `{messages, note}` | The messages on the screen, changed as the person said. |
| `POST /conversations/{id}/send` `{messages, name?}` | The messages go as the person. The conversation is then theirs for 30 minutes. |

Each needs the scopes of [the operator's](operator.md) writes, and leaves a line in the audit trail.

## Two roles

| Role | What it does | If you leave it out |
|---|---|---|
| **Writer** | writes the draft | a **fork**: your agent, with its prompt, tools, facts and conversation, and a note at the end |
| **Editor** | changes the draft as the person says | the writer writes it again |

A fork keeps the start of the prompt the same, so a provider can read it from its cache.

### Who writes the draft?

| Situation | Use | Reason |
|---|---|---|
| Most apps | nothing (a fork) | The draft sounds like the agent and knows what it knows. |
| Your team needs another helper, for example one that reads another system | `writer=your_handler` | It is not the work of the agent that answers customers. |

### Who changes it?

| Situation | Use | Reason |
|---|---|---|
| People ask for changes often | `Editor(model)` | It is quick. A message that nobody named stays exactly the same, because code keeps it. |
| Changes are rare | nothing (a fork) | There is one prompt less to maintain. |
| The change needs a fact | either | An `Editor` asks the fork with `ask_agent`. |

### Which model and settings?

| Situation | Use | Reason |
|---|---|---|
| Your model thinks before it answers | `settings={"thinking": False}` | A person waits, and reads the draft before it goes. In one app a change took 1.2 seconds and not 4.1. |
| The editor must be cheaper | another `model` for the `Editor` | It only changes words. Try it on your own drafts first. |

## What the agent does not do

In a draft, a tool that changes something does not run. It is in `proposed` (`{tool, args}`). Show
it to the person. Mark the tools that only read with `@meydan.tools.reads`. A tool without the mark
does not run.

## Rules for your screen

- Do not open the draft by yourself. Let the person ask for it.
- `answers` is the newest customer message that the draft knows. If a newer one came, the draft is
  out of date. Say so.
- Never change a draft that the person touched. Set `theirs` on the messages that they wrote.
- Show what changed after a revise, and keep the version before it.

## When not to use it

| Situation | Use this instead |
|---|---|
| The agent can answer alone | nothing: the agent answers |
| The agent must stop, and a person must answer | [handoff](handoff.md) |

## Limits

An attachment of a draft (a pin, a card) is kept in the memory of the process. After a restart the
person asks for a new draft (409). With more than one process, send them to the same one.
