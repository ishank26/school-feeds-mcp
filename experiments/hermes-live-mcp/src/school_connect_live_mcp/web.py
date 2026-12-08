"""Server-rendered synthetic consent and provider management; no token entry or scripts."""

import base64
import html
import json
import secrets
from dataclasses import dataclass
from hmac import compare_digest
from urllib.parse import parse_qs, urlencode, urlsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from .oauth import (
    CONSENT_SECONDS,
    ISSUER,
    MAX_ENTRIES,
    RESOURCE,
    SCOPE,
    DemoOAuthProvider,
    local_form,
)
from .providers import HOUSEHOLDS, PROVIDERS, SyntheticProviders

SERVER_NAME = "school-connect-synthetic-demo"
MANAGE = "/demo/manage"
CONSENT = "/demo/consent"
WORKSPACE_URL = f"{ISSUER}{MANAGE}"
WORKSPACE_COOKIE = "school_demo_workspace"
CONSENT_COOKIE = "school_demo_consent"
WORKSPACE_SECONDS = 3600
INSTALL_CONFIG = {"url": RESOURCE, "auth": "oauth", "trust": "untrusted"}
LABELS = {"brightwheel": "Brightwheel", "parentsquare": "ParentSquare"}
STATUSES = {
    "not_linked": "Not linked",
    "connected": "Connected",
    "provider_reconnect_required": "Reconnect required",
    "provider_unavailable": "Provider unavailable",
}
ACTIONS = {
    "link": "Approve synthetic provider consent",
    "deny": "Deny synthetic provider consent",
    "cancel": "Cancel synthetic provider consent",
    "mfa_failed": "Simulate MFA failure",
    "timeout": "Simulate provider timeout",
    "expire": "Simulate provider grant expiry",
    "disconnect": "Disconnect synthetic provider",
}


@dataclass(frozen=True)
class Workspace:
    subject: str
    csrf: str
    expires_at: float


def hermes_install_link() -> str:
    config = base64.urlsafe_b64encode(json.dumps(INSTALL_CONFIG, separators=(",", ":")).encode())
    return f"hermes://mcp/install?{urlencode({'name': SERVER_NAME, 'config': config.decode().rstrip('=')})}"


def page(title: str, content: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title} — synthetic demo</title>
<style>
:root{{color-scheme:dark;font:1rem/1.5 system-ui;background:#102033;color:#f3f7fa}}
body{{max-width:56rem;margin:auto;padding:1rem;overflow-wrap:anywhere}}
header,section{{background:#19324a;border:1px solid #587485;border-radius:.75rem;padding:1rem;margin-block:1rem}}
h1{{font-size:clamp(1.5rem,6vw,2.4rem);line-height:1.2}}a{{color:#aee1ff}}.warn{{color:#ffcf7d}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%, 19rem),1fr));gap:1rem}}
.grid section{{margin:0}}button,select{{font:inherit;max-width:100%;padding:.55rem;margin-block:.3rem}}
button{{cursor:pointer}}form label{{display:block}}.actions{{display:flex;flex-wrap:wrap;gap:.5rem}}
</style></head><body><header><h1>{title}</h1><p class="warn"><strong>Synthetic demo only.</strong>
No real passwords, MFA codes, provider accounts or school data. Do not enter any real credentials.</p></header>
<main>{content}</main></body></html>""",
        status_code=status,
    )


def home() -> HTMLResponse:
    link = html.escape(hermes_install_link(), quote=True)
    return page(
        "School Connect",
        f"""
<section><h2>Connect a disposable Hermes agent</h2>
<p><a href="{link}">Add to Hermes (synthetic demo)</a></p>
<p>Review the proposed server and selected agent before confirming. The link contains only a server name,
loopback URL and nonsecret settings. Native Hermes runtime compatibility is not yet verified.</p>
<p>Manual configuration reference: <code>{SERVER_NAME}</code>, <code>{RESOURCE}</code>,
<code>auth: oauth</code>, <code>trust: untrusted</code>. See the isolated test guide before opening the link.</p></section>
<section><h2>Manage synthetic providers</h2><p>First complete MCP consent in a disposable browser.
That authorizes Hermes, but does not link either provider. Return to <a href="{MANAGE}">Manage synthetic providers</a>
in the same browser to consent separately to Brightwheel or ParentSquare fixtures.</p>
<p>Only synthetic school-wide event and notice titles and times can be read. Returned text is untrusted;
it may be sent to your configured Hermes model and retained in chat. No provider is contacted.</p></section>""",
    )


def consent_page(request_id: str) -> HTMLResponse:
    safe_id = html.escape(request_id, quote=True)
    buttons = "".join(
        f'<button name="decision" value="{key}">Authorize {label}</button>'
        for key, label in HOUSEHOLDS.items()
    )
    return page(
        "Authorize synthetic MCP access",
        f"""
<section><p>Grant the Hermes test client <code>{SCOPE}</code> for one synthetic household: connection status,
school-wide event and notice titles and times only. This is separate from simulated provider consent.
Returned titles may be sent to the configured model and retained in chat.</p>
<p>After the client callback, visit <a href="{MANAGE}">Manage synthetic providers</a> in this browser.</p>
<form action="{CONSENT}" method="post"><input type="hidden" name="request" value="{safe_id}">
<div class="actions">{buttons}<button name="decision" value="deny">Deny MCP consent</button>
<button name="decision" value="cancel">Cancel MCP authorization</button></div></form></section>""",
    )


def workspace_page(
    providers: SyntheticProviders, workspace: Workspace | None, message: str = ""
) -> HTMLResponse:
    if workspace is None:
        return page(
            "Manage synthetic providers",
            f"""
<section><p>{html.escape(message) if message else "No active synthetic browser session."}</p>
<p>Use <a href="/">setup</a> and complete MCP consent in this browser first. Never paste a token or password here.</p></section>""",
        )
    csrf = html.escape(workspace.csrf, quote=True)
    cards = []
    for provider in PROVIDERS:
        status = STATUSES[providers.status(workspace.subject)[provider]]
        buttons = "".join(
            f'<button name="action" value="{key}">{label}</button>'
            for key, label in ACTIONS.items()
        )
        cards.append(f"""<section><h2>{LABELS[provider]} (synthetic)</h2><p>Status: <strong>{status}</strong></p>
<p>Simulated consent allows this demo to read synthetic school-wide event and notice titles and times only.</p>
<form action="{MANAGE}" method="post"><input type="hidden" name="csrf" value="{csrf}">
<input type="hidden" name="provider" value="{provider}"><div class="actions">{buttons}</div></form></section>""")
    return page(
        "Manage synthetic providers",
        f"""
<section><p>Browser session: <strong>{HOUSEHOLDS[workspace.subject]}</strong>.</p>
<p role="status">{html.escape(message)}</p><p>Provider expiry is independent of MCP authorization.
Disconnect stops new reads from that provider; it does not erase past chats.</p>
<form action="{MANAGE}/sign-out" method="post"><input type="hidden" name="csrf" value="{csrf}">
<button>Sign out of this browser</button></form></section><div class="grid">{"".join(cards)}</div>""",
    )


def web_routes(issuer: DemoOAuthProvider, providers: SyntheticProviders) -> list[Route]:
    sessions: dict[str, Workspace] = {}

    def get_workspace(request: Request) -> Workspace | None:
        key = request.cookies.get(WORKSPACE_COOKIE, "")
        workspace = sessions.get(key)
        if workspace and workspace.expires_at <= issuer.clock():
            sessions.pop(key, None)
            return None
        return workspace

    def csrf_ok(workspace: Workspace | None, form: dict[str, str] | None) -> bool:
        nonce = form.get("csrf", "") if form else ""
        return bool(workspace and compare_digest(workspace.csrf.encode(), nonce.encode()))

    async def setup(request: Request) -> Response:
        return home()

    async def consent(request: Request) -> Response:
        if request.method == "GET":
            request_id = request.query_params.get("request", "")
            pending = issuer.get_consent(request_id)
            if not pending or request.query_params.multi_items() != [("request", request_id)]:
                return page(
                    "Synthetic authorization expired",
                    "<p>Return to the client and authorize again.</p>",
                    400,
                )
            browser = request.cookies.get(CONSENT_COOKIE) or secrets.token_urlsafe(32)
            if pending.browser is not None and pending.browser != browser:
                return page(
                    "Synthetic authorization unavailable",
                    "<p>Return to the client and authorize again.</p>",
                    403,
                )
            pending.browser = browser
            response = consent_page(request_id)
            response.set_cookie(
                CONSENT_COOKIE,
                browser,
                max_age=CONSENT_SECONDS,
                path=CONSENT,
                httponly=True,
                samesite="lax",
            )
            return response
        form = await local_form(request)
        if (
            request.headers.get("origin") != ISSUER
            or not form
            or set(form) != {"request", "decision"}
        ):
            return page(
                "Synthetic authorization not accepted",
                "<p>Return to the client and authorize again.</p>",
                403,
            )
        subject = form["decision"]
        browser = request.cookies.get(CONSENT_COOKIE, "")
        target = issuer.finish_consent(form["request"], browser, subject)
        if target is None:
            return page(
                "Synthetic authorization unavailable",
                "<p>Return to the client and authorize again.</p>",
                403,
            )
        response = RedirectResponse(target, status_code=303)
        if subject in HOUSEHOLDS and "code" in parse_qs(urlsplit(target).query):
            now = issuer.clock()
            for key, value in list(sessions.items()):
                if value.expires_at <= now:
                    del sessions[key]
            # The previous workspace cookie is scoped only to the management route. At
            # capacity, retiring the oldest workspace cannot change an OAuth/provider grant.
            if len(sessions) >= MAX_ENTRIES:
                del sessions[next(iter(sessions))]
            key = secrets.token_urlsafe(32)
            sessions[key] = Workspace(subject, secrets.token_urlsafe(32), now + WORKSPACE_SECONDS)
            response.set_cookie(
                WORKSPACE_COOKIE,
                key,
                max_age=WORKSPACE_SECONDS,
                path=MANAGE,
                httponly=True,
                samesite="strict",
            )
        return response

    async def manage(request: Request) -> Response:
        workspace = get_workspace(request)
        if request.method == "GET":
            return workspace_page(providers, workspace)
        form = await local_form(request)
        if request.headers.get("origin") != ISSUER or not csrf_ok(workspace, form):
            return page(
                "Synthetic management request not accepted",
                "<p>Reload the management page and try again.</p>",
                403,
            )
        assert workspace and form
        provider, action = form.get("provider"), form.get("action")
        if (
            set(form) != {"provider", "action", "csrf"}
            or provider not in PROVIDERS
            or action not in ACTIONS
        ):
            return page(
                "Unsupported synthetic action", "<p>Return to the management page.</p>", 400
            )
        return workspace_page(
            providers, workspace, providers.change(workspace.subject, provider, action)
        )

    async def sign_out(request: Request) -> Response:
        if request.headers.get("origin") != ISSUER or not csrf_ok(
            get_workspace(request), await local_form(request)
        ):
            return page(
                "Synthetic management request not accepted",
                "<p>Reload the management page and try again.</p>",
                403,
            )
        sessions.pop(request.cookies.get(WORKSPACE_COOKIE, ""), None)
        response = workspace_page(providers, None, "Signed out of this synthetic browser session.")
        response.delete_cookie(WORKSPACE_COOKIE, path=MANAGE, httponly=True, samesite="strict")
        return response

    return [
        Route("/", setup),
        Route(CONSENT, consent, methods=["GET", "POST"]),
        Route(MANAGE, manage, methods=["GET", "POST"]),
        Route(f"{MANAGE}/sign-out", sign_out, methods=["POST"]),
    ]
