# Backends: an app acting for a person in a company's own system

Status: a design. No part of it is built in meydan yet. An app does this today with its own code,
and this page says what that code should promise.

Many businesses already have a system of record: students and lessons, customers and orders,
patients and appointments. A meydan app that serves their people has to read it, and sometimes
change it, **for the person it is talking to**. This page is written for the people who run that
system, its IT. It answers the question they ask first: *if I open a door to this app, what do I
risk?*

meydan requires no protocol for this. Your REST API, an MCP server, or a direct integration all
work: the choice is yours and the app's. The page describes one way that needs no new idea from
you, OAuth token exchange ([RFC 8693](https://www.rfc-editor.org/rfc/rfc8693)), and the promises
an app makes whatever the way.

## Your system stays the record

- Your system keeps your data and your rules. The app does not copy your records in order to
  serve people: it asks you, each time, for the one person it serves.
- What a person may see or do is your decision. The app checks the person's role again before it
  calls you (so its model is never offered a door it must not use), but its check never replaces
  yours.
- The app keeps what is its own: its conversations, the messages it sends and when, what it
  promised a person. Your records stay yours.

## What the app asks you for

- The app holds **one credential of its own**. It names the app. On its own it reads nothing of
  yours: the one thing it can do is ask for a short-lived token for one person.
- Every request names **one person and a reason**:
  - *a turn*: this person is writing now (the channel's message id, and when it was written);
  - *a touchpoint*: a message this person is meant to get (its name, and its day).
- You decide which reasons you accept, and what a token opened for a reason may call. A token
  opened to send a timetable does not need to read invoices.
- The app never reads everyone at once through people's tokens. If it needs a list (staff and
  their roles, say), that is a separate door of yours, with its own scope and no person's token.

With token exchange the request is:

```
POST /token
Authorization: <the app's own credential>
Content-Type: application/x-www-form-urlencoded

grant_type=urn:ietf:params:oauth:grant-type:token-exchange
subject_token=+905550000001
subject_token_type=urn:x-meydan:token-type:phone
resource=https://your-system.example/api
authorization_details=[{"type": "<your name for it>", "reason": "turn",
                        "message": "<channel message id>", "written_at": "2026-12-14T13:52:00Z"}]
```

`authorization_details` is [RFC 9396](https://www.rfc-editor.org/rfc/rfc9396)'s place for what a
token is for. Its `type` and field names are yours to choose; the reason is what matters.

The answer is a plain token response ([RFC 6749 §5.1](https://www.rfc-editor.org/rfc/rfc6749#section-5.1)):
a token for that person, minutes long. A number that is nobody's in your system is
`invalid_grant`, and only that: the app then serves them as someone it does not know. Any other
refusal must look different, so that a broken credential is never taken for "a stranger".

## What you get, and what you keep

- **Short tokens, for one person, for your API only** (RFC 8707 `resource`). They are not renewed
  in the background: the app asks again, with a new reason.
- **A trail you can check.** Each token in your log reads *this app, for this person, for this
  reason*. Reconcile it: a token opened for a message that never came, or for a touchpoint at the
  wrong hour, is an alarm.
- **One switch.** Revoke the app's credential and the app answers nobody from your records from
  that moment. It says so loudly; it never treats your refusal as "this person is unknown".

## What the app does with your answers

- It keeps a person's token in memory until it ends, and does not store it.
- Your data goes to the person, and to the language model only as far as the app's tool passes it
  on. The app can show a value to the person and the team while keeping it from the model in
  later turns ([privacy.md](privacy.md)).
- Anything that names a thing (a link, a number, a timetable) is written by the app's code from
  your answer, never by the model ([reply.md](reply.md)).
- **The app must tell you which model provider reads what, and where it runs.** meydan cannot
  answer that for an app: each app chooses its model. It is usually the first line IT reads.

## If the app is compromised

Said plainly, by how much proof stands behind a request:

| Behind each request | What someone holding the app's credential can do |
|---|---|
| the app's credential and a phone number | ask for a token for **anyone you know**. Narrow it: a scope that opens only this door, a private network, rate limits, the reconciliation above |
| and a receipt that the person wrote, signed by a part the app cannot forge | act **only for someone who is writing at that moment** |
| and the person's own grant, given once on your side | act only for people who allowed it, within what they allowed, until they take it back |

The first row is the simplest, and it is where an app starts. The rows below it make the app an
intermediary that cannot act on its own word. They are planned; this page will say how they work
when they are built.

## What you build

- **If you run an identity provider** (Keycloak, Okta, Entra, ...): token exchange may be a
  matter of configuring a client for the app. How much your provider covers differs: check it
  before you plan on it.
- **If you don't:** one endpoint that takes the request above and issues a token with the
  session code you already have.
- **If you serve an MCP server:** the same token can be presented there.
