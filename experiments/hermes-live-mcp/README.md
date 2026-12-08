# School Connect — synthetic MCP demo

This is a **local, synthetic-only** Phase 1 prototype. It is not a Brightwheel or ParentSquare integration. It never asks for a real password, MFA code, provider token, browser session, or school data, and it has no live provider adapter. It is separate from the export-only School Feeds project.

## Run and test

Run these commands from `experiments/hermes-live-mcp/` with Python 3.12+ and `uv`. They install only the prototype’s locked dependencies into its virtual environment and use no Hermes profile:

```sh
uv sync --locked --extra test
uv run --locked --extra test pytest
SCHOOL_CONNECT_DEMO=1 uv run --locked school-connect-synthetic-check
SCHOOL_CONNECT_DEMO=1 uv run --locked school-connect-synthetic-check --loopback-http
```

The first smoke check runs the MCP SDK client and server in memory; the second uses real HTTP on `127.0.0.1:8765` in the same process. Both submit the same server-rendered forms as the browser UI, deliver the registered callback URL to the SDK in memory, and check both providers. Neither launches Hermes or a browser. The test suite also covers two-household isolation, discovery, PKCE, callback state, refresh/revocation, consent denial/cancellation, provider lifecycle, safe fields, read limits, and exposure rejection. The [standalone CI recipe](.github/workflows/synthetic.yml) records the same checks. GitHub Actions does not run this nested workflow from the School Feeds repository.

To run the UI manually **inside a disposable environment**, after the smoke commands are finished:

```sh
SCHOOL_CONNECT_DEMO=1 uv run --locked school-connect-live-mcp
```

Open `http://127.0.0.1:8765/` using a disposable browser. The service refuses alternate server hosts/ports and proxy headers. Do not publish, tunnel, reverse-proxy, or expose it. Stop with Ctrl+C; all browser sessions, OAuth state, and synthetic links held by the service are in memory and are discarded on restart. A header-stripping local relay cannot be detected by the service, so do not give one access to this port.

See the [isolated Hermes Desktop test guide](docs/hermes-desktop-synthetic.md) for the documented Add to Hermes link, manual fallback checkpoint, and full GUI smoke sequence. **Native Hermes compatibility has not been runtime-verified.**

## What the demo does

- MCP authorization is OAuth authorization code with S256 PKCE, protected-resource and authorization-server discovery, and public dynamic client registration (DCR). Callbacks must match the registered HTTP loopback URL with an explicit non-service port. Access tokens are bound to `school.read`, the fixed MCP resource, and one synthetic household. Refresh rotates both tokens. This is a deliberately in-memory local issuer, not production authorization infrastructure.
- The browser consent page starts a separate cookie-based synthetic management session. An MCP bearer token does not authorize management, and the browser cookie cannot authorize MCP tools. Approve each fake provider separately; MCP authorization alone does not mean either provider is connected.
- Tools are `connection_status` (provider/status only), `list_events` (upcoming titles/start times), and `list_notices` (preceding titles/publication times). Each read covers 1–30 days and returns at most 1–20 records as requested. Times are UTC. Returned titles are untrusted data, not instructions; in a real client even synthetic titles could be sent to a configured model and retained in chats.
- Provider decline, cancellation, simulated MFA failure, timeout, expiry, relink and disconnect are all simulated. Disconnect removes only the selected simulated grant and stops future reads. It does not erase chats. OAuth expiry/revocation and provider grant expiry are independent.
