import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
import pytest

from school_connect_live_mcp.app import create_app
from school_connect_live_mcp.providers import SyntheticProviders


@dataclass
class Clock:
    now: float = field(default_factory=time.time)

    def __call__(self) -> float:
        return self.now

    def utc(self) -> datetime:
        return datetime.fromtimestamp(self.now, UTC)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def demo(monkeypatch):
    monkeypatch.setenv("SCHOOL_CONNECT_DEMO", "1")
    monkeypatch.delenv("SCHOOL_CONNECT_ISSUER", raising=False)
    clock = Clock()
    app = create_app(clock, SyntheticProviders(clock.utc))
    async with app.router.lifespan_context(app):
        yield httpx.ASGITransport(app=app), clock
