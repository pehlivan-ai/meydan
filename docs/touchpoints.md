# Touchpoints: the moments an app speaks to people

Experimental, since v0.60.0 (`meydan.touchpoints`).

A business meets people at moments that come back again and again: a reminder the day before, a
spot that opened, an invitation, a payment that came in, a renewal due. At each it says the same
thing, with a few blanks filled in, and often asks for a decision. A **touchpoint** is that
moment written once, by the app, for every channel:

- its **words** in each language, with `{{named}}` blanks (and an example for each), or
  `{{1}}`, `{{2}}`, … for a template approved at Meta with numbered parameters (one kind per
  touchpoint, numbered from 1 without gaps: checked when the app starts, since v0.95.0);
- a **picture** above the words when its words say `header="image"`: a different one each time,
  given to `message(..., media=key)` (a meydan.media key). It never goes without one, and a
  picture never goes with a touchpoint that has no image header (since v0.95.0);
- its **buttons**: the answers people may tap (`key` the app hears, `title` they see), or a
  **link** that opens a page;
- its **category** (utility, marketing, authentication) and its **purpose**, in plain words.

## One touchpoint, a route per channel
A touchpoint says the same on every channel. How it travels is the channel's **route**:

| Channel | Route |
|---|---|
| WhatsApp, inside the person's 24-hour window | free-form: its words and buttons |
| WhatsApp, outside the window | its **template**: the touchpoint's copy that Meta reviewed |
| A channel without templates (no reply window) | free-form, always |

The runtime's sender picks the route for each message ([templates](templates.md), "Inside the
window"): sooner, and cheaper where it can be. The app never writes the same words twice.

```python
from meydan.touchpoints import Button, Touchpoint, Touchpoints, Words

SPOT = Touchpoint(
    "spot_open",
    "utility",
    purpose="a spot opened in a class they waited for",
    words={
        "en": Words(
            "A spot opened in {{class_name}} on {{day}}. Do you want it?",
            buttons=(Button("take", "I'll take it"), Button("pass", "Pass it on")),
            examples={"class_name": "Pilates", "day": "Tuesday 19:00"},
        )
    },
)
points = Touchpoints(tables, [SPOT])
points.sync(conn)  # the meydan_touchpoints table follows the definitions
m = points.message(
    "spot_open",
    "en",
    {"class_name": "Pilates", "day": "Tuesday"},
    answers={"take": token_take, "pass": token_pass},
)  # e.g. meydan expect payloads
```

`message` gives an Outbound that carries the words, the button titles and the touchpoint's
name, as its template when it has one (`template=None`: free-form only). The outbox keeps it
as it went, and transcripts show the touchpoint's words.

## When an external system's news brings one about
A business's own system says "someone enrolled" and the touchpoint goes: `When("enrolled")` beside it
is all there is to write ([integrations](integrations.md), "Touchpoints").

## The template is its copy
`whatsapp_payload(name, language)` is the request that creates the touchpoint's WhatsApp
template (named or numbered parameters as its words have them, the examples, quick replies and a
link button). With an image header it needs `header_handle=`: a sample picture uploaded with
Meta's Resumable Upload API, which meydan does not do. `message()` also takes `recall` and
`fallback`, as any message (docs/privacy.md). `drift(conn)` lists
where Meta's copy says something else than the touchpoint (edited at Meta, or a touchpoint
changed and not resubmitted). Meta's review status is kept as before (meydan.runtime.templates).

## One place in the database
`sync` keeps `meydan_touchpoints` equal to the app's definitions: one row per touchpoint and
language, with a digest of what it says. Rows of touchpoints the app removed stay for history.
