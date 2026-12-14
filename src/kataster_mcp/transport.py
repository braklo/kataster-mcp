"""Streamable HTTP transport for one user's own server, next to stdio (still the default).

A Bearer token is required: it is read from a file readable only by the owner (POSIX) or from the environment,
never from the command line. Without a token the HTTP server does not start. It listens on 127.0.0.1 unless
another address is given explicitly. No OAuth. Limits do not change: their state is per installation, so all
clients of one server share the daily owner cap and the pause.
"""

import hmac
import os
import stat
import sys
from pathlib import Path

TOKEN_ENV = "KATASTER_MCP_TOKEN"
MIN_TOKEN_LEN = 24
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


class TokenError(RuntimeError):
    pass


def load_token(token_file: Path | None, environ=os.environ) -> str:
    """The token from token_file (owner-only on POSIX) or from KATASTER_MCP_TOKEN; TokenError otherwise."""
    if token_file is not None:
        path = Path(token_file).expanduser()
        if not path.is_file():
            raise TokenError(f"Token file not found: {path}")
        if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise TokenError(f"Token file {path} is readable by others; run: chmod 600 {path}")
        token = path.read_text(encoding="utf-8").strip()
    else:
        token = (environ.get(TOKEN_ENV) or "").strip()
        if not token:
            raise TokenError(f"HTTP needs a token: --token-file <file with mode 600> or the {TOKEN_ENV} variable.")
    if len(token) < MIN_TOKEN_LEN:
        raise TokenError(f"The token is too short; use at least {MIN_TOKEN_LEN} random characters "
                         "(e.g. python -c 'import secrets; print(secrets.token_urlsafe(32))').")
    return token


class BearerAuth:
    """ASGI middleware: every HTTP request needs 'Authorization: Bearer <token>'; lifespan passes through."""

    def __init__(self, app, token: str):
        self.app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        got = dict(scope.get("headers") or []).get(b"authorization", b"")
        if not hmac.compare_digest(got, self._expected):
            await send({"type": "http.response.start", "status": 401,
                        "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
            await send({"type": "http.response.body", "body": b'{"error": "unauthorized"}'})
            return None
        return await self.app(scope, receive, send)


def http_app(mcp, token: str, host: str = DEFAULT_HOST):
    return BearerAuth(mcp.streamable_http_app(host=host), token)


def serve(mcp, token: str, host: str, port: int) -> None:
    import uvicorn  # comes with the MCP SDK

    if host not in LOOPBACK:
        print(f"kataster-mcp: listening on {host}:{port}, not only on this computer. Put it behind TLS "
              "(a reverse proxy); the token travels in every request.", file=sys.stderr)
    uvicorn.run(http_app(mcp, token, host), host=host, port=port, log_level="warning")
