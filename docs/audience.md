# Audience: whom something is for

Experimental, since v0.88.0 (`meydan.audience`; extra `runtime`).

An **audience** is a named question an app asks its own data about its people: "everyone taking
part in this event", later "those who lost their first match", "those with nothing on between
14:00 and 16:00". The app writes how it is answered; meydan gives every audience the same shape,
so the same code (a send, a count on a screen, an agent's tool) works with any of them.

```python
from pydantic import BaseModel
from meydan.audience import Audience, Audiences, Member, reachable


class EventParams(BaseModel):
    event_id: int


def participants(conn, p: EventParams):
    rows = conn.execute(
        select(entries.c.actor_id, entries.c.first_name, entries.c.id).where(
            entries.c.event_id == p.event_id
        )
    )
    return [Member(r.actor_id, r.first_name, {"entry_id": r.id}) for r in rows]


PARTICIPANTS = Audience(
    "app.event.participants",
    "Participants",
    resolve=participants,
    params=EventParams,
    description="Everyone registered for the event.",
)
audiences = Audiences([PARTICIPANTS])

people = audiences.members(conn, "app.event.participants", {"event_id": 7})
now = reachable(conn, tables, runtime.rules, people)
now.count("open"), now.count("closed"), now.count("never")
```

## Resolved when asked, never stored
An audience is not a list. People join and leave, matches end, so it is answered each time it
is asked. A count shown a minute ago may differ from the people a send reaches a minute later:
whatever acts on an audience resolves it again as it acts and keeps the people it acted on, as
they were then (the same rule marketing platforms follow: membership is checked at send time).

`members` returns each person once (the first time the app named them), in the app's order, and
checks the parameters against the audience's model (a pydantic `ValidationError`); an audience
without a model takes none.

## A member
`Member(actor_id, name, data)`: the person, how to address them (a first name), and what the app
needs about them where it acts (`data`: an entry's id, a team, a group). `data` is where an
audience carries the person's relation to what it is about, for messages that use it.

## Who we may write to now
`reachable(conn, tables, rules, members, channel=None)` says, in one query, where each member
last wrote to us and whether their reply window is open:

| status | means |
|---|---|
| `open` | free-form messages reach them now (inside the channel's reply window) |
| `closed` | only what the channel allows outside it (on WhatsApp: an approved template) |
| `never` | they never wrote to us: nothing can reach them on a channel that needs them to start |

Each `Reachable` carries the `Reach` (conversation, our endpoint, their address), so a send needs
no second lookup. `meydan.runtime.reach.reach_many` is the same for any list of actors.

## Attributes and conditions (since v0.90.0)
An audience may name what it knows about each person: **attributes** (their status, whether they
have a partner, their level, their group). Each member carries its value under the attribute's
key in `data`: one value, or a list (someone in two groups). An attribute lists its known values
in order (`Value(key, label)`), or none when members carry free answers. Attributes that depend
on the parameters (an event's own questions) are given as `(conn, params) -> list`.

```python
TEAM = Attribute("team", "Partner", (Value("yes", "Has one"), Value("none", "None yet")))
Audience("app.event.participants", "Participants", resolve=participants, params=EventParams,
         attributes=[TEAM, Attribute("level", "Level")])

audiences.members(conn, name, params, where=[Condition("team", ("none",)),
                                             Condition("level", ("Beginner", "Intermediate"))])
audiences.members(conn, name, params, only=[ada, ben])  # picked by hand
audiences.facets(conn, name, params)  # each attribute's values and how many have each
```

- **Conditions** are data (`to_dict`, `from_dict`): a screen or an agent puts them together, and
  whatever acts keeps the ones it used. Values of one condition are alternatives (or); all
  conditions must hold (and); `negate=True` keeps those with none of the values.
- A condition on an attribute the audience doesn't have, or with a value it doesn't know, is
  refused (`ValueError`): a typo never quietly reaches nobody, or everybody.
- `only` keeps the people someone picked, in the audience's order; with conditions, both apply.
- `facets` counts each value among everyone in it now, or among `members` you pass (the counts
  after other conditions): known values first in their order, also those nobody has.

Conditions are checked on the resolved members, in the app's process: right for the hundreds of
people an event has. An audience of many thousands would push them into its query.

## Not here (yet)
- **Combining audiences**: in or not in another audience.
- **Partitions**: one audience split by an attribute (group A, B, C), one variant per part.
- **Caps**: how many messages one person gets is the sender's rule, not the audience's.
