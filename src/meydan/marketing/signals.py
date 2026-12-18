"""Signals: the business's conversions told back to the network an ad came from (meydan.marketing).

Each `outcome.reached` that is a conversion the app maps goes once, with the person's latest
click before it. What happens to each is kept (`<name>_signals`): sent, skipped (no person, no ad
click), expired (too old for the network) or failed (refused). Until the network is set up a
signal waits, so nothing is lost while a token or a dataset is still missing.
"""

import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects.postgresql import insert

from meydan.bus import DomainEvent, Later, PermanentError, Subscriber
from meydan.marketing.meta import MetaConversions, Signal, SignalError
from meydan.outcomes import ACTOR, REACHED, Outcomes

if TYPE_CHECKING:
    from meydan.marketing import MarketingTables
    from meydan.marketing.clicks import Clicks

WINDOW = timedelta(days=7)  # Meta takes an event at most seven days back


def _now() -> datetime:
    return datetime.now(UTC)


class Signals:
    """`send`: which conversions go, as which of the network's events
    (`{"app.trial_booked": "LeadSubmitted", "app.enrolled": "Purchase"}`); the rest stay home."""

    def __init__(
        self,
        engine: Engine,
        outcomes: Outcomes,
        clicks: "Clicks",
        tables: "MarketingTables",
        network: MetaConversions,
        *,
        send: Mapping[str, str],
        name: str = "marketing.signals",
        wait_s: float = 900,  # while the network is not set up, look again this often
        delay_s: float = 60,
        now: Callable[[], datetime] = _now,
    ):
        network.check_events(frozenset(send.values()))
        self.engine, self.outcomes, self.clicks = engine, outcomes, clicks
        self.t, self.network, self.send = tables.signals, network, dict(send)
        self.name, self.wait_s, self.delay_s, self.now = name, wait_s, delay_s, now

    def subscribers(self) -> list[Subscriber]:
        # A minute behind: the click of the message that led here is kept by another subscriber
        # (`Clicks`), and a booking can follow its message within seconds.
        return [Subscriber(self.name, (REACHED,), self._handle, delay_s=self.delay_s)]

    async def _handle(self, fact: DomainEvent) -> Later | None:
        if not fact.data.get("conversion") or fact.data.get("name") not in self.send:
            return None
        if fact.subject_id is None:
            raise PermanentError("outcome.reached without its outcome")
        return await self.handle(fact.subject_id)

    async def handle(self, outcome_id: uuid.UUID) -> Later | None:
        """One conversion to the network, once. Returns Later while the network is not set up."""
        with self.engine.connect() as conn:
            if self._done(conn, outcome_id):
                return None
            o = self.outcomes.get(conn, outcome_id)
            if o is None:
                raise PermanentError(f"no outcome {outcome_id}")
            event = self.send[o.name]
            if o.about is None or o.about.kind != ACTOR:
                return self._keep(outcome_id, event, "skipped", "it is about no one who wrote")
            click = self.clicks.last(
                conn,
                uuid.UUID(o.about.id),
                before=o.at,
                within=WINDOW,
                network=self.network.network,
            )
        if click is None or not click.click.click_id:
            return self._keep(outcome_id, event, "skipped", "no ad click in the seven days before")
        if self.now() - o.at >= WINDOW:
            return self._keep(outcome_id, event, "expired", "older than the network takes")
        if not self.network.ready:
            return Later(self.wait_s)
        signal = Signal(event, str(o.id), o.at, click.click.click_id, o.value, o.currency)
        try:
            answer = await self.network.send(signal)
        except SignalError as e:
            if e.retryable:
                raise
            self._keep(outcome_id, event, "failed", str(e), click.click.click_id)
            raise PermanentError(str(e)) from e
        return self._keep(outcome_id, event, "sent", None, click.click.click_id, answer)

    def _done(self, conn: Connection, outcome_id: uuid.UUID) -> bool:
        t = self.t
        q = select(t.c.id).where(t.c.outcome_id == outcome_id, t.c.network == self.network.network)
        return conn.scalar(q) is not None

    def _keep(
        self,
        outcome_id: uuid.UUID,
        event: str,
        state: str,
        reason: str | None,
        click_id: str | None = None,
        answer: dict[str, Any] | None = None,
    ) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                insert(self.t)
                .values(
                    outcome_id=outcome_id,
                    network=self.network.network,
                    event_name=event,
                    state=state,
                    reason=reason,
                    click_id=click_id,
                    response=answer,
                )  # fmt: skip
                .on_conflict_do_nothing(constraint=f"uq_{self.t.name}_once")
            )
        return None

    def of(self, conn: Connection, outcome_id: uuid.UUID) -> Any:
        """What happened to one conversion's signal (None: not yet)."""
        t = self.t
        return conn.execute(select(t).where(t.c.outcome_id == outcome_id)).one_or_none()
