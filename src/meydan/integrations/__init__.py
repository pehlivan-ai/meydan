"""Integrations: a business's own system and this app, connected once; then any protocol on top
(extras `bridge`, `api`). docs/integrations.md. Two sides, always by these names: the **app** (this
meydan app) and the **system** (outside).

    stock = Protocol("stock/1", roles=("shop", "agent"))
    finished = stock.event("finished", by="shop", data=Item, about="An item ran out")
    count = stock.query("count", by="agent", data=Item, answer=Count, about="How many are left?")

    bridge = Bridge(engine, tables, handlers={}, keyring=Keyring.from_env())
    integrations = Integrations(bridge, plays={stock: "agent"})

    @integrations.on(finished)
    def tell(conn, msg):                       # msg.data is an Item, msg.integration a name
        integrations.send(conn, msg.integration, count, Item(name=msg.data.name))

    app.include_router(integration_routes(integrations), prefix="/link")
    asyncio.create_task(bridge.run())          # the bridge's worker handles these too

    code = integrations.invite(conn, "acme", allow=[stock])    # hand over /link/invite/<code>

The system needs no address: it posts what it has to say, and reads what the app said, the app's
questions included, from where it left off.

Layers, each knowing only the ones below:
    core      what a message does in this Meydan App
    protocol  roles; event, query, request
    mailbox   kept once, in order, until dealt with
    peers     who: pairing, proof, what is allowed
Beside them: `web` the HTTP door, `page` the invitation its developer reads, `client` the external
system's side in Python.
"""

from meydan.integrations.core import EXTERNAL_SYSTEM, MEYDAN_APP, Health, Integrations, Message
from meydan.integrations.errors import NotConnectedError, RefusedError
from meydan.integrations.protocol import Kind, Protocol

__all__ = [
    "EXTERNAL_SYSTEM", "MEYDAN_APP", "Health", "Integrations", "Kind", "Message",
    "NotConnectedError", "Protocol", "RefusedError",
]  # fmt: skip
