import logging
import sys

import pytest

from school_connect_live_mcp import app, harness
from school_connect_live_mcp.oauth import HOST, ISSUER, PORT


@pytest.mark.parametrize(
    "args", [["--host", "0.0.0.0"], ["--host", "localhost"], ["--port", "8000"]]
)
def test_server_cli_rejects_any_other_bind(monkeypatch, capsys, args):
    monkeypatch.setenv("SCHOOL_CONNECT_DEMO", "1")
    monkeypatch.setattr(sys, "argv", ["school-connect-live-mcp", *args])
    with pytest.raises(SystemExit) as exc:
        app.main()
    assert exc.value.code == 2
    assert "do not proxy or expose it" in capsys.readouterr().err


@pytest.mark.parametrize("demo,issuer", [("0", ISSUER), ("1", "https://example.invalid")])
def test_server_cli_requires_demo_and_canonical_issuer(monkeypatch, demo, issuer):
    monkeypatch.setenv("SCHOOL_CONNECT_DEMO", demo)
    monkeypatch.setenv("SCHOOL_CONNECT_ISSUER", issuer)
    monkeypatch.setattr(sys, "argv", ["school-connect-live-mcp"])
    with pytest.raises(SystemExit) as exc:
        app.main()
    assert exc.value.code == 2


def test_cli_server_configuration_disables_proxy_ws_and_access_logs(monkeypatch):
    monkeypatch.setenv("SCHOOL_CONNECT_DEMO", "1")
    monkeypatch.delenv("SCHOOL_CONNECT_ISSUER", raising=False)
    monkeypatch.setattr(logging.getLogger("mcp.server"), "level", logging.NOTSET)
    server = app.local_server(app.create_app())
    assert (server.config.host, server.config.port) == (HOST, PORT)
    assert not server.config.proxy_headers and not server.config.access_log
    assert server.config.ws == "none"
    assert logging.getLogger("mcp.server").getEffectiveLevel() == logging.CRITICAL


def test_cli_harness_prints_only_sanitized_result(monkeypatch, capsys):
    monkeypatch.setenv("SCHOOL_CONNECT_DEMO", "1")
    monkeypatch.delenv("SCHOOL_CONNECT_ISSUER", raising=False)
    monkeypatch.setattr(sys, "argv", ["school-connect-synthetic-check"])
    monkeypatch.setattr(logging.getLogger("mcp"), "level", logging.NOTSET)
    monkeypatch.setattr(logging.getLogger("httpx"), "level", logging.NOTSET)
    harness.main()
    captured = capsys.readouterr()
    assert captured.err == ""
    assert (
        captured.out
        == "PASS: synthetic SDK discovery, DCR, S256 consent/callback, reads and disconnect for both providers (in-process ASGI).\n"
    )
