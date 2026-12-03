# Forms (`meydan.forms`)

**Status: design.** Nothing on this page is built yet; it is the plan the first part is built
against.

An app asks people the same questions again and again: their name, their level, which option
they want. A **form** is those questions written once, with how each answer is checked, asked on
whichever surface reaches the person: the chat, an agent, a page, a WhatsApp Flow.

**meydan asks, checks and tells; the app keeps.** Where an answer is kept (the app's own row,
the person's profile), what a complete form means (open a due, confirm a place), who may take
part, and which forms exist (written in code, or built by an organizer in the app's console) are
the app's. meydan keeps no answers of its own.

```
   the app                                       meydan.forms
┌───────────────────────────────┐     ┌──────────────────────────────────────────┐
│ Form: its questions (code or  │     │ check: an answer is one, in code         │
│   data an organizer edits)    │────►│ give: check, have the app keep it,       │
│ Subject: answers · save ·     │◄────│   complete when nothing required is left │
│   on_complete                 │     │ ask: the next choice as buttons/a list   │
│ who may take part, its rows   │     │   (meydan expect); Flow (later)          │
└───────────────────────────────┘     │ facts: form.answered, form.completed     │
                                      └──────────────────────────────────────────┘
```

## Words

- **Form**: a name and its fields, in order. Plain data (Pydantic): an app may keep a form an
  organizer edits as JSON and read it back.
- **Field**: a `key`, a `kind`, its question per language, its options (a choice), whether it is
  required.
- **Subject**: the app's thing the answers are about (`"registration:<id>"`), and the app's
  object that knows it:

| `Subject` method | The app |
|---|---|
| `answers(conn, subject)` | says what is answered so far |
| `save(conn, subject, key, value, surface=, by=)` | keeps one checked answer where it belongs |
| `on_complete(conn, subject)` | does what a complete form means; returns what to say |

The same shape as `meydan.pay`'s subject handler and `meydan.party`'s kind handler: meydan asks,
the app decides.

## Kinds of field

| Kind | An answer is |
|---|---|
| `text` | any words, up to `max_length` |
| `full_name` | at least two words, each with a letter |
| `choice` | one of its options: the option's words in any case, or its number ("2") |

More kinds come when an app needs them. The check is code, never a model: a model may help
someone say it, the form decides whether it is an answer (`Invalid` with a reason code the app
puts in its own words).

## Surfaces

| Surface | How |
|---|---|
| **Agent** | the app's tool calls `give(..., surface="agent", by=)` or `begin`; `context` puts the form in the turn's view; the next question is asked by its kind (below, "With an agent") |
| **Chat** | `ask` puts the next missing choice in the chat as buttons (up to 3) or a list (up to 10), on a meydan expectation (kind `form`): a press is checked like any answer to a button (token, who was asked, in time, once), given, and the next question asked |
| **Page** | the app's page calls `give(..., surface="page")` |
| **WhatsApp Flow** | later: the form as Flow JSON, its `flow_token` an expectation's token, the completed flow's answers each given with `surface="flow"` |

### WhatsApp Flow, as the Cloud API has it

- A Flow is made once per form version: `POST /{account}/flows`, its Flow JSON as an asset
  (`POST /{flow}/assets`); `validation_errors` say what is wrong. `GET /{flow}?fields=preview`
  gives a web preview, nothing sent.
- Publishing is final: a published Flow can't be edited or deleted. A changed form is a new
  Flow.
- Sending and publishing need a verified business. Until then a draft goes to the team's own
  devices with `mode: "draft"`, inside their window.
- No endpoint: the last screen completes with the answers. Known answers go in as the first
  screen's data.
- The completed flow comes back as `interactive.nfm_reply`; its `response_json` carries the
  token and the answers.
- What meydan needs for it: the `flow` interactive message, `nfm_reply` read as an answer to an
  expectation (with its answers reaching the handler), and a FLOW button on touchpoints.

## With an agent (since 0.82.0)

Today an app wires a form to its agent by hand: its tool calls `give` and returns what is
missing, and the next question reaches the model only as that tool's result, between other
calls. Asking it is left to the model. A model sometimes closes with "Great, let's start" and
asks nothing: the person waits for a question, the agent waits for an answer (dev sim,
2026-12-03; 1 in 7 runs of the same turn). A choice was safe only because an app's own
subscriber sent it as buttons after the reply. Forms should work with an agent themselves:

1. **The form in the agent's view.** `Forms.context(conn, name, subject, language)` gives a few
   lines for the turn's context (`meydan.agent` `now=`): which form, what is answered (keys,
   never values), the next question in its words, its kind, and who asks it ("buttons follow
   your reply" for a choice, "you ask it" for text). The app says which forms are open for the
   person (it keeps the subjects); a form with nothing to ask says nothing. The question stops
   living only in one tool result.
2. **The next question is asked, by its kind.** Whenever the agent surface gives an answer in a
   turn (or the app says a form is starting and nothing is answered yet, `Forms.begin`):
   - a **choice**: asked as buttons right after the agent's reply, once (an expectation of kind
     `form`, deduplicated). What an app's own subscriber does today, in meydan (a subscriber on
     `form.answered` from the agent surface, waiting for the turn's reply to go).
   - a **text** question: owed to this turn's reply (`meydan.agent.owe`): when the reply asks
     no question, its words are added after it. The agent asking it in its own words is the
     normal case; meydan only fills in.
   Every question asked by meydan rather than the agent is counted (`turn.replied`'s `filled`
   for text; `form.asked` with `by` for a choice), so how often a model leaves it is visible.
3. **The app keeps less.** Its tool opens what it opens (a registration) and gives the answers;
   no subscriber, no context wiring of its own.

"The reply asked it" is a question mark in the reply: the agent may ask in its own words, and a
match on the words would ask twice. Wiring: `Forms(...).subscribers()` to the runtime, then
`forms.bind(runtime)`; the app's tool gives with `surface="agent"` and `by=` the person (whom
the buttons reach), or calls `begin`; its `now=` adds `forms.context(...)` for each open form.
Later, `context` becomes one part of a wider "what waits" block of `meydan.agent` (pending
follow-ups, expectations).

## Facts

In the change's transaction (meydan.bus), data `{form, subject}`: `form.answered` (+ `key`,
`surface`; never the value), `form.completed`. Facts are pruned after a while: they are for
whoever reacts, not a record. The record is the app's.

## Not here

Storage, versions of a form, who may take part, reminders for an unfinished form (the app's
touchpoint and `meydan.timing`), more kinds of field: the app's, or later, when apps share the
need.
