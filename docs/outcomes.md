# Outcomes (`meydan.outcomes`)

**Status: experimental.** It may change as the first apps use it. Extra: `runtime`.

An **outcome** is something someone reached: a trial lesson booked, a fee paid, a child's first
lesson, a parent who found the right place, a member who came back after a year. An outcome
holds **for someone**, and the same thing that happened can be a different outcome for each one
it touches. The business's outcomes are **conversions**: the only ones marketing may use.
A person's outcomes are outcomes just as much, and so are those of anyone else the app names.

Most systems count only what the business reached. meydan keeps whom each outcome is for, on
purpose: value is made on both sides of an exchange, and an app (or, later, a person's own agent)
should be able to see the person's side as clearly as the business's.

```
 the app's fact                rules (the app's)                    outcomes (one per owner)
 ──────────────                ─────────────────                    ────────────────────────
 "app.enrolled"  ──►  @outcomes.on("app.enrolled")  ──┬─► Conversion  the business  ₺1500
 (meydan.bus)                                         ├─► Outcome     the student   started lessons
                                                      └─► Outcome     the parent    found a place
                                                                │
                              each new one: the fact "outcome.reached"
                                                                │
                                  journeys · marketing · the app's own subscribers
```

## What it promises

For the people building an app and for the coding agents helping them. These hold for as long
as this part keeps its version line; a change to one is a breaking change in the changelog.

| Promise | How |
|---|---|
| Every outcome says whom it is for | `Owner.actor(id)` (meydan's actors: person, agent, org) or the app's own kind (`Owner("app.student", "42")`); there is no outcome without one |
| A conversion is the business's, never a person's | `Conversion` is its own type; an actor-owned conversion whose actor is a `person` is refused (`OutcomeError`; from a fact: dead at once with the reason) |
| Only conversions are marked for marketing | the `conversion` column is set by the type, never by a flag the app passes: a person's outcome can't reach an ad network by mistake |
| One fact can be the outcomes of several owners, together | the rules of a fact run in one transaction: its outcomes are kept all together or not at all |
| Kept once | one outcome per (source, name, owner): a fact delivered again, or the same key recorded twice, makes nothing new |
| Whoever cares hears of each new one | `outcome.reached` on the bus, in the same transaction (subject: the outcome's id; data: `name`, `conversion`) |
| Outcomes never leave the system | the table is `personal` (`meydan.data`): no simulation or audience gets its rows |

## The app's side

```python
from meydan import outcomes as oc
from meydan.outcomes import Conversion, Outcome, Outcomes, Owner

tables = oc.define_tables(metadata)  # on the app's metadata; the app's migrations create it
outcomes = Outcomes(engine, runtime_tables, tables)


@outcomes.on("app.enrolled")  # a fact of the bus
def enrolled(fact):
    yield Conversion(
        "app.enrolled",
        Owner.actor(fact.data["business"]),
        value=Decimal(fact.data["fee"]),
        currency="TRY",
    )
    yield Outcome("app.started_lessons", Owner("app.student", fact.data["student"]))
    yield Outcome("app.found_a_place", Owner.actor(fact.data["parent"]))


@outcomes.on("app.trial_booked")
def booked(fact, conn):  # a second argument: the transaction, to look something up
    ...


runtime = Runtime(..., subscribers=[*outcomes.subscribers(), ...])  # rules first, then this
```

- **Names** are the app's words, its name first (`"app.enrolled"`), so names of different apps
  never clash.
- **A rule** returns one outcome, a list, yields them, or returns `None` when a fact makes none.
  Several rules may take the same fact; all of them run together.
- **Where it happened**, without a fact: `outcomes.record(conn, *outcomes, source="trial:<id>")`
  in the caller's transaction (a tool that books, a payment that came in). `source` is the app's
  key for what made them.
- **About whom**: `about=` when an outcome concerns someone other than its owner. The
  business's conversion is about the person who booked: that is how marketing finds where they
  came from.
- **When**: `at=` if the app knows it; otherwise the fact's time, or now.
- **Value**: `value=` (a `Decimal`) with its `currency` (ISO 4217), or neither. What a value
  means is its owner's: money for the business; for a person, the app decides whether it counts
  one at all.
- **Reading**: `outcomes.of(conn, owner, names=...)` (what one owner reached, oldest first) and
  `outcomes.from_source(conn, source)` (everything one fact made, for every owner).

## Whose outcome is it

When you add a fact, ask who reached something in it, not only whether the business did. A
booking is the business's conversion, and it may also be the parent's "found a time that fits".
A payment is the business's; the term it pays for may be the student's. Leaving a side empty is
honest: a fact that made only the business's outcome says so, and that is worth seeing.

Owners that are not actors (a student the app keeps in its own records, not someone who writes
to it) take the app's own kind: `Owner("app.student", id)`. meydan checks a conversion against
its actors; for the app's own kinds, keeping a person's outcome out of conversions is the app's.

## Errors

A rule's mistake (a person's conversion, a value without its currency, something that is not an
`Outcome`) is the app's to fix, not the database's to retry: its fact goes **dead at once** with
the reason (`meydan.bus`: `PermanentError`), and none of that fact's outcomes are kept. Anything
else a rule raises (a lookup that failed) is retried with the bus's backoff.

## Why this shape

- **Deriving records from facts** is the *process application* of event-sourcing libraries
  (eventsourcing's `ProcessApplication`: a policy per fact, its results written atomically with
  what keeps them once). meydan's bus delivers at least once, so here the outcome's own key
  (source, name, owner) is what keeps it once.
- **Two sides**: value is made in use and on both sides of an exchange (service-dominant logic,
  Vargo & Lusch 2004; transformative service research on the well-being of both sides).
  Optimising only what the business can measure drifts from what people get (Besbes, Kanoria &
  Kumar 2024, *The Fault in Our Recommendations*, arXiv:2405.03948). Keeping the person's
  outcomes beside the business's is what lets an app see that drift.
- **Conversions as a type**, not a flag: the rule "a person's outcome never goes to an ad network"
  is held by the type, so it can't be broken by forgetting it.

## Not here yet

- **Journeys**: an app's readings of outcomes as paths (one, several or none; forking; by an
  ad, a branch, anything the app says).
- **Marketing** (`meydan.marketing`): where someone came from, what was spent, conversions sent
  back to ad networks, return on ad spend. It takes conversions from here; it never reads a
  person's outcomes on its own.
- **Value over time**: what an owner's outcomes are worth over a period (a lifetime value).
