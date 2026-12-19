# meydan: notes for coding agents

The rules are in [CONTRIBUTING.md](CONTRIBUTING.md) (one source); read it before a change. In short:

- A part is general: nothing specific to one app, instance or business in this repository.
- The app states its choices; meydan suggests no defaults that belong to an app. Examples go in
  the docs.
- Where a developer has a choice, the docs say what to choose in which situation, and why.
- Visual parts (the `visual/` folder at the root, its own package `@meydan/visual`) are headless: layouts for general use (structure, behaviour, accessibility, wired
  to meydan), styled by the app. Built to be good; dedicated frontend work hasn't been done yet.
- Code is done when `uv run ruff check .`, `uv run ruff format --check .` and `uv run pytest` pass.
