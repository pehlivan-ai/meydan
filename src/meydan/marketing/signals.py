"""Signals: the business's conversions told back to the networks ads came from (meydan.marketing).

Each `outcome.reached` that is a conversion goes once to each network that is told it, with the
person's latest click on that network before it. What happens to each is kept (`<name>_signals`):
sent, skipped (no person, no ad click), expired (too old for the network) or failed (refused).
Until a network is set up its signal waits, so nothing is lost while a token or a dataset is still
missing.
"""

import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects.postgresql import insert

from meydan.bus import DomainEvent, Later, PermanentError, Subscriber
from meydan.marketing.networks import Network, Signal, SignalError
from meydan.outcomes import ACTOR, REACHED, Outcomes, Recorded

if TYPE_CHECKING:
    from meydan.marketing import MarketingTables
    from meydan.marketing.encounters import Encounters


def _now() -> datetime:
    return datetime.now(UTC)


class Signals:
    """`to`: the networks that are told. Each says itself which conversions it takes, under which
    name. One that fails or is not set up yet never holds up another."""

    def __init__(
        self,
        engine: Engine,
        outcomes: Outcomes,
        encounters: "Encounters",
        tables: "MarketingTables",
        *,
        to: Sequence[Network],
        name: str = "marketing.signals",
        wait_s: float = 900,  # while a network is not set up, look again this often
        delay_s: float = 60,
        now: Callable[[], datetime] = _now,
    ):
        names = [n.network for n in to]
        if len(set(names)) != len(names):
            raise ValueError(f"a network is told once: {names}")
        self.engine, self.outcomes, self.encounters = engine, outcomes, encounters
        self.t, self.to = tables.signals, tuple(to)
        self.name, self.wait_s, self.delay_s, self.now = name, wait_s, delay_s, now

    def subscribers(self) -> list[Subscriber]:
        # A minute behind: the encounter of the message that led here is kept by another subscriber
        # (`Encounters`), and a booking can follow its message within seconds.
        return [Subscriber(self.name, (REACHED,), self._handle, delay_s=self.delay_s)]

    async def _handle(self, fact: DomainEvent) -> Later | None:
        name = fact.data.get("name")
        if not fact.data.get("conversion") or not any(name in n.events for n in self.to):
            return None
        if fact.subject_id is None:
            raise PermanentError("outcome.reached without its outcome")
        return await self.handle(fact.subject_id)

    async def handle(self, outcome_id: uuid.UUID) -> Later | None:
        """One conversion to each network that takes it, once. Every network gets its turn before
        an error of one is raised (then only what is not done is tried again). Returns Later while
        one is not set up."""
        with self.engine.connect() as conn:
            o = self.outcomes.get(conn, outcome_id)
        if o is None:
            raise PermanentError(f"no outcome {outcome_id}")
        later: Later | None = None
        refused: list[str] = []
        again: SignalError | None = None
        for network in self.to:
            if o.name not in network.events:
                continue
            try:
                later = await self._tell(network, o) or later
            except SignalError as e:
                if e.retryable:
                    again = again or e
                else:
                    refused.append(f"{network.network}: {e}")
        if again is not None:
            raise again
        if later is None and refused:
            raise PermanentError("; ".join(refused))
        return later

    async def _tell(self, network: Network, o: Recorded) -> Later | None:
        event = network.events[o.name]

        def keep(state: str, reason: str | None = None, click_id: str | None = None,
                 answer: dict[str, Any] | None = None) -> None:  # fmt: skip
            self._keep(o.id, network.network, event, state, reason, click_id, answer)

        with self.engine.connect() as conn:
            if self._done(conn, o.id, network.network):
                return None
            if o.about is None or o.about.kind != ACTOR:
                return keep("skipped", "it is about no one who wrote")
            met = self.encounters.last_click(
                conn,
                uuid.UUID(o.about.id),
                before=o.at,
                within=network.click_window,
                network=network.network,
            )
        if met is None or not met.encounter.click_id:
            return keep("skipped", "no ad click before it")
        if self.now() - o.at >= network.event_window:
            return keep("expired", "older than the network takes")
        if not network.ready:
            return Later(self.wait_s)
        click_id = met.encounter.click_id
        try:
            answer = await network.send(
                Signal(event, str(o.id), o.at, click_id, o.value, o.currency)
            )
        except SignalError as e:
            if not e.retryable:
                keep("failed", str(e), click_id)
            raise
        return keep("sent", None, click_id, answer)

    def _done(self, conn: Connection, outcome_id: uuid.UUID, network: str) -> bool:
        t = self.t
        q = select(t.c.id).where(t.c.outcome_id == outcome_id, t.c.network == network)
        return conn.scalar(q) is not None

    def _keep(
        self,
        outcome_id: uuid.UUID,
        network: str,
        event: str,
        state: str,
        reason: str | None,
        click_id: str | None,
        answer: dict[str, Any] | None,
    ) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                insert(self.t)
                .values(
                    outcome_id=outcome_id,
                    network=network,
                    event_name=event,
                    state=state,
                    reason=reason,
                    click_id=click_id,
                    response=answer,
                )  # fmt: skip
                .on_conflict_do_nothing(constraint=f"uq_{self.t.name}_once")
            )

    def of(self, conn: Connection, outcome_id: uuid.UUID) -> dict[str, Any]:
        """What became of one conversion, by network (one not there: not yet)."""
        t = self.t
        rows = conn.execute(select(t).where(t.c.outcome_id == outcome_id))
        return {r.network: r for r in rows}

    async def missing(self) -> dict[str, list[str]]:
        """What each network still needs to be set up, in sentences a person can act on."""
        return {n.network: await n.missing() for n in self.to}
