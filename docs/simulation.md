# Simulation

Experimental: the first parts exist (`meydan.data`, and `meydan.sim`'s `Sandbox` and `fill`, since
0.62.0); the rest is proposed. This page names the kinds of simulation an app on meydan can run, so
that apps, developers and meydan use the same words. The code follows, one kind at a time, when an
app needs it.

There are three kinds. Two are fully synthetic and hold nothing about anyone. The third works
against the structure of real data without reading or writing it, and is experimental.

| Kind | Data | Kept | In one line |
|---|---|---|---|
| [`sandbox`](#sandbox) | synthetic | no | A fresh world for one run, then gone |
| [`population`](#population) | synthetic | yes, and it grows | A synthetic population that lives on and grows between runs |
| [`gated`](#gated) | real structure, behind its gates | no | Develop against real parts without reading or writing them. Experimental |

## Why

- **Development without a privacy bottleneck.** A test on the live catalog is a command, not a
  permission request, because what crosses is marked in code, limited by the database and
  checked before each run. The tests that matter are run often instead of rarely.
- **Persona runs on what is true today.** Personas with a job to be done meet the real events,
  dates and counts; a change is compared before and after on the same catalog. Persona scores
  are relative (see the persona notes below), so the same persona model compares two runs.
- **Rehearsal.** What the agent will say about a new date or rule, before a person asks.
- **It scales with the catalog.** Many events with details that change every day outgrow
  written test data; the live catalog does not.
- **Proof.** Every run records that its role read exactly the plan.

## The rule: synthetic by default

- **A run that names no kind is a `sandbox`.** A missing setting never reaches real data.
- **Effects are off by construction.** A simulation's environment is `sim`: the runtime refuses
  to wire a real channel sender, a payment provider, a bridge, push notifications or a relay, and
  the vault refuses to unseal. A real credential in the environment stops the run before it
  starts.
- **Personas are always synthetic.** A persona never stands in for a real person and never
  carries a real person's words.
- **Real data is reached only through `gated`**, never as a side door of the other two. The one
  exception is what the app itself marks as catalog for simulations (below): what it already
  tells anyone who asks.

A synthetic world holds nothing about anyone, so it may run anywhere: a laptop, CI, a job VM, a
cluster.

## `sandbox`

- **What:** a world built from the app's migrations and filled by the app's generator, with
  personas who write to the agent. It lives for one run and is dropped.
- **Why:** the shortest loop between changing a prompt, a tool or a rule and seeing what the
  agent does, and the place where scenarios run as tests.
- **When:** while writing an agent; on every push in CI (scenarios checked from the tables and
  the outbox, never from the agent's own words; a failed check fails the build); before a
  campaign, with many personas at once to see limits and cost.
- **Settings:** personas (role, first contact or not, inside or outside the 24-hour window), the
  clock, how many at once, a real model or a fixed fake. Where it runs: on the machine, or one job
  per run.
- **How:** `meydan sim sandbox [--persona <file>] [--suite <name>] [--personas N]`, scenarios on
  `meydan.eval`.

## `population`

- **What:** a fully synthetic population with its own database. Its people arrive, ask, register,
  pay, invite each other, wait and give up, and keep their state between runs. Each run starts a
  world from the population as it is now; what happens in it is written back, so the population
  grows.
- **Why:** some rules only show their effect across many people and many days: waitlists,
  capacity, reminders, matching, invitation loops, group planning. And a population that has
  lived through many runs is a better test bed than one made up for a single run.
- **When:** before launching a mechanism that depends on many people, and to watch how a change
  plays out over weeks in minutes (meydan's `Clock`, run fast).
- **Settings:** how many people, how fast time runs, which rules or variants are live. A world
  can be kept still at a moment and cloned, to compare two variants from the same start (on
  Postgres 18 a template copy, near instant with `file_copy_method = clone` on a filesystem with
  reflinks).
- **How:** `meydan sim population up|run --days 30|branch|down`. The population database
  (`<app>_sim_population`) outlives every run. Long or parallel runs go to a cluster when a job
  is not enough.
- **Later, as a part of its own: segments.** Groups of personas drawn from common patterns
  (how people arrive, what they ask, how they decide), so a population can be composed from
  segments instead of written persona by persona. Not designed yet.

## `gated`

**Experimental.** It moves forward only as data security is tracked step by step, and nothing in
it is promised yet.

- **What:** a simulation that runs against the **structure** of the app's real data and the
  **gates** that protect it (data classes, access rules, roles, the interfaces to other systems),
  so that real parts can be developed and checked safely, without their contents being read or
  written.
- **Why:** synthetic data cannot show where the real system differs from the one the developer
  imagines: a rule that never fires on real shapes, a role that sees more than it should, an
  agent whose answers disagree with what the live catalog holds.
- **What it may never do:** read a personal or secret value; write anything to the live system;
  keep what it saw after the run. What crosses a gate is what the gate's policy allows (a shape,
  a count, a yes or no), and every crossing is recorded.
- **How:** not decided. It is built on the data classes and environments below, and on the
  planned gate at the model's door ([privacy.md](privacy.md#planned)).
- **Research:** researchers who want to work on this side are welcome to write to
  **selam@pehlivan.ai**.

## Marking what may cross

Nothing of the live system enters a simulation unless the app marks it, in code, next to the
table (`meydan.data`, the way PostgreSQL Anonymizer keeps masking rules in the schema):

```python
from meydan import data

facts = Table("facts", md, ..., info=data.catalog(sim=True))
events = Table("events", md, ..., info=data.catalog(sim=True, where="visibility = 'public'"))
entries = Table("entries", md, ..., info=data.personal(sim=data.counts("event_id", "status")))
Column("updated_by", ForeignKey("people.id"), info=data.personal())  # held back when it crosses
```

- **Four classes**: `personal`, `catalog`, `operational`, `secret`. Every table has one;
  `assert_classified` fails on a table without.
- **Only catalog rows cross**, and only when marked. A personal table offers at most its counts
  (the app makes synthetic people from them); so does an operational one (`operational(sim=
  counts("event_id", "provider"))`: which events are paid, the app sets up a stand-in provider
  without keys). Secrets never cross and are never counted.
- **`plan(metadata, "sim")`** lists what would cross and refuses a plan that could carry a
  person out: a shared row that points at a table that stays, through a column that is not held
  back.
- **The database holds the plan too.** `grants(plan, metadata, role)` is the SQL for a role that
  may read exactly the crossing columns (and of a counted table only the columns it is counted
  by); the simulation connects as that role, so a mistake in code meets a refusal from Postgres.
- **And it is checked, not assumed.** Postgres refuses by default; a role reads more only
  through a few doors (superuser, ownership, a role membership such as `pg_read_all_data`, a
  grant to it or to PUBLIC, a SECURITY DEFINER function). `audit(conn, plan, role)` asks Postgres
  about each and lists every readable column outside the plan; run it after `grants` and before
  every run, so a grant someone adds later stops the next run instead of leaking into it.
- **Kept on every deploy, opened only for a run.** `sync_role(conn, plan, metadata, role)` makes
  the role (without a sign-in), grants exactly the plan and audits it; the app runs it as the
  database's owner after its migrations, so a class changed in code is held by Postgres on the
  next deploy and nobody runs a setup by hand. To read the live catalog, whoever runs the
  simulation makes a random password and `open_role` lets the role sign in with it for a while
  (Postgres's `VALID UNTIL`; audited first); `close_role` ends it after the run. No password is
  stored anywhere. From a shell, as the owner:

  ```
  python -m meydan.cli data sync --metadata app.models:Base.metadata      # the deploy step
  python -m meydan.cli data open --metadata app.models:Base.metadata --minutes 60 < password
  python -m meydan.cli data close
  ```
- A marked table crosses into a `sandbox` by default. People never do, not even pseudonymized:
  pseudonymized data is still personal data, and synthetic data is not anonymous by itself.

## Persona notes

LLM-played users are not people: across published studies they are more polite and ask more
than people do, end conversations early, and the same agent scores differently by which model
plays the user. Treat a persona's score as relative: keep the persona model fixed and recorded,
compare variants under the same model, check outcomes in the tables before ratings, and write
personas terser and less patient than a model's default.

## How an app supplies a world

- **Copy:** the app's database is its system of record. A synthetic world is a database built
  from its migrations and filled by its generator.
- **Seam:** the app reads its facts from another system behind an interface. A synthetic world is
  a synthetic implementation of that interface. meydan never holds that other system's live
  credentials in a simulation.

## What an app declares

- **Data classes** for its own tables (`personal`, `catalog`, `operational`, `secret`); meydan
  declares its own. A table without a class fails a test.
- **A generator** (copy) or **a synthetic implementation** (seam).
- **Personas:** a file each, with role, profile, goal and the settings a run may change.
- **Checks:** what must be true in the tables after a scenario.

## Where results go

A simulation's turns, costs and failures are recorded by `meydan.observe` as in production, with
the run, the kind, the scenario and the persona as extra dimensions. Developers build their own
pages on them, the way an ops console is built on production's.

## What it is built on

| Part | Status |
|---|---|
| Data classes (`meydan.data`), what crosses (`plan`), held by the database (`grants`), checked (`audit`) | experimental, 0.62.0 (`audit` 0.63.0, `sync_role` / `open_role` 0.64.0) |
| A sandbox database and copying into it (`meydan.sim.Sandbox`, `fill`) | experimental, 0.62.0 |
| Environments (`prod`, `sim`, `dev`, `test`) that switch real effects off | planned |
| Field marks, a gate at the model's door, `assert_private` ([privacy.md](privacy.md#planned)) | planned |
| `Clock` with an injectable source | available |
| `meydan.eval` (scenarios on Pydantic Evals) | available |
| `meydan.observe` (turns, usage, failures) | available |

## Open

- Whether a population's personas are played by one model each or one model for all.
- How a population database follows the app's schema when it migrates.
- Which cluster, when one is needed: a lightweight Kubernetes (k3s) fits meydan's scale better
  than a full one.
