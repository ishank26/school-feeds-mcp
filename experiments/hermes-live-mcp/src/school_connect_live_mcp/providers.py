"""Synthetic school-wide fixtures. No network adapter or real account material exists."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

PROVIDERS = ("brightwheel", "parentsquare")
ProviderName = Literal["brightwheel", "parentsquare"]
HOUSEHOLDS = {
    "demo-household-a": "Synthetic Household A",
    "demo-household-b": "Synthetic Household B",
}
MAX_DAYS = 30
MAX_RESULTS = 20


@dataclass(frozen=True)
class FixtureAccount:
    event: str
    notice: str


ACCOUNTS: dict[tuple[str, ProviderName], FixtureAccount] = {
    ("demo-household-a", "brightwheel"): FixtureAccount(
        "A synthetic classroom picnic", "A synthetic classroom reminder"
    ),
    ("demo-household-a", "parentsquare"): FixtureAccount(
        "A synthetic family reading night", "A synthetic library update"
    ),
    ("demo-household-b", "brightwheel"): FixtureAccount(
        "B synthetic art showcase", "B synthetic art supplies notice"
    ),
    ("demo-household-b", "parentsquare"): FixtureAccount(
        "B synthetic school garden day", "B synthetic field day notice"
    ),
}


class ProviderReadError(Exception):
    """Safe, distinct synthetic provider failure suitable for the MCP client."""


class SyntheticProviders:
    """Each verified household is assigned one distinct fixture account per provider."""

    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.clock = clock
        self.fixture_time = clock().replace(microsecond=0)
        self.grants: dict[tuple[str, ProviderName, FixtureAccount], datetime] = {}
        self.outages: set[tuple[str, ProviderName, FixtureAccount]] = set()

    @staticmethod
    def account_key(
        subject: str, provider: ProviderName
    ) -> tuple[str, ProviderName, FixtureAccount]:
        return subject, provider, ACCOUNTS[(subject, provider)]

    def change(self, subject: str, provider: ProviderName, action: str) -> str:
        key = self.account_key(subject, provider)
        if action == "deny":
            return "Synthetic consent denied. Existing connection unchanged."
        if action == "cancel":
            return "Synthetic provider authorization cancelled. Existing connection unchanged."
        if action == "mfa_failed":
            return (
                "Synthetic MFA failed. Retry provider authorization; existing connection unchanged."
            )
        if action == "timeout":
            self.outages.add(key)
            return "Synthetic provider timed out. Retry provider authorization when ready."
        if action == "expire":
            if key not in self.grants:
                return "No synthetic grant to expire. Connect this provider first."
            self.grants[key] = self.clock()
            self.outages.discard(key)
            return "Synthetic provider grant expired. Reconnect this provider."
        if action == "disconnect":
            self.grants.pop(key, None)
            self.outages.discard(key)
            return "Synthetic provider disconnected. This does not erase past Hermes chats."
        if action != "link":
            raise ValueError("Unsupported synthetic provider action")
        self.outages.discard(key)
        # Verify the authorized fixture account has a working minimal read before linking.
        self._records(key[2], "events", self.clock(), 7, 1)
        self.grants[key] = self.clock() + timedelta(hours=1)
        return "Synthetic provider connected after a read check."

    def _status(self, key: tuple[str, ProviderName, FixtureAccount], now: datetime) -> str:
        if key in self.outages:
            return "provider_unavailable"
        expiry = self.grants.get(key)
        if expiry is None:
            return "not_linked"
        return "connected" if expiry > now else "provider_reconnect_required"

    def status(self, subject: str) -> dict[str, str]:
        now = self.clock()
        return {
            provider: self._status(self.account_key(subject, provider), now)
            for provider in PROVIDERS
        }

    def read(
        self,
        subject: str,
        provider: ProviderName,
        kind: Literal["events", "notices"],
        days: int,
        limit: int,
    ) -> list[dict[str, str]]:
        if not 1 <= days <= MAX_DAYS or not 1 <= limit <= MAX_RESULTS:
            raise ValueError("Read bounds exceeded")
        now = self.clock()
        key = self.account_key(subject, provider)
        status = self._status(key, now)
        if status != "connected":
            raise ProviderReadError(status)
        return self._records(key[2], kind, now, days, limit)

    def _records(
        self,
        account: FixtureAccount,
        kind: Literal["events", "notices"],
        now: datetime,
        days: int,
        limit: int,
    ) -> list[dict[str, str]]:
        delta = timedelta(days=days)
        if kind == "events":
            times = [self.fixture_time + timedelta(hours=8), self.fixture_time + timedelta(days=4)]
            titles, field = [account.event, f"{account.event} (follow-up)"], "starts_at"
            start, end = now, now + delta
        else:
            times = [self.fixture_time - timedelta(hours=2), self.fixture_time - timedelta(days=4)]
            titles, field = [account.notice, f"{account.notice} (earlier)"], "published_at"
            start, end = now - delta, now
        return [
            {"title": title, field: timestamp.isoformat().replace("+00:00", "Z")}
            for title, timestamp in zip(titles, times, strict=True)
            if start <= timestamp <= end
        ][:limit]
