from contextlib import asynccontextmanager
from datetime import datetime, timedelta

import httpx
import pytest
from mcp import ClientSession, types
from mcp.client.auth.exceptions import OAuthFlowError
from mcp.client.streamable_http import streamable_http_client

from school_connect_live_mcp.harness import SyntheticClient
from school_connect_live_mcp.oauth import ACCESS_SECONDS, ISSUER, REFRESH_SECONDS, RESOURCE
from school_connect_live_mcp.providers import PROVIDERS
from school_connect_live_mcp.web import WORKSPACE_URL

pytestmark = pytest.mark.anyio
NOT_LINKED = {provider: "not_linked" for provider in PROVIDERS}


@asynccontextmanager
async def connect(transport, household):
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER, trust_env=False) as browser:
        client = SyntheticClient(browser, household)
        async with (
            httpx.AsyncClient(transport=transport, auth=client.oauth, trust_env=False) as http,
            streamable_http_client(RESOURCE, http_client=http) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            initialized = await session.initialize()
            assert "Synthetic" in (initialized.instructions or "")
            yield client, session


async def status(session):
    result = await session.call_tool("connection_status")
    assert not result.isError
    return result.structuredContent


async def read_records(session, kind, **params):
    result = await session.call_tool(f"list_{kind}", params)
    assert not result.isError
    return result.structuredContent[kind]


async def assert_provider_error(session, kind, provider, error):
    result = await session.call_tool(f"list_{kind}", {"provider": provider})
    assert result.isError
    content = result.content[0]
    assert isinstance(content, types.TextContent)
    assert content.text == f"{error}: Manage this synthetic provider at {WORKSPACE_URL}"
    assert result.structuredContent is None


async def test_sdk_transport_bounded_tools_and_household_isolation(demo):
    transport, clock = demo
    async with (
        connect(transport, "demo-household-a") as (alice, a),
        connect(transport, "demo-household-b") as (bob, b),
    ):
        tools = (await a.list_tools()).tools
        assert {tool.name for tool in tools} == {"connection_status", "list_events", "list_notices"}
        assert all(
            tool.annotations
            and tool.annotations.readOnlyHint
            and not tool.annotations.openWorldHint
            for tool in tools
        )
        assert await status(a) == await status(b) == NOT_LINKED
        for provider in PROVIDERS:
            await assert_provider_error(a, "events", provider, "not_linked")
            assert (
                "connected after a read check"
                in (await alice.provider_action(provider, "link")).text
            )
        assert await status(b) == NOT_LINKED
        for provider in PROVIDERS:
            await assert_provider_error(b, "events", provider, "not_linked")
            await assert_provider_error(b, "notices", provider, "not_linked")
            assert (
                "connected after a read check" in (await bob.provider_action(provider, "link")).text
            )
            for kind, field in (("events", "starts_at"), ("notices", "published_at")):
                a_records = await read_records(a, kind, provider=provider, days=7)
                b_records = await read_records(b, kind, provider=provider, days=7)
                assert len(a_records) == len(b_records) == 2
                assert all(item["title"].startswith("A synthetic ") for item in a_records)
                assert all(item["title"].startswith("B synthetic ") for item in b_records)
                assert all(set(item) == {"title", field} for item in a_records + b_records)
                current = await read_records(a, kind, provider=provider, days=1)
                limited = await read_records(a, kind, provider=provider, days=7, limit=1)
                assert current == limited == a_records[:1]
                date = datetime.fromisoformat(current[0][field])
                delta = date - clock.utc() if kind == "events" else clock.utc() - date
                assert timedelta(0) <= delta <= timedelta(days=1)

        # An authenticated caller cannot specify another subject, grant, or record URL.
        for params in (
            {"subject": "demo-household-a"},
            {"url": "$synthetic_url"},
            {"days": 31},
            {"days": True},
            {"days": "7"},
            {"limit": 0},
            {"limit": 21},
            {"limit": 1.0},
            {"provider": "unknown"},
        ):
            result = await b.call_tool("list_events", {"provider": "brightwheel"} | params)
            assert result.isError and result.structuredContent is None
            content = result.content[0]
            assert isinstance(content, types.TextContent)
            assert "Invalid synthetic read arguments" in content.text
        assert (await b.call_tool("connection_status", {"household": "demo-household-a"})).isError
        assert (
            "provider disconnected"
            in (await alice.provider_action("brightwheel", "disconnect")).text
        )
        await assert_provider_error(a, "events", "brightwheel", "not_linked")
        assert await status(a) == {"brightwheel": "not_linked", "parentsquare": "connected"}
        assert await status(b) == dict.fromkeys(PROVIDERS, "connected")
        assert await read_records(b, "notices", provider="brightwheel")


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_graphical_provider_actions_and_mcp_failures(demo, provider):
    transport, _ = demo
    other = next(name for name in PROVIDERS if name != provider)
    async with connect(transport, "demo-household-a") as (client, session):
        assert (
            "existing connection unchanged"
            in (await client.provider_action(provider, "deny")).text.lower()
        )
        assert await status(session) == NOT_LINKED
        for name in PROVIDERS:
            assert (await client.provider_action(name, "link")).status_code == 200
        for action, message in (
            ("deny", "consent denied"),
            ("cancel", "authorization cancelled"),
            ("mfa_failed", "MFA failed"),
        ):
            response = await client.provider_action(provider, action)
            assert message in response.text
            assert (await status(session))[provider] == "connected"
            assert await read_records(session, "events", provider=provider)
        response = await client.provider_action(provider, "timeout")
        assert "Provider unavailable" in response.text
        await assert_provider_error(session, "events", provider, "provider_unavailable")
        assert (await status(session))[other] == "connected"
        assert (await client.provider_action(provider, "link")).status_code == 200
        response = await client.provider_action(provider, "expire")
        assert "Reconnect required" in response.text
        await assert_provider_error(session, "notices", provider, "provider_reconnect_required")
        assert await read_records(session, "notices", provider=other)
        assert (await client.provider_action(provider, "link")).status_code == 200
        assert await read_records(session, "notices", provider=provider)
        assert "Not linked" in (await client.provider_action(provider, "disconnect")).text
        await assert_provider_error(session, "events", provider, "not_linked")
        assert client.consent_visits == 1


async def test_sdk_rejects_mismatched_callback_state(demo):
    class WrongStateClient(SyntheticClient):
        async def receive_callback(self):
            code, _ = await super().receive_callback()
            return code, "different-synthetic-state"

    transport, _ = demo
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as browser:
        client = WrongStateClient(browser, "demo-household-a")
        async with httpx.AsyncClient(transport=transport, auth=client.oauth) as http:
            with pytest.raises(OAuthFlowError, match="state"):
                await http.get(RESOURCE)
        assert client.storage.tokens is None


async def test_sdk_refresh_and_reauthorization_after_expiry(demo):
    transport, clock = demo
    async with connect(transport, "demo-household-a") as (client, session):
        assert client.consent_visits == 1
        await client.provider_action("brightwheel", "link")
        initial = client.storage.tokens
        assert initial is not None
        clock.now += ACCESS_SECONDS + 1
        client.oauth.context.token_expiry_time = (
            1  # Advance the SDK's client-side expiry without sleeping.
        )
        assert (await status(session))["brightwheel"] == "connected"
        refreshed = client.storage.tokens
        assert refreshed is not None
        assert bool(
            initial.access_token != refreshed.access_token
            and initial.refresh_token != refreshed.refresh_token
        )
        assert client.consent_visits == 1
        clock.now += REFRESH_SECONDS + 1
        client.oauth.context.token_expiry_time = 1
        assert (await status(session))["brightwheel"] == "provider_reconnect_required"
        assert client.consent_visits == 2
        await client.provider_action("brightwheel", "link")
        assert (await status(session))["brightwheel"] == "connected"
