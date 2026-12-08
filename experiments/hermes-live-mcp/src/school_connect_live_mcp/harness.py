"""Disposable MCP SDK client smoke check. All client/browser state stays in memory."""

import argparse
import asyncio
import logging
import socket
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import httpx
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken
from mcp.shared.exceptions import McpError
from pydantic import AnyUrl

from .app import create_app, local_server
from .oauth import HOST, ISSUER, PORT, RESOURCE, SCOPE
from .web import CONSENT, MANAGE

CALLBACK = "http://127.0.0.1:27890/callback"
ORIGIN = {"Origin": ISSUER}


@dataclass
class MemoryClientStorage:
    tokens: OAuthToken | None = field(default=None, repr=False)
    client_info: OAuthClientInformationFull | None = field(default=None, repr=False)

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client_info = client_info


class HiddenInputs(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.values: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        name, value = values.get("name"), values.get("value")
        if tag == "input" and values.get("type") == "hidden" and name and value is not None:
            self.values[name] = value


def hidden_value(document: str, field: str) -> str:
    inputs = HiddenInputs()
    inputs.feed(document)
    return inputs.values[field]


def require(condition: bool, description: str) -> None:
    if not condition:
        raise RuntimeError(description)


class SyntheticClient:
    def __init__(self, browser: httpx.AsyncClient, household: str) -> None:
        self.browser = browser
        self.household = household
        self.storage = MemoryClientStorage()
        self.callback: tuple[str, str] | None = None
        self.consent_visits = 0
        self.oauth = OAuthClientProvider(
            server_url=RESOURCE,
            client_metadata=OAuthClientMetadata(
                redirect_uris=[AnyUrl(CALLBACK)],
                token_endpoint_auth_method="none",
                scope=SCOPE,
                client_name="Synthetic SDK check",
            ),
            storage=self.storage,
            redirect_handler=self.browser_consent,
            callback_handler=self.receive_callback,
        )

    async def browser_consent(self, url: str) -> None:
        require(url.startswith(f"{ISSUER}/authorize?"), "Expected local demo authorization")
        authorization = await self.browser.get(url)
        target = authorization.headers.get("location", "")
        require(
            authorization.status_code == 302 and target.startswith(f"{ISSUER}{CONSENT}?"),
            "Expected local consent",
        )
        view = await self.browser.get(target)
        require(view.status_code == 200, "Consent form unavailable")
        self.consent_visits += 1
        approval = await self.browser.post(
            CONSENT,
            data={"request": hidden_value(view.text, "request"), "decision": self.household},
            headers=ORIGIN,
        )
        target = approval.headers.get("location", "")
        require(
            approval.status_code == 303 and target.partition("?")[0] == CALLBACK,
            "Expected exact loopback callback",
        )
        # Capture what a local callback listener would receive without opening a browser or socket.
        values = parse_qs(urlsplit(target).query)
        self.callback = (values["code"][0], values["state"][0])

    async def receive_callback(self) -> tuple[str, str | None]:
        result, self.callback = self.callback, None
        if result is None:
            raise RuntimeError("Synthetic callback not received")
        return result

    async def provider_action(self, provider: str, action: str) -> httpx.Response:
        view = await self.browser.get(MANAGE)
        require(view.status_code == 200, "Synthetic management form unavailable")
        return await self.browser.post(
            MANAGE,
            data={"csrf": hidden_value(view.text, "csrf"), "provider": provider, "action": action},
            headers=ORIGIN,
        )


async def smoke(transport: httpx.AsyncBaseTransport | None = None) -> None:
    async with httpx.AsyncClient(base_url=ISSUER, transport=transport, trust_env=False) as browser:
        client = SyntheticClient(browser, "demo-household-a")
        async with (
            httpx.AsyncClient(auth=client.oauth, transport=transport, trust_env=False) as http,
            streamable_http_client(RESOURCE, http_client=http) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            tools = await session.list_tools()
            require(
                {tool.name for tool in tools.tools}
                == {"connection_status", "list_events", "list_notices"},
                "Unexpected MCP tools",
            )
            require(client.consent_visits == 1, "Expected one OAuth consent")
            for provider in ("brightwheel", "parentsquare"):
                response = await client.provider_action(provider, "link")
                require(
                    response.status_code == 200 and "connected after a read check" in response.text,
                    "Synthetic provider link failed",
                )
                result = await session.call_tool("list_events", {"provider": provider, "days": 7})
                require(
                    not result.isError and bool((result.structuredContent or {}).get("events")),
                    "No synthetic event",
                )
                response = await client.provider_action(provider, "disconnect")
                require(
                    response.status_code == 200 and "provider disconnected" in response.text,
                    "Synthetic disconnect failed",
                )
                result = await session.call_tool("list_notices", {"provider": provider})
                require(bool(result.isError), "Synthetic disconnect did not stop reads")


async def run_smoke(loopback_http: bool = False) -> None:
    app = create_app()
    if not loopback_http:
        async with app.router.lifespan_context(app), asyncio.timeout(15):
            await smoke(httpx.ASGITransport(app=app))
        return
    # Pre-bind exactly the configured demo address so a port conflict cannot hit another service.
    with socket.socket() as listener:
        listener.bind((HOST, PORT))
        server = local_server(app)
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            async with asyncio.timeout(15):
                await smoke()
        finally:
            server.should_exit = True
            await task


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the local synthetic MCP SDK and consent smoke check"
    )
    parser.add_argument(
        "--loopback-http",
        action="store_true",
        help="Use a real loopback socket on port 8765 in this process",
    )
    args = parser.parse_args()
    logging.getLogger("mcp").setLevel(logging.CRITICAL)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(run_smoke(args.loopback_http))
    except (RuntimeError, OSError, httpx.HTTPError, McpError, ExceptionGroup):
        parser.exit(
            1,
            "Synthetic SDK check failed. Set SCHOOL_CONNECT_DEMO=1, ensure port 8765 is free for HTTP mode, and run the tests.\n",
        )
    transport = "loopback HTTP" if args.loopback_http else "in-process ASGI"
    print(
        f"PASS: synthetic SDK discovery, DCR, S256 consent/callback, reads and disconnect for both providers ({transport})."
    )


if __name__ == "__main__":
    main()
