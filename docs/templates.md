# Templates: knowing which ones you can send

Available since v0.9.0 (`meydan.runtime.templates`).

A WhatsApp template has a life of its own: it waits for review, gets approved or rejected, can be
paused for a few hours when people react badly to it, disabled, or moved to another category (a
utility template that reads like marketing becomes MARKETING, which costs more and needs opt-in).
meydan keeps each template's latest state and the sender asks it before sending one.

## What the sender does

| The template is | The message |
|---|---|
| APPROVED (or REINSTATED), or unknown to meydan | is sent |
| PENDING, PAUSED, IN_APPEAL, LIMIT_EXCEEDED | is **held**: out of the conversation's line, so replies behind it still go out |
| REJECTED, DISABLED, DELETED, ... | is given up (`dead`), with the template's status and reason |

When the template becomes sendable again, held messages go back in line, due at once. That is
the channel's own advice for paused templates: halt, and resume when they're active again.

## Waiting for the window, and a time after which nothing goes (since v0.87.0)

Some words can only go free-form (long, several paragraphs, a programme: no template carries
them), and the person's reply window is closed. The usual way: a short template that asks them
to answer ("an update is waiting for you, tap below"), and the words themselves queued to wait
for the window:

```python
rt.enqueue(conn, ..., messages=[ask_template])  # goes now (or held in review)
rt.enqueue(conn, ..., messages=[words], wait="window", not_after=end)  # waits for them
```

| The message | What happens |
|---|---|
| `wait="window"`, they wrote within the window | goes at once, as any message |
| `wait="window"`, the window is closed | **held** (`wait` = "window"), out of the line |
| they write anything (a text, a button's tap; not a reaction) | it goes back in line, due now, before the agent's reply to what they wrote |
| `not_after` passes while it is pending or held (for the window or a template in review) | **cancelled** (`last_error` "not_after passed"): never sent late |

The release happens as meydan stores their message (`outbound.release_window`), for what waits in
that conversation or to an address they own; nothing of the app runs there. The outbox row's
`status` and `wait` say where each one is; the app reads them by its `ref`.

## Sending one: parameters and an image header

```python
# named parameters ({{club}}):
Outbound.template_message("event_reminder", "en", venue="Hall A")
# numbered parameters ({{1}}, {{2}}…), in order:
Outbound.template_message("daily_plan", "tr", **{"1": "Ada"})
# an image header: a file kept in meydan.media (since v0.38.0)
key = media.put(conn, tables, png, "image/png")
Outbound.template_message("daily_plan", "tr", media=key, **{"1": "Ada"})
# a URL button whose address ends in a variable (https://example.com/o/{{1}}), since v0.49.0:
Outbound.template_message("payment_link", "tr", url_suffix=token, event="Spring Cup")
```

A template is approved with one parameter format, named or numbered, and the message must use the
same: WhatsApp refuses names for a numbered template. The image header is uploaded by the sender
like an image message (once per sending number, reused while Meta keeps it) and goes as the
header's `id`. On Telegram, which has no templates, it goes as a photo with the template's text as
its caption.

`url_suffix` fills a URL button's variable: WhatsApp appends it to the base address approved with
the template, so the approved part (scheme, host, path) can't change. The button goes after the
template's quick replies (`buttons`), so give it that place when you design the template. Telegram's
`render` decides how (or whether) it shows there.

## Where the state comes from

1. **Webhooks.** Subscribe your WhatsApp Business Account webhook to
   `message_template_status_update`, `template_category_update` and
   `message_template_quality_update`, then pass them on with the messages:

   ```python
   runtime.receive(
       conn, parse_messages(payload), parse_statuses(payload), parse_template_updates(payload)
   )
   ```

   Events are told apart by their content. An older status never overwrites a newer one
   (the channel retries and may deliver out of order).

2. **A sync at startup,** so a webhook missed while the app was down doesn't matter:

   ```python
   await templates.sync(engine, runtime_tables, whatsapp_cloud, account=waba_id)
   ```

   It reads `GET /<WABA_ID>/message_templates` (permission `whatsapp_business_management`).

## Reading it

`observe.query.templates(conn, tables, person)` (and `GET /observe/templates`) lists each template
with its status, category, an announced category change, quality, reason, and how many messages it
is holding. Needs the `operations` visibility item.

## Not yet

- Pacing: a send can come back as `held_for_quality_assessment`; meydan records it as sent, and the
  later delivery or failure receipt settles it.

## Inside the window: the same words, free-form
A template is what reaches someone outside the channel's reply window. Inside it, the sender
decides per message what reaches them soonest and costs least (`RuntimeConfig.template_in_window`):

| The person | The template | Goes as |
|---|---|---|
| wrote within the window | in review (PENDING) | free-form: the same words and buttons, now |
| wrote within the window | approved, marketing | free-form (`cheapest`): it costs less |
| wrote within the window | approved, utility | the template (`cheapest`): same price, volume tiers |
| we can't know (an address nobody owns yet) | in review | free-form first, the template its fallback |
| we can't know | approved | the template |
| known, outside the window | any | the template (held while in review) |

`free_form` sends approved ones free-form too; `template` keeps approved ones as templates. A
free-form try the channel refuses (the window was closed after all) dies and its template goes
in its place. Templates with a link button, a header image or a one-time code are always sent
as templates. A delivered free-form message to an address nobody owned also shows whose it is
(the receipt names their phone and BSUID), and their conversations join (identity.adopt).

Why `cheapest` turns only marketing ones (WhatsApp, Meta's pricing, "Upcoming pricing updates
for Meta Business Agent, service and utility messages"): from October 1, 2026 every delivered
message is charged per message: a free-form (service) message at the market's utility rate,
without volume tiers; utility templates inside the window at the utility rate, with tiers;
marketing templates at the higher marketing rate. Messages in a free entry point window (from a
click-to-WhatsApp ad) are free.

