<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/hero-dark.webp">
  <img alt="A small floating island settlement by the sea: people in small groups, their messages arcing to a shared table under an olive tree." src="docs/assets/readme/hero-light.webp">
</picture>

<h1 align="center">meydan</h1>

<p align="center">
  <em>Meydan</em> is Turkish for the town square: the open place where people meet, talk and make plans.
</p>

<p align="center">
  <img alt="version" src="https://img.shields.io/github/v/tag/pehlivan-ai/meydan?sort=semver&label=version&color=1a9e8f">
  <img alt="python" src="https://img.shields.io/badge/python-3.12%2B-3776ab">
  <img alt="license" src="https://img.shields.io/badge/license-Apache--2.0-d98b1f">
</p>

## Install

**The command**, for a person or an agent that works with a meydan app:

```
uv tool install meydan
meydan auth login --app https://app.example.com
```

The command is experimental: its commands and their output can change in each release.

If you do not have [uv](https://docs.astral.sh/uv/), one line installs both:

```
curl -LsSf https://uvx.sh/meydan/install.sh | sh                                          # macOS, Linux
powershell -ExecutionPolicy ByPass -c "irm https://uvx.sh/meydan/install.ps1 | iex"       # Windows
```

**The framework**, in the app that you build ([quick start](#quick-start)):

```
uv add "meydan[llm,runtime,api,access]"
```

## Why

You post a plan in the WhatsApp group. Everyone says that they will come. The plan does not
happen.

Nobody owns the decision. There is no deadline. When one person drops out, the plan stops.
meydan is for agents that fix this. Each person talks to their own agent over a messaging app.
One planner owns the shared decision: it proposes options, closes them by a rule, asks before it
commits anyone, and fills the place of a person who drops out.

Under the agents is the part that every WhatsApp agent needs: a runtime that receives each
message once and in order, knows who wrote it, and delivers each reply the way that reaches the
person soonest and costs least. This part is available today. The planner is on the [roadmap](#roadmap).

## Imagine you live here

<table>
  <tr>
    <td align="center" width="96"><img src="docs/assets/readme/char-you.webp" width="80" alt=""></td>
    <td>You live on this island. A small light follows you and acts for you.</td>
    <td>your <b>personal agent</b></td>
  </tr>
  <tr>
    <td align="center" width="96"><img src="docs/assets/readme/char-tune.webp" width="80" alt=""></td>
    <td>You decide how much it does alone: <i>ask me first</i>, or <i>do it</i>.</td>
    <td><b>tunable</b><br><sub>planned</sub></td>
  </tr>
  <tr>
    <td align="center" width="96"><img src="docs/assets/readme/char-garden.webp" width="80" alt=""></td>
    <td>Where you both agreed on what you want, it acts without a question. You keep this ground together, and it grows with practice.</td>
    <td><b>proactive</b>, within what you agreed<br><sub>planned</sub></td>
  </tr>
  <tr>
    <td align="center" width="96"><img src="docs/assets/readme/mod-channels.webp" width="80" alt=""></td>
    <td>You talk to it by message, as to a friend.</td>
    <td>a <b>channel</b><br><sub>WhatsApp, Telegram, Instagram</sub></td>
  </tr>
  <tr>
    <td align="center" width="96"><img src="docs/assets/readme/mod-runtime.webp" width="80" alt=""></td>
    <td>Each message reaches it once and in order. Each reply arrives.</td>
    <td>the <b>runtime</b></td>
  </tr>
  <tr>
    <td align="center" width="96"><img src="docs/assets/readme/mod-llm.webp" width="80" alt=""></td>
    <td>It thinks with a model. If one model stops, the next one answers.</td>
    <td><b>llm</b> with fallback</td>
  </tr>
  <tr>
    <td align="center" width="96"><img src="docs/assets/readme/mod-planning.webp" width="80" alt=""></td>
    <td>Your neighbors have lights too. When they must agree on a time and a place, one planner sets the table.</td>
    <td>the <b>planner</b><br><sub>planned</sub></td>
  </tr>
  <tr>
    <td align="center" width="96"><img src="docs/assets/readme/mod-instance.webp" width="80" alt=""></td>
    <td>The island is one community. Later, bridges connect it to other islands.</td>
    <td>an <b>instance</b>, later <b>peers</b></td>
  </tr>
</table>

## What meydan is

meydan is a Python framework for developing **meydan apps**.

## What is a meydan app?

A meydan app is an agentic application for coordination and planning, between personal agents
and in communities.

- A **personal agent** belongs to one person. It acts for them over a messaging channel such as
  WhatsApp or Telegram.
- A **planning agent** coordinates people, one to one and in groups. It finds partners, forms
  groups, agrees on a time and a place, and fills a place when a person drops out.
- A **community** is the people that the app serves. Each deployment of an app is one
  **instance**: one community, its own data. Later, instances become peers in a network
  (agent-to-agent, A2A messages).
- **Stakeholders** are the different kinds of people around one community or organization:
  anyone who can affect it or is affected by it. For example members, organizers, staff,
  partners and supporters. Each kind of stakeholder can have its own agent
  ([routing](docs/routing.md)).
- **Roles** say what a person may do: read conversations, change settings, manage people
  ([access](docs/access.md)).

A meydan app is light and easy to host at the edge, near its community. Docker Compose starts it
on one small machine: the app, one Postgres database and Caddy for HTTPS. The queue and the state
are in Postgres, so the app needs no message broker and no cache.

> **Status: early.** The parts marked *available* exist today. The rest is the plan in
> [docs/architecture.md](docs/architecture.md). Each release: [CHANGELOG.md](CHANGELOG.md).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/flow-dark.svg">
  <img alt="Flow: a message arrives, the runtime finds who wrote it, the agent answers, the reply is delivered." src="docs/assets/readme/flow-light.svg">
</picture>

Between messages the app sleeps. What writes the work also wakes the worker, so an answer starts
at once, and an app that nobody writes to costs its machine next to nothing
([wake](docs/wake.md)).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/wake-dark.svg">
  <img alt="Work and a wake-up are written in one transaction. The worker sleeps until the wake-up, until something comes due, until the connection is back, or for 30 seconds, and takes the work from the table itself." src="docs/assets/readme/wake-light.svg">
</picture>

### Meydan App platforms

meydan is written for one app, and also for the platform that runs many of them on the same
machines. Each app keeps its own database and sleeps until someone writes, so the processor goes
to the apps that are working. A single app pays nothing for this: there is no platform mode to
turn on ([how, and measured](docs/wake.md#meydan-app-platforms)).

*Planned:* cross-platform interoperability, so that apps on different platforms can work together.

## What's in the box

<table>
  <tr>
    <td align="center" width="33%"><img src="docs/assets/readme/mod-runtime.webp" width="112" alt=""><br><b><code>meydan.runtime</code></b><br><sub>Inbox → worker → outbox → sender, and who wrote, on Postgres</sub><br><sub>✅ available</sub></td>
    <td align="center" width="33%"><img src="docs/assets/readme/mod-channels.webp" width="112" alt=""><br><b><code>meydan.channels</code></b><br><sub>WhatsApp Cloud API, Telegram and Instagram: messages in, replies out</sub><br><sub>✅ available</sub></td>
    <td align="center" width="33%"><img src="docs/assets/readme/mod-llm.webp" width="112" alt=""><br><b><code>meydan.llm</code></b><br><sub>Models from spec strings, fallback, backpressure, retries</sub><br><sub>✅ available</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/assets/readme/mod-instance.webp" width="112" alt=""><br><b><code>templates/instance</code></b><br><sub>A working app, Compose stack, CI/CD, deploy with rollback</sub><br><sub>✅ available</sub></td>
    <td align="center"><img src="docs/assets/readme/mod-planning.webp" width="112" alt=""><br><b>planning</b><br><sub>Plan state machine, group consensus, matching, backfill</sub><br><sub>🧱 planned</sub></td>
    <td align="center"><img src="docs/assets/readme/char-garden.webp" width="112" alt=""><br><b>peers</b><br><sub>Typed agent-to-agent messages, later between instances</sub><br><sub>🧱 planned</sub></td>
  </tr>
</table>

| Module | What it does | Docs | Status |
|---|---|---|---|
| `meydan.runtime` | Stores each message once (idempotent on its id) and finds who wrote it. Holds a burst until the person has finished, then runs one turn per conversation at a time; looks at a conversation again later (a follow-up) unless the person writes first. Paces and delivers replies, retries with backoff, and stops with the reason. | [identity](docs/identity.md), [routing](docs/routing.md), [hold](docs/hold.md), [presence](docs/presence.md), [failures](docs/failures.md) | available |
| `meydan.channels.whatsapp` | WhatsApp Cloud API. Checks the signature, reads webhooks, sends text, templates, map pins, choices, contact cards, images and link buttons from the number that the person wrote to. | [bring-up](docs/bring-up.md) | available |
| `meydan.channels.telegram` | Telegram Bot API. Bots as endpoints, long polling, text and inline buttons. | [telegram](docs/telegram.md) | available |
| `meydan.channels.instagram` | Instagram direct messages to a professional account: text, quick replies, reads. The person writes first, and there are no templates. | [instagram](docs/instagram.md) | available |
| `meydan.channels.email` | DNS checks for your own mail addresses (MX, SPF, DKIM, DMARC). | [endpoints](docs/endpoints.md) | available |
| `meydan.runtime.templates` | Keeps the state of each message template (review, pause, category, quality). The sender sends, holds or stops by that state. | [templates](docs/templates.md) | available |
| `meydan.runtime.expect` | Asks with buttons and waits for the answer (invites, confirmations). Checks who pressed, and when. | [expect](docs/expect.md) | available |
| `meydan.runtime.endpoints` | Your own numbers and mail addresses, and their health. | [endpoints](docs/endpoints.md) | available |
| `meydan.agent` | Pydantic AI adapter: tools, history from the transcript, a time limit, usage records. Tool results that say what their fields mean, and a test that nothing the model reads is undescribed. | [tools](docs/tools.md) | available |
| `meydan.timing` | When the agent writes: after each message, the person's and its own, send now or wait, until when and why. The app says its ways to wait in plain words (`Timing(model, [reply_after(...), follow_up_after(...)])`; meydan suggests no set, docs/timing.md has an example); one knob (`patience`), follow-ups on or off, and switched from the environment without a release (`Timing.from_env`). | [timing](docs/timing.md) | experimental (`runtime`, `agent`) |
| `meydan.reply` | A reply as bubbles, then attachments (a map pin, a photo, a contact card, a link button, choices). The model names a thing, and your code finds it. The shape is checked where the model makes it. | [reply](docs/reply.md) | available |
| `meydan.media` | Files that you send, kept once by their SHA-256, in a store that you choose (Postgres by default). | [media](docs/media.md) | available |
| `meydan.speech` | Voice messages: written down as they arrive, so every agent and the team read them; or heard by a model that hears. A recording is converted when the model needs it. | [media](docs/media.md#voice-messages-meydanspeech) | experimental (`llm`, `speech`) |
| `meydan.tools` | The tool contract: the person comes from the channel, never from the model. | `meydan.tools` docstring | available |
| `meydan.llm` | Models from spec strings (`openrouter:…`, `vertex:…`, `vertex-openai:…`), a fallback chain, a concurrency limit per provider, one retry layer, one setting for how much the model thinks. | [llm](docs/llm.md) | available |
| `meydan.clock` | The one place that converts time and writes dates for people. | `meydan.clock` docstring | available |
| `meydan.observe` | One record per turn and per model call (time, tokens, cost). Read models for an admin service. How far each message got. | [observe](docs/observe.md) | available |
| `meydan.auth` | Sign-in with a code sent from an address that meydan knows. Sessions, scopes, service keys. | [auth](docs/auth.md) | available (`api`) |
| `meydan.access` | Roles in your OpenFGA model, assignments as rows in your database. | [access](docs/access.md) | available (`access`) |
| `meydan.visibility` | What a signed-in person sees, applied inside the read models. | [visibility](docs/visibility.md) | available |
| `meydan.operator` | A person on the team takes over a conversation, writes as themselves, and gives it back. | [operator](docs/operator.md) | available (`api`) |
| `meydan.handoff` | The agent hands a conversation to a person, for a time or until given back. | [handoff](docs/handoff.md) | experimental (`runtime`) |
| `meydan.assist` | While a person answers, the agent drafts and changes the draft as they say. | [assist](docs/assist.md) | experimental (`runtime`, `agent`) |
| `meydan.runtime.review` | While someone of the team is in a conversation, the agent's reply waits for them to send, change or leave it. | [review](docs/review.md) | experimental (`runtime`) |
| `meydan.runtime.waiting` | A person whom nobody answered is told to the team, whatever the reason. | [waiting](docs/waiting.md) | experimental (`runtime`) |
| `meydan.conversations` | Everything a console needs to show a team its conversations and act in them, as it happens: the parts in one table (list, thread, unread, the compose box's desk, takeover, writing as yourself), every change as a `conversation.*` event with the conversation's version (a message, its ticks, a turn, "thinking", a takeover, a read mark), a stream filtered for each reader, and presence (who is looking or writing). meydan gives the data and the events; the app gives the screen. | [conversations](docs/conversations.md) | experimental (`api`) |
| `meydan.notify` | Web Push notifications to the team's own devices. | [notify](docs/notify.md) | available (`notify`) |
| `meydan.bus` | The bus: domain events and their subscribers (transactional outbox, durable pub/sub): an event written once where it happened; each subscriber gets its own copy, retried with backoff, dead with the reason, never held up by another. The runtime's "message ingested" and "seen" run on it. (`meydan.events` until 0.56.) | [bus](docs/bus.md) | available (`runtime`) |
| `meydan.live` | Something changed, and everyone watching hears at once: an event states one thing's value and version, published in the transaction that made it (heard once it commits), one listening connection per process, each watcher only what it subscribed to and may see (`allow`), `reset` when it may have missed something. Served to browsers as Server-Sent Events (`meydan.live.web`), with signed links to watch one thing without a session. | [live](docs/live.md) | experimental (`runtime`, web `api`) |
| `meydan.wake` | Loops that sleep until there is work: woken in the transaction that wrote it, at the time something comes due, or by a slow look that should find nothing. The runtime and the bus run on it. | [wake](docs/wake.md) | experimental (`runtime`) |
| `meydan.audience` | Whom something is for: an audience is a named question about the app's people (everyone taking part in an event), resolved when it is asked, never stored; each person once, with what the app needs about them, and in one query who of them we may write to freely now (reply window open, closed, never wrote). | [audience](docs/audience.md) | experimental (`runtime`) |
| `meydan.events` | Organized events (a concert, a conference, a festival), their crew and roles: the people who run an event, each with roles the app's kind defines, held as meydan.access assignments; participation, tickets and a program are seams. | [events](docs/events.md) | experimental (`access`) |
| `meydan.network` | An optional module (nothing in meydan's core uses it) for observing an app's growth structure: who is tied to whom, and how: append-only, typed ties between people (invited, interested, came together), an address followed to its owner once it is known. It describes and prescribes nothing; what a tie means (whom not to ask again, whom to suggest) is the app's query, not a built-in rule. Not measured yet. | [network](docs/network.md) | experimental |
| `meydan.touchpoints` | The moments an app speaks to people (a reminder, an invitation, a spot that opened), written once with their words and buttons and sent on any channel; on WhatsApp the template is the touchpoint's reviewed copy, used outside the window. | [touchpoints](docs/touchpoints.md) | experimental |
| `meydan.forms` | An app's questions written once and asked on any surface (an agent, a page, the chat as buttons on an expectation), each answer checked in code. meydan asks, checks and tells (`form.answered`, `form.completed`); the app keeps the answers where it wants and decides what a complete form means. | [forms](docs/forms.md) | experimental |
| `meydan.booking` | An optional primitive for apps that book time: holds, confirmations, no overlaps, a waiting list. | [booking](docs/booking.md) | available |
| `meydan.pay` | Experimental: take a payment for something the app sells, through the seller's own provider (checkouts first; dues, notices and the pay page next). | [pay](docs/pay.md) | experimental |
| `meydan.outcomes` | Experimental: what something came to, for someone. One fact becomes the outcomes of each owner (the business's conversions, a person's own outcomes), kept once and announced on the bus; a conversion is never a person's. | [outcomes](docs/outcomes.md) | experimental (`runtime`) |
| `meydan.marketing` | Experimental: where people met the business before they wrote (an ad click today) and its conversions told back to the networks you choose (Meta's Conversions API for business messaging): once, with the click and nothing else about the person; waits while a network is not set up. | [marketing](docs/marketing.md) | experimental (`runtime`) |
| `meydan.bridge` | Events from outside systems (a stakeholder's software, a payment provider): signed with Standard Webhooks (shared secret or public key), stored once, handled by your code in a worker with retries. Connections and their credentials (ours or theirs, rotating; a token for calling them, a secret they sign with) in the database. An event can complete an expectation (a reference in a link). `python -m meydan.bridge send` plays the other side. | [bridges](docs/bridges.md) | available (`runtime`, `bridge`, routes `api`) |
| `meydan.integrations` | A Meydan App and a business's own system, connected once by a link: events, queries and requests both ways, in protocols you define. Its events are on the bus too. | [integrations](docs/integrations.md) | experimental (`bridge`, `api`) |
| `meydan.vault` | Secrets sealed at rest (AES-256-GCM), keys that rotate. | `meydan.vault` docstring | available (`bridge`) |
| `meydan.eval` | Scenarios for an agent, on Pydantic Evals. | `meydan.eval` docstring | available |
| `meydan.dev` | A local page where you write to your app as a synthetic actor: the conversation as the person sees it, and a console of why each message waited, each turn and follow-up, and what waits now, with buttons to run it now or move time ahead. Only with a local channel. | `meydan.dev` docstring | experimental (`runtime`, `api`) |
| `templates/instance` | A small working app with its Compose stack, CI/CD and a deploy by digest with rollback. | [getting-started](docs/getting-started.md) | available |
| planning | Plan state machine, group consensus, matching, waiting list and backfill. | [architecture](docs/architecture.md) | planned |
| peers | Typed agent-to-agent messages between roles, later between instances. | [architecture](docs/architecture.md) | planned |
| `meydan.data` | Every table classed (personal, catalog, operational, secret) in `Table.info`; what may cross into a simulation, checked (`plan`), held by the database (`grants`) and verified against it (`audit`). An environment type that switches real effects off comes next. | [simulation](docs/simulation.md#marking-what-may-cross) | experimental |
| `meydan.sim` | Three kinds: `sandbox` (a synthetic world for one run), `population` (a synthetic population that is kept and grows), `gated` (against the structure of real data, without reading or writing it; experimental). First parts: `Sandbox` and `fill`. | [simulation](docs/simulation.md) | experimental (sandbox database) |

## Quick start

meydan gives you parts, not a finished app. You write what only your app knows. meydan does what
every messaging agent needs. You connect the parts in one place in your app. The full steps are
in [docs/getting-started.md](docs/getting-started.md).

### 1. Add meydan's tables to yours

```python
from meydan.runtime import define_tables

runtime_tables = define_tables(Base.metadata)  # meydan_* tables, migrated by your Alembic
```

Your tables live next to meydan's tables in the same Postgres. A message and its reply are
written in the same transactions as your own data.

### 2. Write what your agent says

```python
async def reply(turn: Turn) -> list[Outbound]:
    # turn.actor_id is the person who wrote, from any of their addresses. Key your data on it.
    return [Outbound.text_message(f"got: {turn.text}")]
```

For an agent that talks to people, use `meydan.reply.Reply` as the agent's output. The model
writes the bubbles and names the attachments, and `result.output.outbound(ctx)` makes the
messages ([docs/reply.md](docs/reply.md)).

### 3. Connect the parts in your app

```python
# yourapp/compose.py
def compose(settings: Settings) -> Parts:
    engine = create_engine(settings.database_url)
    runtime = Runtime(engine, runtime_tables, WhatsAppCloud(settings.whatsapp_token), reply)
    return Parts(engine, runtime)


# yourapp/main.py
def create_app(settings: Settings | None = None) -> FastAPI:
    parts = compose(settings or Settings())
    app = FastAPI(lifespan=...)  # starts parts.runtime.run(stop) next to the API
    app.include_router(webhook_routes(parts.runtime))
    return app
```

meydan has no app object, no registry and no global settings. An import connects to nothing.
Tests call `compose` with test settings and fakes, and two apps can use meydan side by side.

### 4. Run it

```
uvicorn --factory yourapp.main:create_app
```

WhatsApp messages arrive at your webhook. Your `reply` answers them. meydan delivers the answer.

### What you write, what meydan does

| You write | meydan does |
|---|---|
| your tables and business rules | stores each message once and in order, finds who wrote it |
| your agent: prompt, tools, attachments | runs one turn per conversation at a time, paces, retries and delivers replies |
| your access model (`access.fga`) | sign-in with a code, sessions, role checks through OpenFGA |
| one visibility choice (`Visibility.trusted("ops")`) | decides what each person sees of conversations, texts, numbers and costs, and audits reads |
| your screens, if any | read models with an HTTP API: overview, conversations, costs, problems |

### How the parts connect

```
WhatsApp ─▶ your webhook ─▶ runtime.receive ─▶ inbox            (stored first, answered 200)
                                  │
                                  ▼
                      who wrote? (actor, identities)
                                  │
                                  ▼
            worker: one turn per conversation ─▶ your reply(turn) ─▶ outbox ─▶ sender ─▶ WhatsApp
                                  │                    │
                                  ▼                    ▼
                       observe: turn record     your tools: your tables

Browser ─▶ auth (session) ─▶ access (roles → scopes) ─▶ visibility ─▶ read models ─▶ Postgres
```

### When something happens

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/bus-dark.svg">
  <img alt="Someone writes, your app does something, or another system says that something happened there. Each is written once on the bus. The subscribers that asked for it hear of it and decide what follows: pick the moment to answer, reach out first, bring in a person, teach the ads who came, or anything else." src="docs/assets/readme/bus-light.svg">
</picture>

A message, a booking in your app, news from another system: each is an event, written once. A
**subscriber** says which events it wants, gets its own copy of each, and decides what follows, at
its own pace. What writes an event does not know who listens. So you add what should follow, and
change nothing that is already there ([bus](docs/bus.md)).

The first four are built with parts of meydan: [timing](docs/timing.md),
[touchpoints](docs/touchpoints.md), [notify](docs/notify.md), and [outcomes](docs/outcomes.md) with
[marketing](docs/marketing.md).

## Recipes

Each recipe is a few lines in your app. The docs have the code.

| You want to | Use | Docs |
|---|---|---|
| sign in people with a code that they send from WhatsApp, or that WhatsApp sends to them | `meydan.auth` | [auth](docs/auth.md) |
| ask with buttons and act on the answer once (an invite, a confirmation) | `meydan.runtime.expect` | [expect](docs/expect.md) |
| take events from an outside system (a payment made) and tie them to what you asked for | `meydan.bridge`, `expect.complete` | [bridges](docs/bridges.md) |
| let the team edit what the agent knows (who a class is for, what a trial is), every change kept | `meydan.facts` | [facts](docs/facts.md) |
| see how far each message got: delivered, seen, answered | `meydan.observe` | [observe](docs/observe.md#engagement-one-ordinal-scale-since-v012) |
| sign in to an app from a terminal, or let an agent set it up for you | `meydan auth login` | [auth](docs/auth.md#sign-in-from-a-terminal) |
| bring in a second WhatsApp number and watch its health | `python -m meydan.cli numbers` | [endpoints](docs/endpoints.md) |
| send a map pin, a photo, a contact card, a link button or choices after the bubbles | `meydan.reply` attachments | [reply](docs/reply.md#attachments-what-goes-after-the-bubbles) |
| send a file that you keep in your own storage | `meydan.media` | [media](docs/media.md) |
| understand voice messages, and let the team play them | `meydan.speech` | [media](docs/media.md#voice-messages-meydanspeech) |
| let a person on the team take over a conversation | `meydan.operator` | [operator](docs/operator.md) |
| let the agent leave a conversation to a person, with a time limit if you want one | `meydan.handoff` | [handoff](docs/handoff.md) |
| let the agent help a person on the team who is answering | `meydan.assist` | [assist](docs/assist.md) |
| build a console or dashboard of conversations that updates as things happen | `meydan.conversations` | [conversations](docs/conversations.md) |
| notify the team's phones | `meydan.notify` | [notify](docs/notify.md) |
| act on something that happened, in its own time (and another process) | `meydan.bus` | [bus](docs/bus.md) |
| keep what each side reached from one fact: the business's conversion and the person's own outcome | `meydan.outcomes` | [outcomes](docs/outcomes.md) |
| show a change as it happens (an order ready, a queue moving, a price), on a page or a screen | `meydan.live` | [live](docs/live.md) |
| run an admin service next to your app | `meydan.auth`, `meydan.observe` | [getting-started](docs/getting-started.md#an-admin-service-next-to-your-app) |

A recipe moves into meydan when several real apps need it. Until then, a few clear lines in your
app are better than a framework that guesses your shape.

## Guarantees

Each promise is a test. The tests run against a real Postgres (16, 17 and 18 in CI) with a fake
WhatsApp channel, so you can check each line yourself.

- Each message is stored once, however often WhatsApp delivers it.
- Two people who write at the same moment never mix. Each turn, reply and history stays with its
  person.
- One turn per conversation at a time, also with several workers.
- A burst of messages becomes one turn, in the order that the person sent them.
- A message that arrives while the agent is thinking replaces its reply with one that answers
  both, unless the turn already changed something.
- Replies go out in order, from the number that the person wrote to.
- A failed send is retried with backoff, then stopped with the reason. It is never dropped
  silently.
- A person who hides or shares their number stays one person, in one conversation.
- Two known people are never merged on a guess.
- People see only what their roles allow. Reads of message text are audited.
- Secrets (codes, sessions) are stored only as hashes.
- A simulation reads only the tables an app marked as catalog, through a role the database
  limits to them, and the database is asked that before every run.

### Check it yourself

```
docker run -d --name meydan-pg -p 5432:5432 -e POSTGRES_USER=meydan -e POSTGRES_PASSWORD=meydan \
  -e POSTGRES_DB=meydan_test postgres:18
docker run -d --name meydan-fga -p 18080:8080 openfga/openfga:v1.22.0 run   # for the access tests
uv sync --all-extras
uv run pytest -v
```

Without the two containers, the tests that need them are skipped, not failed.

## What meydan decides for you

You write one message. meydan decides how it reaches the person, from what it knows about them
at that moment. Your app does not need this logic.

- **Free-form or template.** You write a touchpoint once: its words and buttons. Inside the
  person's 24-hour window, it goes free-form: at once, also while its template still waits for
  Meta's review. Outside the window, the approved
  template goes. If a free-form message is refused, its template goes instead.
- **The lower price.** Inside the window, a marketing template goes as a free-form message, which
  costs less. A utility template stays a template, at the same price with volume discounts.
  The rules and the sources are in [templates](docs/templates.md).
- **One person, one conversation.** You may write to a phone number before you know whose it
  is. When WhatsApp shows that the number and a username are one person, their conversations
  become one, as the person sees it in their app.
- **Nothing on a guess.** A number that somebody typed is not linked to a person until WhatsApp
  shows it, or a person on your team confirms it.

## Simulation security

An agent is only as good as what it says about your real offer: today's events, their dates,
their rules, how full they are. Synthetic data cannot show where the agent and your live catalog
disagree. Real data usually means a privacy question before every test, so the tests that matter
are run rarely or not at all.

`meydan.sim` removes that question ([simulation](docs/simulation.md)):

- **Only what you mark crosses.** You mark a table as catalog for simulations, in code, next to
  its columns (`meydan.data`). People never cross; of a table about people, a simulation gets at
  most the counts ("18 of 24 places taken"), and your app fills them with synthetic people.
- **The database holds the line.** The simulation reads through a role that Postgres lets read
  exactly the marked columns (`grants`). A bug in the simulation meets a refusal, not a person.
- **It is checked before every run.** `audit` asks Postgres what the role can actually read,
  through every way a role can read more, and stops the run if anything is outside the plan.
- **No setup to run, no password to keep.** Your deploy keeps the role in line with your marks
  (`sync_role`, after migrations; a failed audit stops the deploy). A run opens the role for an
  hour with a password it makes itself (`open_role`) and closes it after.
- **One run, one database.** A sandbox is made for the run and dropped after it.

What this gives you:

- **Faster development.** A test on the live catalog becomes a command, not a permission
  request. Personas with a job to be done talk to the agent and rate the experience; compare a
  change before and after on the same real catalog.
- **A rehearsal before a change.** Your team can see what the agent will say about a new date or
  a new rule before people ask.
- **Tests that grow with you.** As events multiply and their details change every day, written
  test data falls behind. The live catalog does not.
- **Proof, not a promise.** Each run records that the role read exactly the plan.

## Set up an instance

1. Copy `templates/instance/` into your app's repository. Rename `gitignore` to `.gitignore`, or
   merge it with yours. It is a small working app: a webhook, the runtime loops, migrations, a
   `Dockerfile`, and a `try.py` that talks to it without WhatsApp.
2. Write your app in `app/agent.py`. Keep `GET /health` on port 8000.
3. Create a VM with Docker Engine and Compose. Clone your repository to the instance directory.
   Put the secrets in `.env` there.
4. Run `scripts/gcp-setup.sh` once (see its header). Copy its output into the `env:` block of
   `.github/workflows/ci-cd.yml`.
5. Push to `main`. CI runs, builds the image once, pushes it, and deploys it by digest. If the
   new version is not healthy, the VM goes back to the previous digest.

Keep each migration compatible with the previous release. Otherwise the rollback cannot work.

## What you can build today

One private pilot, an appointment desk for a small service business, was built on these parts
and ran in a three-day simulation.

**You can build a message desk for a small service business.**

| The desk does this | With |
|---|---|
| People write over WhatsApp or Telegram and get an answer. No message is lost or answered twice. | `meydan.runtime`, `meydan.channels` |
| An agent acts through tools. The channel, not the model, says who asks. | `meydan.tools`, `meydan.agent`, `meydan.llm` |
| A reply carries a map pin, a photo, a contact card, a link button or choices to tap. | `meydan.reply`, `meydan.media` |
| If the app books time, a time is held and the owner confirms it with a button. Nobody is booked twice. A cancelled time goes to the next person who waits. | `meydan.booking`, `meydan.runtime.expect` |
| Messages outside the 24-hour window use a template, and wait while it is not approved. | `meydan.runtime.templates` |
| The owner and the team sign in with a code and see only what they may see. A person on the team can take over a conversation. | `meydan.auth`, `meydan.access`, `meydan.visibility`, `meydan.operator` |
| You see each turn, its cost and where it failed. The team gets a push for what matters. | `meydan.observe`, `meydan.notify` |
| It runs on one small machine and deploys by digest with rollback. | `templates/instance` |

**What the pilot built itself, and meydan does not have yet:**

- A check on the agent: a second reading of the request and a confidence limit per tool. A guard
  refuses a reply that claims an action that the tools did not do.
- A second agent for the owner and the team (closing time, appointments, rules).
- A journal of what happened in the business's own words, and a panel for it.
- A simulated world (a running clock, a busy owner, clients played by a model) to test rules
  before people meet them.
- A clock that you can give to the runtime. Timed questions use the real clock today.

**Not there yet:**

- reminders and other scheduled messages
- the outcome ledger
- calendar adapters
- group planning
- many instances on shared infrastructure

## Roadmap

The order in which the parts are expected to come, and what each part builds on. A part moves
into meydan when real instances need it. The order can change.

| Next | What | Builds on |
|---|---|---|
| 1 | **Proactive messages**: reminders and offers on a schedule, the 24-hour window with a template fallback, consent per purpose. *Started:* templates with buttons, template state, contacts that we start, ask and wait. | outbox, templates, clock |
| 2 | **Data classes and environments**: every table classed, an environment type that switches real effects off, the gate at the model's door. Security first: what privacy, retention and simulation stand on. | tables, vault, privacy |
| 3 | **Simulation**: `sandbox`, then `population` (a kept, growing synthetic population; segments later as a part of their own); `gated` stays experimental. *Next:* **live public data** for development and simulation: what the agent tells anyone (schedule, events, places left) pulled from the live database through the role that may read only it, and kept minutes-fresh on the developer's machine; personal data never leaves; synthetic people served as real ones are ([simulation](docs/simulation.md#live-public-data-proposed)). | data classes, clock, eval, observe |
| 4 | **Outcome ledger**: which conversation led to which booking, and who confirmed it. | booking, conversations |
| 5 | *Landed:* handoff, the agent gives a conversation to a person (`meydan.handoff`); takeover and handback by the team (`meydan.operator`); the second channel (Telegram). Calendar adapters. | operator, runtime |
| 6 | **Relations** between actors (acts for, member of), and addresses linked on proof. | identity claims |
| 7 | **Planner**: plan state machine, group consensus, matching, backfill, reliability. | 1, 4–6 |
| 8 | **Agreed ground**: per person and per topic, what the agent may do alone. | proactive messages, planner |
| 9 | **Peers**: typed agent-to-agent (A2A) messages, between roles and then between instances. | relations, planner |

## Tell us

People who use meydan shape it. If you plan things with groups, or build agents on WhatsApp,
[open an issue](https://github.com/pehlivan-ai/meydan/issues/new) and tell us:

- which plans fail in your groups, and at which step
- what you expect from an agent on WhatsApp, and what it must never do alone
- the most difficult step when you set up a WhatsApp agent

<details>
<summary>Türkçe</summary>

WhatsApp grubuna bir plan yazıyorsunuz, herkes "gelirim" diyor ama plan bir türlü
gerçekleşmiyor. meydan bunun için: herkesin mesajla konuştuğu bir kişisel agent'ı, ortak kararı
ise tek bir planlayıcı üstleniyor. Somut seçenekler sunuyor, kararı bir kurala göre kapatıyor,
kimseyi sormadan bir şeye bağlamıyor, biri vazgeçince yerini dolduruyor.

Bugün hazır olan kısım, her WhatsApp agent'ının ihtiyaç duyduğu altyapı: her mesajı bir kez ve
sırasıyla alan, kimin kim olduğunu takip eden ve her cevabın ulaşmasını sağlayan bir runtime.
Planlayıcı ve agent'lar arası (A2A) mesajlaşma yol haritasında. Fikirlerinizi ve
deneyimlerinizi [issue](https://github.com/pehlivan-ai/meydan/issues/new) olarak yazın.

</details>

## Development

```
uv sync --all-extras
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## License

Apache-2.0. See [LICENSE](LICENSE).
