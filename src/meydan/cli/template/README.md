# app

A [meydan](https://github.com/pehlivan-ai/meydan) app. You write what it says in `app/agent.py` and
what it remembers in `app/tables.py`. The rest is plumbing.

Talk to it here, with no phone ([uv](https://docs.astral.sh/uv/) and Docker are needed):

```
uv sync
docker compose up -d db
uv run alembic upgrade head
uv run python try.py "hello"
```
