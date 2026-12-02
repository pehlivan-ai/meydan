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
| **Agent** | the app's tool calls `give(..., surface="agent")`; `missing` says what is left |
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

## Facts

In the change's transaction (meydan.bus), data `{form, subject}`: `form.answered` (+ `key`,
`surface`; never the value), `form.completed`. Facts are pruned after a while: they are for
whoever reacts, not a record. The record is the app's.

## Not here

Storage, versions of a form, who may take part, reminders for an unfinished form (the app's
touchpoint and `meydan.timing`), more kinds of field: the app's, or later, when apps share the
need.
