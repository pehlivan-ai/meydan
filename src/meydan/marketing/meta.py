"""Meta's Conversions API for business messaging (meydan.marketing).

A conversion that happened in a WhatsApp conversation started from an ad goes back to Meta with
the click's id, so the ads learn who comes to more than a conversation. From Meta's guide
("Conversions API for Business Messaging"):

- the dataset is the WhatsApp Business Account's (`POST /{waba_id}/dataset` creates or returns it;
  the app does that once, it is not done here);
- the token needs `whatsapp_business_management` and `whatsapp_business_manage_events`;
- each event: `action_source: business_messaging`, `messaging_channel: whatsapp`, and in
  `user_data` the account and the `ctwa_clid`. With the click id nothing about the person (no
  phone, no email) is sent; events without one are not sent at all here;
- an event's time is at most seven days back (`event_window`);
- a click id has no age limit of its own (`click_window`): Meta's seven days for attributing an
  event are stated for matching by hashed contact details, which is not done here;
- only Meta's messaging events are taken (`EVENTS`).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

GRAPH = "https://graph.facebook.com"

# Meta's guide, "What type of messaging events does the Conversions API for Business Messaging
# support?": these, and no others (a custom name is refused).
EVENTS = frozenset({
    "Purchase", "LeadSubmitted", "QualifiedLead", "InitiateCheckout", "AddToCart", "ViewContent",
    "OrderCreated", "OrderShipped", "OrderDelivered", "OrderCanceled", "OrderReturned",
    "CartAbandoned", "RatingProvided", "ReviewProvided",
})  # fmt: skip


class SignalError(Exception):
    """A network refused or could not be reached; `retryable` says whether trying again helps.
    Never carries the token."""

    def __init__(self, reason: str, *, retryable: bool):
        super().__init__(reason)
        self.retryable = retryable


@dataclass(frozen=True)
class Signal:
    """One conversion as it goes to a network."""

    event_name: str
    event_id: str  # the outcome's id: the network takes the same event once
    at: datetime
    click_id: str
    value: Decimal | None = None
    currency: str | None = None


class MetaConversions:
    """Sends conversions to the WhatsApp Business Account's dataset. Not `ready` until the
    dataset, the token and the account are given: signals wait meanwhile."""

    network = "meta"
    # How old an event may be when it is told, and how long before the event its click may be
    # (None: however long). The network's own rules, so they are here and not in `Signals`.
    event_window = timedelta(days=7)
    click_window: timedelta | None = None

    def __init__(
        self,
        *,
        dataset_id: str | None,
        access_token: str | None,
        whatsapp_business_account_id: str | None,
        api_version: str = "v25.0",
        test_event_code: str | None = None,  # Events Manager's "Test events": seen, not counted
        client: httpx.AsyncClient | None = None,
    ):
        self.dataset_id, self._token = dataset_id or None, access_token or None
        self.waba = whatsapp_business_account_id or None
        self.version, self.test_event_code = api_version, test_event_code
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(15, connect=5))

    @property
    def ready(self) -> bool:
        return bool(self.dataset_id and self._token and self.waba)

    @staticmethod
    def check_events(names: set[str] | frozenset[str]) -> None:
        """Fail loudly at start for an event Meta would refuse later."""
        wrong = sorted(set(names) - EVENTS)
        if wrong:
            raise ValueError(
                f"Meta's business messaging takes none of {wrong}; it takes: {sorted(EVENTS)}"
            )

    def payload(self, s: Signal) -> dict[str, Any]:
        event: dict[str, Any] = {
            "event_name": s.event_name,
            "event_time": int(s.at.timestamp()),
            "event_id": s.event_id,
            "action_source": "business_messaging",
            "messaging_channel": "whatsapp",
            "user_data": {"whatsapp_business_account_id": self.waba, "ctwa_clid": s.click_id},
        }
        if s.value is not None:
            event["custom_data"] = {"currency": s.currency, "value": float(s.value)}
        body: dict[str, Any] = {"data": [event]}
        if self.test_event_code:
            body["test_event_code"] = self.test_event_code
        return body

    async def send(self, s: Signal) -> dict[str, Any]:
        """Meta's answer (`events_received`, `fbtrace_id`), or SignalError."""
        if not self.ready:
            raise SignalError("not set up: dataset, token and account", retryable=True)
        url = f"{GRAPH}/{self.version}/{self.dataset_id}/events"
        try:
            r = await self._client.post(
                url, json=self.payload(s), headers={"Authorization": f"Bearer {self._token}"}
            )
        except (httpx.TimeoutException, httpx.NetworkError) as e:
            raise SignalError(f"network: {type(e).__name__}", retryable=True) from e
        if r.status_code < 300:
            return r.json()
        try:
            err = r.json().get("error", {})
        except ValueError:
            err = {}
        reason = f"{r.status_code} {err.get('code')}/{err.get('error_subcode')}: " + str(
            err.get("error_user_msg") or err.get("message") or r.text[:200]
        )
        retryable = r.status_code == 429 or r.status_code >= 500 or err.get("is_transient") is True
        raise SignalError(reason, retryable=retryable)
