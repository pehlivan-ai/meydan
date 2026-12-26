"""The invitation as a page. Whoever connects a system is, most often, a coding agent working in
that system's own code: it is given one link, and this has to be all it needs.
"""

import json
from collections.abc import Container, Mapping

from sqlalchemy import Row

from meydan.integrations.protocol import Protocol

SIGNED = """Make an ed25519 key pair once. The public key goes into `/pair` as `whpk_` + base64 of
its 32 bytes; the private key never leaves this system. Every other request is signed (Standard
Webhooks, `v2a`):

- `x-integration`: the `integration` you got from `/pair`
- `webhook-id`: anything new for each request
- `webhook-timestamp`: now, in Unix seconds (more than 5 minutes off is refused)
- `webhook-signature`: `v2a,` + base64 of the ed25519 signature over the 32 raw bytes of
  SHA-256(`<integration>/<path>.<webhook-id>.<webhook-timestamp>.<body>`)

`<path>` has no slash in front (`send`), and `<body>` is the exact bytes you send."""


def page(plays: Mapping[Protocol, str], base: str, code: str, inv: Row, may: Container[str]) -> str:
    pair = json.dumps({"code": code, "key": "whpk_..."})
    out = f"""# Connect this system

You are working in the code of a business's own system (the external system). This page is all you
need to connect it to the business's Meydan App. It is good once, until {
        inv.expires_at:%Y-%m-%d
%H:%M} UTC. Keep the link private.

Everything is JSON over HTTP, and **this system makes every call**: it needs no public address, no
open port, and no access to the Meydan App's machines.

**Call only the address on this page, and don't follow redirects**: what you send is about real
people. It is `https`, unless both run on one private network: then `http` is accepted for a host
name without a dot (`http://app:8000`), never for one the internet can have. If this system checks
addresses, that is the rule to write.

## Steps

1. **Pair**, once: `POST {base}/pair` with `{pair}`. Keep `integration`, `cursor` and your private
   key where this system keeps its secrets. Not in code, not in logs.
2. **Find the moment** in this system's code when each thing under "You send" below becomes true.
   In the same database transaction, write the message to a table of messages to send. Write that
   place once per event, with everything this system knows about it; what is wanted may change, so
   ask with `GET {base}/protocols` (signed too, path `protocols`) now and then, and send only the
   types and the fields listed there. Then new ones need no new connection, and often no new code.
3. **Send** from that table: `POST {base}/send`. 200: done. 400: put it right, the text says what is
   wrong. 401: the connection has ended, stop. Anything else, or no answer: again later, with the
   **same `id`**; it is never handled twice.
4. **Read** what is said to you: `POST {base}/read` with `{{"after": cursor, "wait": 25}}`, again
   and again. It answers as soon as there is something, or empty after `wait` seconds, so let your
   HTTP client wait longer than that. Handle the messages, then keep the new `cursor`. A system that
   can't keep a loop running leaves `wait` out and reads once a minute; questions wait that long.
5. **Try it.** A new connection is on trial: everything is checked, and nobody is contacted. Send
   one made-up message, read what comes back, and tell the owner it works. They switch it on;
   nothing changes in the code. Use a new `id` for real messages.

You are done when a made-up message was accepted, its result was read, and the same message sent
again was accepted without a second result.

## Who you are

{SIGNED}

## Shape of a message

- Say or ask: `{{"type", "id", "at", "data"}}`. `id` is yours and stays the same when you try
  again; `at` is when it happened (ISO 8601, with a time zone).
- Answer a question: `{{"type", "re", "data"}}`, where `re` is the question's `id`.
- What you read: `{{"messages": [{{"id", "type", "at", "data"}}], "cursor", "more", "missed"}}`.
- To end the connection: `POST {base}/cancel` with `{{}}`.

Send only what a message asks for. The people in it are real.
"""
    parts = (
        p.describe(p.other(ours), only=may)
        for p, ours in plays.items()
        if any(k.wire in may for k in p.kinds.values())
    )
    return out + "\n" + "\n\n".join(parts)
