# Marketing (`meydan.marketing`)

**Status: experimental.** Extra: `runtime`. Today: WhatsApp's ad clicks and Meta's Conversions
API for business messaging. Other encounters and networks come as their own parts beside these.

A business meets people in many places before they ever write: an ad, a website, a poster, a friend.
What they come to is known later, and somewhere else. This part ties the two together, so that the
networks learn who is worth reaching and the business sees what brought them.

```
 message.ingested ──► Encounters   where they met the business (ad, click id), kept with the person
                                                        │
 outcome.reached ───► Signals      a conversion ──► the person's latest click there ──► each network
 (conversions only)                sent · skipped (no click, no person) · expired · failed
```

| Word | Means |
|---|---|
| **encounter** | Someone met the business somewhere, outside the app. Most never write. One that did is tied to them by proof (a click id in their message), never by likeness |
| **outcome** | What it came to ([outcomes](outcomes.md)). Knows nothing of where they came from |
| **signal** | A conversion told to a network. What leaves the house, and only that |

Encounters are kept as they were, with their time. Which one gets the credit is a reading made later,
so changing your mind about it loses nothing.

## The app's side

```python
from meydan import marketing
from meydan.marketing import Encounters, MetaConversions, Signals

mt = marketing.define_tables(metadata)  # <name>_encounters, <name>_signals; the app's migrations
encounters = Encounters(engine, runtime_tables, mt)
meta = MetaConversions(
    send={
        "app.trial_booked": "LeadSubmitted",
        "app.attended": "QualifiedLead",
        "app.enrolled": "Purchase",
    },
    dataset_id=env.meta_dataset_id,  # the WhatsApp Business Account's dataset
    access_token=env.meta_capi_token,  # whatsapp_business_management + ..._manage_events
    whatsapp_business_account_id=env.waba_id,
)
signals = Signals(engine, outcomes, encounters, mt, to=[meta])
runtime = Runtime(..., subscribers=[*encounters.subscribers(), *signals.subscribers(), ...])

await (
    signals.missing()
)  # {"meta": ["The token lacks whatsapp_business_manage_events: turn it on ..."]}
```

Choose the networks in `to`. Each is told the conversions it takes, in its own words; one that fails
or is not set up yet never holds up another.

**Which event for which conversion.** A network looks for more people like those you tell it about, so
name an event for what it is. Tell the one that is closest to what you want and still happens often
enough to learn from; move down the path as numbers grow.

## A network of your own

What is particular to a network is behind `Network` (`meydan.marketing.networks`). Write one when
yours is not here; the queue, the retries, telling once and what became of each stay meydan's.

| It answers | Meta's answer |
|---|---|
| `events`: which conversions, under which name | its messaging events; a name it does not take fails at start |
| `network`: whose clicks it knows | `"meta"`, by `ctwa_clid` |
| `event_window`, `click_window`: its time limits | seven days for the event; none for the click |
| `ready`, `missing()`: what it needs | account, token and its permissions, dataset |
| `send(signal)`: its answer, or `SignalError` (worth trying again or not) | accepted, refused with the reason, busy |

## What it promises

| Promise | How |
|---|---|
| Only the business's conversions go, and only those the app maps | `Signals` takes `outcome.reached` only when it is a conversion a network is to be told (`send`) |
| Nothing about the person but the click goes | the event carries the account and the click id (`ctwa_clid`); no phone, no email. A conversion with no click before it is not sent (`skipped`) |
| Each conversion goes once | `event_id` is the outcome's id (Meta takes the same event once), and what happened to it is kept, one row per conversion and network |
| One network never holds up another | every network gets its turn before an error is raised; a retry tells only those not told yet |
| What is missing can be asked | `signals.missing()`: each network says what it still needs and where a person turns it on; never with a secret |
| Nothing is lost while a network is not set up | without a dataset, a token or an account the signal waits (`wait_s`) and goes once they are given; one older than the network takes is let go (`expired`) |
| A refusal is seen, a hiccup is tried again | a 4xx is kept as `failed` with Meta's code and dead on the bus; a 429, a 5xx or a transient error is retried with the bus's backoff |
| An event Meta would refuse fails at start | the names in `send` are checked against Meta's messaging events when `MetaConversions` is built |
| Encounters and signals never leave the system | both tables are `personal` (`meydan.data`) |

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
- **A minute behind** (`delay_s`): the encounter is kept by another subscriber, and a booking can
  follow its message within seconds.

## Not here yet

Encounters on a website; attribution (which encounters led to an outcome, read in more than one way);
spend and return on ad spend; other networks (Google, TikTok); Instagram's and Messenger's referrals;
sending without a click id (hashed contact details: a consent question for the app first); consent
carried with the event; audiences built from conversions.
