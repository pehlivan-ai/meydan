# Network

Experimental and optional. `meydan.network` keeps who is tied to whom, and how. Nothing in meydan's core uses it: an app that wants it adds its table and builds a `Network`; an app that doesn't never has it.

## What it is for

It is one of the pieces that help an app **observe** its growth structure: who came through whom,
which invitations were answered and how, where the network grows and where it stops.

It describes, it does not prescribe. A tie records something that happened; meydan attaches no
judgement to it (a "good" tie, a "strong" connector, a score). The shape of the network (which
kinds there are, how ties are drawn) and these pieces themselves have **not been measured** yet:
nothing here claims that the network predicts or causes anything. Measures come later, from data,
and stay the app's.

## What a tie is

A **tie** is one directed, typed fact between two people:

- Ada invited Ben to an event.
- Ben asked to hear more about it.
- Ben said he isn't interested.
- Ada and Ben came together.

Ties are append-only. A later tie says what changed; nothing is edited or deleted, so the network
is also its own history.

A tie starts at a person (an actor). It ends at a person, or at an address until that address
belongs to someone (the number Ada gave for Ben). Reads follow an address to whoever owns it now
through identity claims, so a tie made before Ben wrote to us is his once his number is.

| Field | What it holds |
|---|---|
| `from_actor` | who the tie starts at |
| `kind` | the app's word: `invited`, `interested`, `not_interested`, `came_with` |
| `to_actor` / `to` | the person it ends at, or the address it was made to |
| `subject` | what it is about, the app's reference: `event:<id>` |
| `source` | where it comes from: `seat:<id>`, `expectation:<id>` |
| `data` | anything else the app keeps with it |

## Meaning stays with the app

meydan writes and reads ties. What they mean belongs to the app:

- whom not to ask again
- whom to suggest
- who someone's people are

Those are the app's queries over the network, not rules built into meydan:

```python
net = Network(tables, define_tables(metadata))

net.tie(conn, ada, "invited", to=Address("tel", "+905550000000"), subject="event:42")
net.tie(conn, ben, "not_interested", to_actor=ada, subject="event:42")

if net.tied(conn, kind="not_interested", from_actor=ben):  # the app's rule
    ...
net.neighbors(conn, ada, kind="invited")  # the people Ada invited
```

`ties` filters by kind, direction, subject and time. `to_actor` also finds ties made to an address
the person owns now. `to` also finds ties made to that address's owner.

Every tie is a fact on the bus (`network.tied`) in the same transaction.

## Views of the same network

A person's **circle** (the people they know and trust) reads the same ties.

**Growth loops are the apps'.** meydan defines no loop: each app designs its own (who is asked,
when, how an invitation travels, what an answer means) out of the primitives it already has:
parties and their doors for invitations, touchpoints for the words, expectations for the answers,
and the network to record and observe what happened. Different apps will find different loops;
when one turns out to be shared by several, it can become a meydan piece then.

## Tables

`define_tables(metadata, prefix="meydan_", name="network_ties")` puts the ties table on the app's
metadata. It refers to meydan's actors.
