# meydan.visual

**Structure, not skin.** The visual parts every meydan app can use, on the web, in a mobile web
view, in a developer's or a simulation's screens. meydan gives the backend parts and makes them
easy to set up; apps also need visuals, and some of the parts those use are here. meydan gives
the structure (what the parts are, how they behave, where they sit); the skin (colour, type,
border, radius, shadow, motion) is the app's, or a UI kit's on top of these parts.

```
client/            meydan's contracts in the browser, no screen: live, presence
parts/             headless parts: structure, behaviour, keyboard, accessibility, wired to meydan
  conversation     a team's conversations: list, thread, presence, desk, composer
layout/
  primitives/      layout primitives: stack, cluster, center, sidebar, switcher, grid
  canonical/       canonical layouts: list-detail (supporting-pane and feed when needed)
tools/
  dev/             tools for whoever builds an app: sim, inspect (later: a data viewer)
```

It sits at the repository's root, beside the Python framework (`src/meydan`), as its own package
(`@meydan/visual`); it speaks the framework's routes, events and contracts.

Names are taken as they are from where they are known, so people and coding agents recognise
them: headless parts from Radix, Zag and React Aria; layout primitives from Every Layout; canonical
layouts from Material 3; roles and keys from the WAI-ARIA Authoring Practices (log, listbox,
status, alert, feed).

## Rules

- **Structure, not skin.** Layout (flex, grid, nesting, order, direction, sizes, gaps, adapting to
  the space) and behaviour are here; colour, type, border, radius, shadow and motion are not.
- **Every layer is optional.** An app may take only a part, only a layout primitive, or nothing.
- **Easy to override.** All CSS is in `@layer meydan` and under `:where()` (zero specificity): the
  app's own CSS always wins, no `!important`. Sizes and gaps are custom properties
  (`--meydan-space`, `--meydan-list-width`, …) with neutral defaults.
- **Adapts to the space it is given.** Container queries, not the viewport: a part looks right
  full screen, in a side pane or on a phone, and nesting is safe.
- **Selectors are attributes.** `data-meydan-layout="stack"`, `data-meydan-scope="conversation"`
  with `data-meydan-part="thread"`, state as `data-*` (`data-direction="out"`), never classes.
- **Right to left.** Logical properties (`inline-start`, `margin-block`), never left/right.
- **No build step, no npm dependencies.** Plain ES modules and CSS, `.d.ts` beside the modules.
  Python serves them from the package; an app's bundler imports them as they are.
- **One way.** `tools` use `parts`, `layout` and `client`; `parts` use `client`; never the other
  way. `client` draws nothing.
- **General.** No app names, no language of one app: texts come from the app (English when none).
- **Safe.** No inline scripts or styles (a strict CSP holds); who may see what is the server's
  (meydan.visibility).
- **Built to be good.** General doesn't mean careless. Dedicated frontend work and optimisation
  haven't been done yet.

## Taking them

From the meydan release the app uses:

```json
"@meydan/visual": "github:pehlivan-ai/meydan#v0.86.0&path:visual"
```

```js
import { follow } from "@meydan/visual/client/live";
import { presence } from "@meydan/visual/client/presence";
import "@meydan/visual/layout/primitives.css";
import "@meydan/visual/layout/canonical.css";
import { conversation, spread } from "@meydan/visual/parts/conversation";

const c = conversation({ routes: { observe: "/observe", operator: "/operator" }, labels });
c.subscribe(() => { const a = c.connect(); spread(threadElement, a.thread()); /* … */ });
c.start();
```

Types: the `.d.ts` files are generated from the JSDoc in the `.js` files, and TypeScript's strict
checks run on the JavaScript itself: `scripts/visual-types.sh` (check) or `… write` (update). Run
by hand; this is experimental and changes often, so it isn't part of CI.
