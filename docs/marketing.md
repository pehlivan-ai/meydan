# Marketing (`meydan.marketing`)

**Status: experimental.** Extra: `runtime`. Today: WhatsApp's ad clicks and Meta's Conversions
API for business messaging. Other channels and networks come as their own parts beside these.

What is particular to an ad network lives here, and only here. It takes its inputs from the rest
of meydan: messages for where someone came from, and the business's conversions
([outcomes](outcomes.md)) for what they came to. It never reads a person's own outcomes.

```
 message.ingested ──► Clicks   the referral a message carried (ad, ctwa_clid), kept with the person
                                                   │
 outcome.reached ───► Signals  a conversion the app maps ──► the person's latest click ──► Meta
 (conversions only)            sent · skipped (no click, no person) · expired (too old) · failed
```

## The app's side

```python
from meydan import marketing
from meydan.marketing import Clicks, MetaConversions, Signals

mt = marketing.define_tables(metadata)  # <name>_clicks, <name>_signals; the app's migrations
clicks = Clicks(engine, runtime_tables, mt)
meta = MetaConversions(
    dataset_id=env.meta_dataset_id,  # the WhatsApp Business Account's dataset
    access_token=env.meta_capi_token,  # whatsapp_business_management + ..._manage_events
    whatsapp_business_account_id=env.waba_id,
)
signals = Signals(
    engine,
    outcomes,
    clicks,
    mt,
    meta,
    send={
        "app.trial_booked": "LeadSubmitted",
        "app.attended": "QualifiedLead",
        "app.enrolled": "Purchase",
    },
)
runtime = Runtime(..., subscribers=[*clicks.subscribers(), *signals.subscribers(), ...])
```

## What it promises

| Promise | How |
|---|---|
| Only the business's conversions go, and only those the app maps | `Signals` takes `outcome.reached` only when it is a conversion named in `send` |
| Nothing about the person but the click goes | the event carries the account and the click id (`ctwa_clid`); no phone, no email. A conversion with no click before it is not sent (`skipped`) |
| Each conversion goes once | `event_id` is the outcome's id (Meta takes the same event once), and what happened to it is kept, one row per conversion and network |
| Nothing is lost while the network is not set up | without a dataset, a token or an account the signal waits (`wait_s`) and goes once they are given; one older than the network takes is let go (`expired`) |
| A refusal is seen, a hiccup is tried again | a 4xx is kept as `failed` with Meta's code and dead on the bus; a 429, a 5xx or a transient error is retried with the bus's backoff |
| An event Meta would refuse fails at start | the names in `send` are checked against Meta's messaging events when `Signals` is built |
| Clicks and signals never leave the system | both tables are `personal` (`meydan.data`) |

## Meta's side

From Meta's guide, *Conversions API for Business Messaging*:

- The dataset is the WhatsApp Business Account's: `POST /{waba_id}/dataset` creates it or returns
  the one there is (`GET` reads it). The app does this once; meydan does not create objects at
  Meta on its own.
- The token needs `whatsapp_business_management` and `whatsapp_business_manage_events`.
- Events: `Purchase`, `LeadSubmitted`, `QualifiedLead`, `InitiateCheckout`, `AddToCart`,
  `ViewContent`, `OrderCreated`, `OrderShipped`, `OrderDelivered`, `OrderCanceled`,
  `OrderReturned`, `CartAbandoned`, `RatingProvided`, `ReviewProvided`. Meta asks that they stand
  for what happens in the conversation, not on a website.
- An event's time is at most seven days back, so tell an outcome soon after it happened. How long
  ago the click was does not matter: a trial booked today and attended ten days later both go with
  the same click. Whether Meta credits the ad for a late one is its own report's matter; the app's
  outcomes and clicks keep the connection for as long as it keeps the person.
- These limits are a network's own (`MetaConversions.event_window`, `click_window`), not
  `Signals`': another network brings its own.
- `test_event_code` (Events Manager's *Test events*) shows events without counting them.

## Why this shape

- **The click is kept where the message is**: Meta asks the business to keep the click id with
  the conversation and send it back with a conversion. Keeping it with the person (through
  meydan's identities) finds it again when the conversion comes from a later message or another
  process.
- **The bus is the outbox**: a signal is a subscriber of `outcome.reached`, so it gets the bus's
  at-least-once delivery, backoff and dead letter; its own table says what became of each one.
- **A minute behind** (`delay_s`): the click is kept by another subscriber, and a booking can
  follow its message within seconds.

## Not here yet

Spend and return on ad spend (reading what each ad cost), other networks (Google, TikTok),
Instagram's and Messenger's referrals, sending without a click id (hashed contact details: a
consent question for the app first), audiences built from conversions.
