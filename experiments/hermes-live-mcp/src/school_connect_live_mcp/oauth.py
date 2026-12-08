"""In-memory public-client OAuth for the loopback synthetic demo only."""

import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from mcp.server.auth.handlers.authorize import AuthorizationHandler
from mcp.server.auth.handlers.register import RegistrationHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import ClientAuthenticator
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import build_metadata
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .providers import HOUSEHOLDS

HOST = "127.0.0.1"
PORT = 8765
AUTHORITY = f"{HOST}:{PORT}"
ISSUER = f"http://{AUTHORITY}"
RESOURCE = f"{ISSUER}/mcp"
SCOPE = "school.read"
CONSENT_SECONDS = 300
ACCESS_SECONDS = 300
REFRESH_SECONDS = 3600
MAX_ENTRIES = 128
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")


@dataclass
class PendingConsent:
    client_id: str
    params: AuthorizationParams
    expires_at: float
    browser: str | None = None


@dataclass(frozen=True)
class TokenPair:
    access: AccessToken
    refresh: RefreshToken


def is_loopback_callback(uri: str) -> bool:
    url = urlsplit(uri)
    return (
        url.scheme == "http"
        and url.hostname in {HOST, "localhost", "::1"}
        and not url.username
        and not url.password
        and "@" not in url.netloc
        and url.port is not None
        and 1024 <= url.port <= 65535
        and url.port != PORT
        and "?" not in uri
        and "#" not in uri
        and not (url.path == "/demo" or url.path.startswith("/demo/"))
        and re.fullmatch(r"/[A-Za-z0-9/_~.-]*", url.path or "/") is not None
    )


class DemoOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """SDK authorization handlers verify client binding, exact callbacks and S256 proof."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.pending: dict[str, PendingConsent] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.access: dict[str, TokenPair] = {}
        self.refresh: dict[str, TokenPair] = {}

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if (
            client_info.client_id is None
            or client_info.token_endpoint_auth_method != "none"
            or set(client_info.grant_types) != {"authorization_code", "refresh_token"}
            or set(client_info.response_types) != {"code"}
            or client_info.scope != SCOPE
        ):
            raise RegistrationError("invalid_client_metadata", "Public read-only demo clients only")
        uris = client_info.redirect_uris or []
        if not 1 <= len(uris) <= 8 or not all(is_loopback_callback(str(uri)) for uri in uris):
            raise RegistrationError(
                "invalid_redirect_uri", "Expected an explicit loopback callback port"
            )
        if len(self.clients) >= MAX_ENTRIES:
            raise RegistrationError(
                "invalid_client_metadata", "Demo registration capacity reached; restart the demo"
            )
        self.clients[client_info.client_id] = client_info

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        if (
            not client.client_id
            or params.resource != RESOURCE
            or not params.redirect_uri_provided_explicitly
        ):
            raise AuthorizeError(
                "invalid_request", "Expected the local MCP resource and explicit callback"
            )
        if (
            not CHALLENGE.fullmatch(params.code_challenge)
            or not params.state
            or len(params.state) > 512
        ):
            raise AuthorizeError("invalid_request", "Expected S256 PKCE and client state")
        if params.scopes not in (None, [SCOPE]):
            raise AuthorizeError("invalid_scope", "Only the read-only school scope is supported")
        self._prune()
        if len(self.pending) >= MAX_ENTRIES:
            raise AuthorizeError(
                "temporarily_unavailable", "Demo consent capacity reached; retry later"
            )
        request_id = secrets.token_urlsafe(24)
        self.pending[request_id] = PendingConsent(
            client.client_id, params, self.clock() + CONSENT_SECONDS
        )
        return f"{ISSUER}/demo/consent?{urlencode({'request': request_id})}"

    def get_consent(self, request_id: str) -> PendingConsent | None:
        self._prune()
        return self.pending.get(request_id)

    def finish_consent(self, request_id: str, browser: str, decision: str) -> str | None:
        pending = self.get_consent(request_id)
        if not pending or pending.browser != browser:
            return None
        if decision not in HOUSEHOLDS and decision not in {"deny", "cancel"}:
            return None
        del self.pending[request_id]
        params = pending.params
        redirect = str(params.redirect_uri)
        if decision in {"deny", "cancel"}:
            description = (
                "Synthetic consent denied"
                if decision == "deny"
                else "Synthetic authorization cancelled"
            )
            return construct_redirect_uri(
                redirect, error="access_denied", error_description=description, state=params.state
            )
        if len(self.codes) >= MAX_ENTRIES:
            return construct_redirect_uri(
                redirect, error="temporarily_unavailable", state=params.state
            )
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code,
            client_id=pending.client_id,
            scopes=[SCOPE],
            expires_at=self.clock() + 120,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=True,
            resource=RESOURCE,
            subject=decision,
        )
        return construct_redirect_uri(redirect, code=code, state=params.state)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        self._prune()
        value = self.codes.get(authorization_code)
        return value if value and value.client_id == client.client_id else None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if self.codes.pop(authorization_code.code, None) is not authorization_code:
            raise TokenError("invalid_grant", "Authorization code already used")
        return self._issue(authorization_code.client_id, authorization_code.subject)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        self._prune()
        pair = self.refresh.get(refresh_token)
        return pair.refresh if pair and pair.refresh.client_id == client.client_id else None

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        pair = self.refresh.get(refresh_token.token)
        if pair is None or pair.refresh is not refresh_token:
            raise TokenError("invalid_grant", "Refresh token already used")
        if scopes != [SCOPE]:
            raise TokenError("invalid_scope", "Only the read-only school scope is supported")
        self._remove_pair(pair)
        return self._issue(refresh_token.client_id, refresh_token.subject)

    async def verify_token(self, token: str) -> AccessToken | None:
        value = await self.load_access_token(token)
        if (
            value
            and value.resource == RESOURCE
            and value.scopes == [SCOPE]
            and value.subject in HOUSEHOLDS
        ):
            return value
        return None

    async def load_access_token(self, token: str) -> AccessToken | None:
        self._prune()
        pair = self.access.get(token)
        return pair.access if pair and (pair.access.expires_at or 0) > self.clock() else None

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        pair = self.access.get(token.token) or self.refresh.get(token.token)
        if pair:
            self._remove_pair(pair)

    async def revoke_for_client(self, client_id: str, value: str) -> None:
        self._prune()
        pair = self.access.get(value) or self.refresh.get(value)
        if pair and pair.access.client_id == client_id:
            await self.revoke_token(pair.access)

    def _issue(self, client_id: str, subject: str | None) -> OAuthToken:
        self._prune()
        if subject not in HOUSEHOLDS:
            raise TokenError("invalid_grant", "Synthetic household required")
        if len(self.refresh) >= MAX_ENTRIES:
            raise TokenError("invalid_grant", "Demo token capacity reached; retry later")
        bound = {
            "client_id": client_id,
            "scopes": [SCOPE],
            "resource": RESOURCE,
            "subject": subject,
        }
        now = int(self.clock())
        access = AccessToken(
            token=secrets.token_urlsafe(32), expires_at=now + ACCESS_SECONDS, **bound
        )
        refresh = RefreshToken(
            token=secrets.token_urlsafe(32), expires_at=now + REFRESH_SECONDS, **bound
        )
        pair = TokenPair(access, refresh)
        self.access[access.token] = self.refresh[refresh.token] = pair
        return OAuthToken(
            access_token=access.token,
            refresh_token=refresh.token,
            expires_in=ACCESS_SECONDS,
            scope=SCOPE,
        )

    def _remove_pair(self, pair: TokenPair) -> None:
        self.access.pop(pair.access.token, None)
        self.refresh.pop(pair.refresh.token, None)

    def _prune(self) -> None:
        now = self.clock()
        for store in (self.pending, self.codes):
            for key, value in list(store.items()):
                if value.expires_at <= now:
                    del store[key]
        for pair in list(self.refresh.values()):
            if (pair.refresh.expires_at or 0) <= now:
                self._remove_pair(pair)


async def local_form(request: Request) -> dict[str, str] | None:
    if (
        request.headers.get("content-type", "").split(";", 1)[0]
        != "application/x-www-form-urlencoded"
    ):
        return None
    values = (await request.form()).multi_items()
    if any(not isinstance(value, str) for _, value in values) or len(
        {key for key, _ in values}
    ) != len(values):
        return None
    return {key: value for key, value in values if isinstance(value, str)}


def oauth_routes(issuer: DemoOAuthProvider) -> list[Route]:
    registration = ClientRegistrationOptions(
        enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
    )
    registration_handler = RegistrationHandler(issuer, registration)
    authorize_handler = AuthorizationHandler(issuer)
    authenticator = ClientAuthenticator(issuer)
    token_handler = TokenHandler(issuer, authenticator)
    # SDK metadata defaults to confidential methods; this issuer only registers public clients.
    metadata = build_metadata(
        AnyHttpUrl(ISSUER), None, registration, RevocationOptions(enabled=True)
    )
    metadata.token_endpoint_auth_methods_supported = ["none"]
    metadata.revocation_endpoint_auth_methods_supported = ["none"]

    def invalid() -> JSONResponse:
        return JSONResponse({"error": "invalid_request"}, status_code=400)

    async def discovery(request: Request) -> Response:
        return JSONResponse(metadata.model_dump(mode="json", exclude_none=True))

    async def register(request: Request) -> Response:
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
            return invalid()
        try:
            await request.json()
        except ValueError:
            return invalid()
        return await registration_handler.handle(request)

    async def authorize(request: Request) -> Response:
        params = request.query_params
        fields = {
            "client_id",
            "redirect_uri",
            "response_type",
            "resource",
            "code_challenge",
            "code_challenge_method",
            "state",
            "scope",
        }
        if (
            len(params.multi_items()) != len(params)
            or set(params) - fields
            or params.get("code_challenge_method") != "S256"
        ):
            return invalid()
        return await authorize_handler.handle(request)

    async def token(request: Request) -> Response:
        form = await local_form(request)
        if (
            not form
            or "authorization" in request.headers
            or form.get("resource", RESOURCE) != RESOURCE
        ):
            return invalid()
        common = {"grant_type", "client_id", "resource"}
        if form.get("grant_type") == "authorization_code":
            allowed = common | {"code", "redirect_uri", "code_verifier"}
            if not VERIFIER.fullmatch(form.get("code_verifier", "")) or set(form) - allowed:
                return invalid()
        elif form.get("grant_type") == "refresh_token":
            if set(form) - (common | {"refresh_token", "scope"}):
                return invalid()
            if "scope" in form and form["scope"] != SCOPE:
                return JSONResponse({"error": "invalid_scope"}, status_code=400)
        else:
            return invalid()
        return await token_handler.handle(request)

    async def revoke(request: Request) -> Response:
        form = await local_form(request)
        if (
            not form
            or "authorization" in request.headers
            or set(form) - {"client_id", "token", "token_type_hint"}
            or not {"client_id", "token"} <= set(form)
            or form.get("token_type_hint", "access_token") not in {"access_token", "refresh_token"}
        ):
            return invalid()
        client = await issuer.get_client(form["client_id"])
        if client is None:
            return JSONResponse({"error": "unauthorized_client"}, status_code=401)
        await issuer.revoke_for_client(form["client_id"], form["token"])
        return Response(status_code=200)

    return [
        Route("/.well-known/oauth-authorization-server", discovery),
        Route("/register", register, methods=["POST"]),
        Route("/authorize", authorize),
        Route("/token", token, methods=["POST"]),
        Route("/revoke", revoke, methods=["POST"]),
    ]
