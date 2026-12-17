# Facts: what the agent knows, kept as data people edit

Experimental, since v0.96.0 (`meydan.facts`). Optional: an app adds its tables and builds
`Facts` if it wants.

## Data or a fact?

Two kinds of knowing, told apart by **who acts on it**:

| | Data | A fact |
|---|---|---|
| Who uses it | the app's **code**: it computes, filters, compares, draws | only the **model**: it says it, in its own short words |
| Shape | typed columns (a date, a price, a capacity, an age range) | free text, with a topic and when to bring it up |
| When it is wrong | the code refuses it (a constraint, a check) | the model says something wrong, and only that |
| Example (a club) | a class's day and time, its fee, how many places | "Beginners welcome", what happens in a trial, what to say when the price is asked |

If the app's code must act on it ("never offer this class under 6"), it is data. A fact
explains what data does not: it does not repeat a value the app already keeps as data.

## A fact

```python
from meydan import facts as fx

facts = fx.Facts(runtime_tables, fx.define_tables(metadata))  # composition root
facts.put(
    conn,
    "class:pilates",
    "level",
    "Beginners welcome.",
    say_when="when they say they never did it",
    by=manager_actor_id,
)
facts.of(conn, ["club:main", "class:pilates"])  # what the agent reads
```

- **subject**: what it is about, the app's reference `kind:key` (`club:main`, `class:pilates`,
  `event:42`). The app picks the subjects a turn is about: the business, and the class they
  asked about.
- **topic**: a short name the model reads as what it answers. Any language, spaces allowed.
- **says**: what to say, in the words the agent may use (up to 2000 characters).
- **say_when**: when the agent brings it up without being asked; empty: only when asked.
- **position**: the order within a subject.

`Fact` (a Pydantic model with described fields) is what an app puts in front of its agent: in a
tool's result, or in the turn's context. What the agent is told to do with it is the app's
prompt ("say a fact when they ask about its topic, or when its say_when happens; in your own
short words; never beyond it").

## Every change kept

`put` keeps one live row per (subject, topic) and writes a **version** for every change: what it
said from then, who changed it (`by`, an actor; None for a seed), when. Saying the same again
writes nothing. `remove` takes it away and keeps a version saying so. With `by`, an audit row
too (`fact:put:<subject>/<topic>`, `fact:remove:...`). `history(conn, subject, topic=None)`,
newest first: when the agent said something wrong, which words it read and since when.

## The team's screen

```python
app.include_router(fx.routes(facts, engine, auth), prefix="/facts")
```

`GET /facts?subject=` (all subjects when left out), `GET /facts/{subject}/history?topic=`,
`PUT /facts/{subject}/{topic}` `{says, say_when, position}`, `DELETE /facts/{subject}/{topic}`.
Reading needs `facts:read`, writing also `facts:write` (the scopes can be renamed). A change
carries the signed-in person. 422 for a fact without its reference or words, 404 for removing
one that is not there.

## Not here

- Facts per language (one language per app today).
- Review before a change goes live (a change is live at once; history says who).
- Facts in meydan's own prompts: the app decides where its agent reads them.

Both tables are classed `catalog` (meydan.data): what a business says to everyone, no person in
it, safe to copy into a simulation.
