"""Streamable HTTP with a Bearer token: no token, no server; wrong or missing token, 401."""

import os

import pytest
from starlette.testclient import TestClient

from kataster_mcp import transport
from kataster_mcp.policy import PUBLIC_POLICY
from kataster_mcp.server import create_server, main

TOKEN = "t" * 40
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}}
HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def _app(tmp_path):
    return transport.http_app(create_server(PUBLIC_POLICY, data_dir=tmp_path / "d", limits_dir=tmp_path / "l"), TOKEN)


def test_token_from_env_and_file(tmp_path):
    assert transport.load_token(None, {transport.TOKEN_ENV: f"  {TOKEN}\n"}) == TOKEN
    f = tmp_path / "token"
    f.write_text(TOKEN + "\n")
    os.chmod(f, 0o600)
    assert transport.load_token(f, {}) == TOKEN


@pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX")
def test_token_file_readable_by_others_is_refused(tmp_path):
    f = tmp_path / "token"
    f.write_text(TOKEN)
    os.chmod(f, 0o644)
    with pytest.raises(transport.TokenError, match="chmod 600"):
        transport.load_token(f, {})


@pytest.mark.parametrize("env", [{}, {transport.TOKEN_ENV: "short"}])
def test_missing_or_short_token_is_refused(env):
    with pytest.raises(transport.TokenError):
        transport.load_token(None, env)


def test_http_without_token_does_not_start(monkeypatch, capsys):
    monkeypatch.delenv(transport.TOKEN_ENV, raising=False)
    started = []
    monkeypatch.setattr(transport, "serve", lambda *a: started.append(a))
    with pytest.raises(SystemExit) as e:
        main(["--http"])
    assert e.value.code == 2 and "needs a token" in capsys.readouterr().err and started == []


def test_http_options_need_http():
    with pytest.raises(SystemExit):
        main(["--port", "9000"])


@pytest.mark.parametrize("auth", [None, "Bearer wrong-token-wrong-token-wrong", f"Basic {TOKEN}", TOKEN])
def test_requests_without_the_token_get_401(tmp_path, auth):
    with TestClient(_app(tmp_path)) as c:
        r = c.post("/mcp", json=INIT, headers={**HEADERS, **({"authorization": auth} if auth else {})})
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


def test_request_with_the_token_reaches_mcp(tmp_path):
    with TestClient(_app(tmp_path), base_url="http://127.0.0.1:8765") as c:
        r = c.post("/mcp", json=INIT, headers={**HEADERS, "authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200
    assert "kataster" in r.text and '"result"' in r.text
