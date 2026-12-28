# meydan

*Meydan* is Turkish for the town square: the open place where people meet, talk and make plans.

Parts for agents that talk to people on WhatsApp: a runtime that receives each message once and in
order, knows who wrote it, and delivers each reply. You write what your agent says.

## The command

For a person or an agent that works with a meydan app:

```
uv tool install meydan
meydan auth login --app https://app.example.com
```

The command is experimental: its commands and their output can change in each release.

## The framework

In the app that you build:

```
uv add "meydan[llm,runtime,api,access]"
```

The guide, the recipes and the source are on [GitHub](https://github.com/pehlivan-ai/meydan).
