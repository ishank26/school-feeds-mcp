import base64
import json
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from school_connect_live_mcp.harness import ORIGIN, SyntheticClient, hidden_value
from school_connect_live_mcp.oauth import ISSUER, RESOURCE
from school_connect_live_mcp.web import MANAGE, SERVER_NAME, WORKSPACE_COOKIE

pytestmark = pytest.mark.anyio


class PageElements(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.elements = []
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def all(self, name):
        return [attrs for tag, attrs in self.elements if tag == name]


async def test_setup_is_responsive_and_hermes_link_only_contains_nonsecret_config(demo):
    transport, _ = demo
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as http:
        response = await http.get("/")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        elements = PageElements(response.text)
        viewport = [
            meta["content"] for meta in elements.all("meta") if meta.get("name") == "viewport"
        ]
        assert viewport == ["width=device-width, initial-scale=1"]
        assert "auto-fit" in response.text and "min(100%, 19rem)" in response.text
        assert (
            "No real passwords" in response.text
            and not elements.all("input")
            and not elements.all("script")
        )
        assert "Native Hermes runtime compatibility is not yet verified" in response.text
        (link,) = [a["href"] for a in elements.all("a") if a.get("href", "").startswith("hermes:")]
        decoded = urlsplit(link)
        assert (decoded.scheme, decoded.netloc, decoded.path, decoded.fragment) == (
            "hermes",
            "mcp",
            "/install",
            "",
        )
        query = parse_qs(decoded.query)
        assert set(query) == {"name", "config"} and query["name"] == [SERVER_NAME]
        (encoded,) = query["config"]
        config = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        assert config == {"url": RESOURCE, "auth": "oauth", "trust": "untrusted"}


async def test_workspace_cookie_csrf_logout_and_separate_mcp_identity(demo):
    transport, _ = demo
    async with (
        httpx.AsyncClient(transport=transport, base_url=ISSUER) as browser,
        httpx.AsyncClient(transport=transport, base_url=ISSUER) as other_browser,
    ):
        client = SyntheticClient(browser, "demo-household-a")
        async with httpx.AsyncClient(transport=transport, auth=client.oauth) as mcp:
            # A stateless endpoint replies 405 to authenticated GET; OAuth is still exercised by the SDK.
            assert (
                await mcp.get(RESOURCE, headers={"Accept": "text/event-stream"})
            ).status_code == 405
        view = await browser.get(MANAGE)
        assert "No real passwords" in view.text and "Synthetic Household A" in view.text
        elements = PageElements(view.text)
        assert all(entry.get("type") == "hidden" for entry in elements.all("input"))
        assert all(form.get("method") == "post" for form in elements.all("form"))
        assert not elements.all("script")
        (cookie,) = [cookie for cookie in browser.cookies.jar if cookie.name == WORKSPACE_COOKIE]
        assert cookie.path == MANAGE and cookie.has_nonstandard_attr("HttpOnly")
        assert cookie.get_nonstandard_attr("SameSite") == "strict"
        data = {
            "provider": "brightwheel",
            "action": "link",
            "csrf": hidden_value(view.text, "csrf"),
        }
        assert (await browser.post(MANAGE, data=data)).status_code == 403
        assert (
            await browser.post(MANAGE, headers=ORIGIN, data=data | {"csrf": "wrong"})
        ).status_code == 403
        assert (await other_browser.post(MANAGE, headers=ORIGIN, data=data)).status_code == 403
        assert (
            await browser.post(
                MANAGE, headers=ORIGIN, data=data | {"household": "demo-household-b"}
            )
        ).status_code == 400
        linked = await browser.post(MANAGE, headers=ORIGIN, data=data)
        assert linked.status_code == 200 and "Connected" in linked.text
        assert "No active synthetic browser session" in (await other_browser.get(MANAGE)).text
        assert (await browser.get("/mcp")).status_code == 401  # Cookie never authorizes MCP.
        tokens = client.storage.tokens
        assert tokens is not None
        auth = {"Authorization": f"Bearer {tokens.access_token}", "Accept": "text/event-stream"}
        assert (
            await other_browser.post(MANAGE, headers=ORIGIN | auth, data=data)
        ).status_code == 403
        logout = await browser.post(
            f"{MANAGE}/sign-out", data={"csrf": data["csrf"]}, headers=ORIGIN
        )
        assert logout.status_code == 200 and "Signed out" in logout.text
        assert (await browser.post(MANAGE, headers=ORIGIN, data=data)).status_code == 403
        assert (
            await other_browser.get("/mcp", headers=auth)
        ).status_code == 405  # Logout does not revoke MCP OAuth.


@pytest.mark.parametrize(
    "header",
    [
        {"Host": "localhost:8765"},
        {"Host": "demo.invalid"},
        {"Forwarded": "proto=https"},
        {"X-Forwarded-For": "127.0.0.1"},
        {"X-Forwarded-Host": "demo.invalid"},
        {"X-Forwarded-Proto": "https"},
        {"Via": "1.1 local-test"},
    ],
)
async def test_refuses_unsupported_host_and_proxy_headers_across_routes(demo, header):
    transport, _ = demo
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as http:
        for path in ("/", "/mcp", "/.well-known/oauth-protected-resource/mcp", "/register", MANAGE):
            assert (await http.get(path, headers=header)).status_code == 421


async def test_refuses_cross_origin_and_limits_body(demo):
    transport, _ = demo
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as http:
        assert (
            await http.get("/health", headers={"Origin": "http://localhost:8765"})
        ).status_code == 403
        assert (await http.get("/health", headers={"Origin": "null"})).status_code == 403
        assert (
            await http.get(
                "/health", headers=[("Host", "127.0.0.1:8765"), ("Host", "127.0.0.1:8765")]
            )
        ).status_code == 421
        oversized = await http.post("/register", content=b"x" * (64 * 1024 + 1))
        assert oversized.status_code == 413


async def test_refuses_nonloopback_peer_and_proxy_mount(demo):
    transport, _ = demo
    variants = (
        httpx.ASGITransport(app=transport.app, client=("192.0.2.2", 0)),
        httpx.ASGITransport(app=transport.app, root_path="/prefix"),
    )
    for guarded in variants:
        async with httpx.AsyncClient(transport=guarded, base_url=ISSUER) as http:
            assert (await http.get("/health")).status_code == 421
    async with httpx.AsyncClient(transport=transport, base_url="https://127.0.0.1:8765") as http:
        assert (await http.get("/health")).status_code == 421
