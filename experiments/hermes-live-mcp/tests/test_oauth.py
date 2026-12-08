import base64
import hashlib
import logging
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from school_connect_live_mcp.harness import CALLBACK, ORIGIN, hidden_value
from school_connect_live_mcp.oauth import (
    ACCESS_SECONDS,
    CONSENT_SECONDS,
    ISSUER,
    REFRESH_SECONDS,
    RESOURCE,
    SCOPE,
)
from school_connect_live_mcp.web import CONSENT, MANAGE

pytestmark = pytest.mark.anyio
VERIFIER = "s" * 64  # Fixed synthetic test proof, never used outside these in-process tests.
STATE = "synthetic-test-state"


def query(location):
    return {key: value[0] for key, value in parse_qs(urlsplit(location).query).items()}


def authorization(client_id, **changes):
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
    )
    return {
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "state": STATE,
        "scope": SCOPE,
        "response_type": "code",
        "resource": RESOURCE,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    } | changes


async def register(http, **changes):
    return await http.post(
        "/register",
        json={"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none"} | changes,
    )


async def approve(http, client_id):
    start = await http.get("/authorize", params=authorization(client_id))
    assert start.status_code == 302
    page = await http.get(start.headers["location"])
    assert page.status_code == 200
    post = {"request": hidden_value(page.text, "request"), "decision": "demo-household-a"}
    callback = await http.post(CONSENT, headers=ORIGIN, data=post)
    assert callback.status_code == 303
    assert callback.headers["location"].partition("?")[0] == CALLBACK
    assert query(callback.headers["location"])["state"] == STATE
    return query(callback.headers["location"])["code"]


def exchange(registered, code, **changes):
    return {
        "grant_type": "authorization_code",
        "client_id": registered,
        "code": code,
        "code_verifier": VERIFIER,
        "redirect_uri": CALLBACK,
        "resource": RESOURCE,
    } | changes


def refresh(registered, token, **changes):
    return {
        "grant_type": "refresh_token",
        "client_id": registered,
        "refresh_token": token,
        "resource": RESOURCE,
    } | changes


def bearer(token):
    return {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}


async def test_discovery_and_public_registration(demo):
    transport, _ = demo
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as http:
        unauth = await http.get("/mcp")
        assert unauth.status_code == 401
        assert (
            f'resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp"'
            in unauth.headers["www-authenticate"]
        )
        resource = (await http.get("/.well-known/oauth-protected-resource/mcp")).json()
        assert resource["scopes_supported"] == [SCOPE]
        assert resource["resource"] == RESOURCE
        assert resource["authorization_servers"] == [f"{ISSUER}/"]
        metadata = (await http.get("/.well-known/oauth-authorization-server")).json()
        assert metadata["issuer"] == f"{ISSUER}/"
        assert metadata["scopes_supported"] == [SCOPE]
        assert metadata["code_challenge_methods_supported"] == ["S256"]
        assert metadata["token_endpoint_auth_methods_supported"] == ["none"]
        assert metadata["registration_endpoint"] == f"{ISSUER}/register"
        assert not metadata.get("client_id_metadata_document_supported")
        response = await register(http)
        assert response.status_code == 201
        assert response.json()["scope"] == SCOPE
        assert response.json().get("client_secret") is None
        assert (
            await register(http, token_endpoint_auth_method="client_secret_post")
        ).status_code == 400
        assert (await register(http, scope="school.write")).status_code == 400
        malformed = await http.post(
            "/register", content="{", headers={"Content-Type": "application/json"}
        )
        assert malformed.status_code == 400


@pytest.mark.parametrize(
    "callback",
    [
        "https://example.invalid/callback",
        "http://localhost/callback",
        "http://127.0.0.1:8765/callback",
        "http://127.0.0.1:27890/callback?x=1",
        "http://localhost:27890/callback#f",
        "http://user@localhost:27890/callback",
        "http://127.0.0.1:27890/demo/manage",
    ],
)
async def test_registration_restricts_callback(demo, callback):
    transport, _ = demo
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as http:
        response = await register(http, redirect_uris=[callback])
        assert response.status_code == 400
        assert response.json()["error"] == "invalid_redirect_uri"
        assert "location" not in response.headers


async def test_authorize_rejects_mismatched_callback_resource_scope_and_pkce(demo):
    transport, _ = demo
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as http:
        client = (await register(http)).json()["client_id"]
        for updates in (
            {"redirect_uri": "http://127.0.0.1:27891/callback"},
            {"code_challenge_method": "plain"},
            {"code_challenge_method": None},
        ):
            response = await http.get("/authorize", params=authorization(client, **updates))
            assert response.status_code == 400 and "location" not in response.headers
        for updates in (
            {"resource": f"{ISSUER}/other"},
            {"scope": "school.write"},
            {"code_challenge": "short"},
            {"state": ""},
        ):
            response = await http.get("/authorize", params=authorization(client, **updates))
            target = response.headers["location"]
            assert target.partition("?")[0] == CALLBACK and "error" in query(target)


async def test_pkce_one_time_code_and_bound_rotating_refresh(demo, caplog):
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.WARNING, logger="httpx")
    transport, clock = demo
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as http:
        client = (await register(http)).json()["client_id"]
        other_client = (await register(http)).json()["client_id"]
        code = await approve(http, client)
        for update in (
            {"code_verifier": "x" * 64},
            {"code_verifier": "short"},
            {"client_id": other_client},
            {"redirect_uri": "http://127.0.0.1:27891/callback"},
            {"resource": f"{ISSUER}/other"},
        ):
            assert (
                await http.post("/token", data=exchange(client, code, **update))
            ).status_code == 400
        result = await http.post("/token", data=exchange(client, code))
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        first = result.json()
        assert first["scope"] == SCOPE and first["expires_in"] == ACCESS_SECONDS
        assert (await http.post("/token", data=exchange(client, code))).status_code == 400
        clock.now += ACCESS_SECONDS + 1
        assert (await http.get("/mcp", headers=bearer(first["access_token"]))).status_code == 401
        for update in (
            {"client_id": other_client},
            {"scope": "school.write"},
            {"resource": f"{ISSUER}/other"},
        ):
            assert (
                await http.post("/token", data=refresh(client, first["refresh_token"], **update))
            ).status_code == 400
        response = await http.post("/token", data=refresh(client, first["refresh_token"]))
        assert response.status_code == 200
        second = response.json()
        assert bool(
            first["refresh_token"] != second["refresh_token"]
            and first["access_token"] != second["access_token"]
        )
        assert (
            await http.post("/token", data=refresh(client, first["refresh_token"]))
        ).status_code == 400
        wrong_owner = await http.post(
            "/revoke", data={"client_id": other_client, "token": second["refresh_token"]}
        )
        assert wrong_owner.status_code == 200
        assert (await http.get("/mcp", headers=bearer(second["access_token"]))).status_code == 405
        revoked = await http.post(
            "/revoke", data={"client_id": client, "token": second["access_token"]}
        )
        assert revoked.status_code == 200
        assert (await http.get("/mcp", headers=bearer(second["access_token"]))).status_code == 401
        assert (
            await http.post("/token", data=refresh(client, second["refresh_token"]))
        ).status_code == 400
        app_logs = caplog.text
        for value in (
            code,
            VERIFIER,
            STATE,
            first["access_token"],
            first["refresh_token"],
            second["access_token"],
            second["refresh_token"],
        ):
            assert bool(value not in app_logs)


@pytest.mark.parametrize("decision", ["deny", "cancel"])
async def test_consent_requires_browser_and_post_and_deny_cancel_preserve_workspace(demo, decision):
    transport, _ = demo
    async with (
        httpx.AsyncClient(transport=transport, base_url=ISSUER) as http,
        httpx.AsyncClient(transport=transport, base_url=ISSUER) as other_browser,
    ):
        client = (await register(http)).json()["client_id"]
        await approve(http, client)
        start = await http.get("/authorize", params=authorization(client))
        target = start.headers["location"]
        view = await http.get(target)
        request = hidden_value(view.text, "request")
        post = {"request": request, "decision": decision}
        assert (
            await http.get(target, params={"request": request, "decision": decision})
        ).status_code == 400
        assert (await other_browser.get(target)).status_code == 403
        assert (await other_browser.post(CONSENT, data=post, headers=ORIGIN)).status_code == 403
        assert (await http.post(CONSENT, data=post)).status_code == 403
        done = await http.post(CONSENT, data=post, headers=ORIGIN)
        values = query(done.headers["location"])
        assert (
            done.status_code == 303
            and values["state"] == STATE
            and values["error"] == "access_denied"
        )
        assert "code" not in values
        assert (await http.post(CONSENT, data=post, headers=ORIGIN)).status_code == 403
        assert "Synthetic Household A" in (await http.get(MANAGE)).text


async def test_pending_code_and_refresh_expire(demo):
    transport, clock = demo
    async with httpx.AsyncClient(transport=transport, base_url=ISSUER) as http:
        client = (await register(http)).json()["client_id"]
        start = await http.get("/authorize", params=authorization(client))
        page = await http.get(start.headers["location"])
        clock.now += CONSENT_SECONDS + 1
        expired = await http.post(
            CONSENT,
            headers=ORIGIN,
            data={"request": hidden_value(page.text, "request"), "decision": "demo-household-a"},
        )
        assert expired.status_code == 403
        code = await approve(http, client)
        clock.now += 121
        assert (await http.post("/token", data=exchange(client, code))).status_code == 400
        code = await approve(http, client)
        tokens = (await http.post("/token", data=exchange(client, code))).json()
        clock.now += REFRESH_SECONDS + 1
        assert (
            await http.post("/token", data=refresh(client, tokens["refresh_token"]))
        ).status_code == 400
