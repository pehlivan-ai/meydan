"""meydan.live.presence: who is at a thing now, tied to their stream, written only on change, kept
by every process, gone when the stream closes (after a grace) or nobody vouches for it."""

import asyncio

import pytest

from meydan.live import Hub, Presence
from meydan.live.transport import PostgresTransport


async def heard(sub, n: int = 1, timeout: float = 5.0):
    return [await asyncio.wait_for(anext(sub), timeout) for _ in range(n)]


async def quiet(sub, timeout: float = 0.4) -> bool:
    try:
        await asyncio.wait_for(anext(sub), timeout)
    except TimeoutError:
        return True
    return False


@pytest.fixture
async def hub(db):
    h = Hub.of(db[0])
    yield h
    await h.close()


@pytest.fixture
async def presence(db, hub):
    p = Presence(db[0], hub, grace_s=0.3, ttl_s=60)
    yield p
    await p.close()


async def test_a_member_is_heard_on_change_only_and_listed_for_newcomers(presence, hub):
    async with hub.subscribe("presence.order", key="42") as sub:
        ada = await presence.open("ada", "Ada")
        await presence.set(ada, "ada", "order", "42", {"doing": "viewing"})
        [joined] = await heard(sub)
        assert joined.name == "presence.order.join" and joined.key == "42"
        assert joined.data["name"] == "Ada" and joined.data["state"] == {"doing": "viewing"}
        assert joined.version is None  # ephemeral

        await presence.set(ada, "ada", "order", "42", {"doing": "viewing"})  # the same: nothing
        assert await quiet(sub)
        await presence.set(ada, "ada", "order", "42", {"doing": "editing"})
        [changed] = await heard(sub)
        assert (
            changed.name == "presence.order.update"
            and changed.data["since"] == (joined.data["since"])
        )

        assert [m.who for m in presence.at("order", 42)] == ["ada"]
        [now] = presence.present("presence.order")  # what a newcomer's ready carries
        assert now["state"] == {"doing": "editing"} and now["connection"] == ada
        assert presence.present("presence.board") == []
        assert presence.present("presence.order", allow=lambda e: False) == []

        await presence.leave(ada, "ada", "order", "42")
        [left] = await heard(sub)
        assert left.name == "presence.order.leave" and presence.at("order", "42") == []


async def test_nobody_speaks_for_another_connection(presence):
    ada = await presence.open("ada", "Ada")
    with pytest.raises(PermissionError):
        await presence.set(ada, "bob", "order", "42")
    with pytest.raises(LookupError):
        await presence.set("not-a-connection", "ada", "order", "42")
    with pytest.raises(ValueError, match="at most"):
        await presence.set(ada, "ada", "order", "42", {"note": "x" * 2000})
    with pytest.raises(ValueError, match="key"):
        await presence.set(ada, "ada", "order", None)


async def test_when_the_stream_closes_its_member_leaves_every_place_after_the_grace(presence, hub):
    async with hub.subscribe("presence") as sub:
        ada = await presence.open("ada", "Ada")
        await presence.set(ada, "ada", "order", "42")
        await presence.set(ada, "ada", "board", "7")
        await heard(sub, 2)
        presence.closed(ada)
        assert await quiet(sub, 0.15)  # within the grace: still here (a blip doesn't flicker)
        assert {e.name for e in await heard(sub, 2)} == {
            "presence.order.leave", "presence.board.leave",
        }  # fmt: skip
        with pytest.raises(LookupError):  # a closed stream can't be used again
            await presence.set(ada, "ada", "order", "42")


async def test_a_process_that_starts_learns_who_is_here_from_the_others(db, presence):
    ada = await presence.open("ada", "Ada")
    await presence.set(ada, "ada", "order", "42", {"doing": "viewing"})

    other_hub = Hub(PostgresTransport(db[0]))  # another process on the same database
    other = Presence(db[0], other_hub, grace_s=0.3, ttl_s=60)
    try:
        await other.open("bob", "Bob")  # starting, it asks the others to say who is here
        for _ in range(50):
            if other.at("order", "42"):
                break
            await asyncio.sleep(0.1)
        [m] = other.at("order", "42")
        assert (m.who, m.name, m.state) == ("ada", "Ada", {"doing": "viewing"})
    finally:
        await other.close()
        await other_hub.close()


async def test_a_member_nobody_vouches_for_leaves_after_the_ttl(db, hub):
    gone_hub = Hub(PostgresTransport(db[0]))
    gone = Presence(db[0], gone_hub, grace_s=0.3, ttl_s=60)  # a process that will die
    watching = Presence(db[0], hub, grace_s=0.3, ttl_s=0.9)
    try:
        await watching.open("bob", "Bob")
        ada = await gone.open("ada", "Ada")
        await gone.set(ada, "ada", "order", "42")
        for _ in range(50):
            if watching.at("order", "42"):
                break
            await asyncio.sleep(0.1)
        assert watching.at("order", "42")
        async with hub.subscribe("presence.order") as sub:
            await gone.close()  # dies: says nothing more, no leave
            await gone_hub.close()
            [left] = await heard(sub, timeout=5)
            assert left.name == "presence.order.leave" and left.data["who"] == "ada"
        assert watching.at("order", "42") == []
    finally:
        await watching.close()
