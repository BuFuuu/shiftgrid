"""Password and token gate for when shiftGRID listens beyond this machine.

On a loopback address (the default, 127.0.0.1) there is no password and no
token, but LocalOnly guards against websites in the operator's browser:

- a request whose Host header is not a loopback name (localhost, 127.x, ::1)
  is refused. That stops DNS rebinding, where a site points its own domain at
  127.0.0.1 so the browser lets its scripts read shiftGRID's responses;
- a state-changing request (anything but GET/HEAD/OPTIONS) sent from another
  site's page is refused (Origin / Sec-Fetch-Site). That stops a site from
  submitting forms to the local UI or API.

On any other address (HOST=0.0.0.0, a LAN IP, ...), or on loopback with
--require-auth (SHIFTGRID_REQUIRE_AUTH=true):

- the web UI asks for a password and then keeps the operator signed in with a
  random session cookie (HttpOnly, SameSite=Strict, held only in memory);
- the agent API needs `Authorization: Bearer <token>` on every request
  except the two bootstrap calls, GET /api/v1/help and GET /api/v1/agent-id
  (PUBLIC_API_CALLS). They serve only static text, never project data, and
  tell the agent that a token is needed. A signed-in operator's session
  cookie is accepted too, so the UI's "Agent API docs" link still works.

LocalOnly stays on for loopback even with the password, as a second layer.

The password and token are random for each start (or taken from
SHIFTGRID_PASSWORD / SHIFTGRID_API_TOKEN) and printed to the console.

Both gates are pure ASGI middleware, added outside everything else, so a
request without credentials never reaches Flask, FastAPI or the request lock.
They use only the standard library.
"""
from __future__ import annotations

import asyncio
import hmac
import html
import ipaddress
import json
import os
import secrets
import string
import time
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs

COOKIE_NAME = "shiftgrid_session"
LOGIN_PATH = "/login"
LOGOUT_PATH = "/logout"
SESSION_TTL = 12 * 3600          # seconds a sign-in lasts
MIN_SECRET_LEN = 16              # for secrets given through the environment
MAX_LOGIN_BODY = 4096            # bytes
FAILED_LOGIN_DELAY = 1.0         # seconds added to every failed sign-in
LOCKOUT_FAILURES = 10            # failed sign-ins per address ...
LOCKOUT_WINDOW = 15 * 60         # ... within this many seconds lock it out
MAX_TRACKED_CLIENTS = 10000      # cap on addresses with failed sign-ins on record

# The only API calls that work without a token: the agent's front door and its
# id. Both return static text (the guide, an id and how to use it), never
# project data. Matched exactly on method and the decoded path that the router
# itself sees, so no other route can slip through.
PUBLIC_API_CALLS = frozenset({
    ("GET", "/api/v1/help"),
    ("GET", "/api/v1/agent-id"),
})

# Shown to agents at the top of those two responses while the token is needed.
TOKEN_NOTICE = (
    "**Token required.** This shiftGRID requires an API token, so every request "
    "except `GET /api/v1/help` and `GET /api/v1/agent-id` must carry "
    "`Authorization: Bearer <token>`. Without it you get 401. The operator gives "
    "you the token (it is shown in the console where shiftGRID was started); if "
    "you don't have it, ask for it. Never write it into notes, observations or "
    "findings.\n\n"
)


_TRUTHY = {"1", "true", "yes", "on"}


def auth_forced() -> bool:
    """--require-auth / SHIFTGRID_REQUIRE_AUTH: password and token on loopback too."""
    return os.environ.get("SHIFTGRID_REQUIRE_AUTH", "").strip().lower() in _TRUTHY


def listen_host() -> str:
    """The address the servers bind to (HOST, default 127.0.0.1)."""
    return os.environ.get("HOST", "127.0.0.1")


def is_local_host(host: str) -> bool:
    """True only for loopback addresses. Anything else, an empty value
    included, counts as reachable from the network."""
    h = (host or "").strip().strip("[]").lower()
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


class AuthConfig:
    """The secrets plus the in-memory session and failed-sign-in state."""

    def __init__(self, password: str, api_token: str, oracle_token: str):
        self.password = password
        self.api_token = api_token
        # A separate token for oracles. Presenting it pins the caller's role to
        # 'oracle', so it reaches only the oracle endpoints (Api.oracle_access)
        # no matter what X-Agent-Role it sends. The normal agent token with an
        # X-Agent-Role: oracle header is confined the same way.
        self.oracle_token = oracle_token
        self._sessions: dict[str, float] = {}      # session id -> expiry
        self._failures: dict[str, list[float]] = {}  # client address -> times

    @classmethod
    def from_env(cls, host: str) -> "AuthConfig | None":
        """The gate's configuration, or None on a loopback address unless
        --require-auth is set."""
        if is_local_host(host) and not auth_forced():
            return None
        password = _secret_from_env("SHIFTGRID_PASSWORD") or _random_secret(24)
        api_token = _secret_from_env("SHIFTGRID_API_TOKEN") or _random_secret(43)
        oracle_token = _secret_from_env("SHIFTGRID_ORACLE_TOKEN") or _random_secret(43)
        if len({password, api_token, oracle_token}) != 3:
            raise SystemExit(
                "SHIFTGRID_PASSWORD, SHIFTGRID_API_TOKEN and SHIFTGRID_ORACLE_TOKEN must all differ."
            )
        return cls(password, api_token, oracle_token)

    # -- secrets -----------------------------------------------------------
    def password_ok(self, given: str) -> bool:
        return hmac.compare_digest(given.encode(), self.password.encode())

    def token_ok(self, given: str) -> bool:
        return hmac.compare_digest(given.encode(), self.api_token.encode())

    def oracle_token_ok(self, given: str) -> bool:
        return hmac.compare_digest(given.encode(), self.oracle_token.encode())

    # -- sessions ----------------------------------------------------------
    def new_session(self) -> str:
        now = time.time()
        self._sessions = {s: exp for s, exp in self._sessions.items() if exp > now}
        sid = secrets.token_urlsafe(32)
        self._sessions[sid] = now + SESSION_TTL
        return sid

    def session_ok(self, sid: str | None) -> bool:
        if not sid:
            return False
        expiry = self._sessions.get(sid)
        if expiry is None:
            return False
        if expiry <= time.time():
            self._sessions.pop(sid, None)
            return False
        return True

    def end_session(self, sid: str | None) -> None:
        if sid:
            self._sessions.pop(sid, None)

    # -- failed sign-ins -----------------------------------------------------
    def _recent_failures(self, client: str) -> list[float]:
        cutoff = time.time() - LOCKOUT_WINDOW
        recent = [t for t in self._failures.get(client, []) if t > cutoff]
        if recent:
            self._failures[client] = recent
        else:
            self._failures.pop(client, None)
        return recent

    def locked_out(self, client: str) -> bool:
        return len(self._recent_failures(client)) >= LOCKOUT_FAILURES

    def record_failure(self, client: str) -> None:
        if len(self._failures) >= MAX_TRACKED_CLIENTS:
            # Many addresses failing at once: forget the stale ones so this
            # table can't grow without bound.
            for c in list(self._failures):
                self._recent_failures(c)
            if len(self._failures) >= MAX_TRACKED_CLIENTS:
                self._failures.clear()
        self._failures.setdefault(client, []).append(time.time())

    def clear_failures(self, client: str) -> None:
        self._failures.pop(client, None)

    # -- console -------------------------------------------------------------
    def console_banner(self, host: str) -> str:
        red, yellow, bold, reset = "\033[1;31m", "\033[1;33m", "\033[1m", "\033[0m"
        bar = "=" * 62
        local = is_local_host(host)
        color = yellow if local else red
        if local:
            head = f"  Listening on {host} (localhost only). Password and token\n  required anyway (--require-auth)."
        else:
            head = f"  Listening on {host}: reachable from the network.\n  Password and token required."
        lines = [
            f"\n{color}{bar}{reset}",
            f"{color}{head}{reset}",
            f"  Web UI password:  {bold}{self.password}{reset}",
            f"  Agent API token:  {bold}{self.api_token}{reset}",
            f"  Oracle API token: {bold}{self.oracle_token}{reset}  (for oracles; scoped to the oracle endpoints)",
            "  Agents send it on every request:",
            f"    Authorization: Bearer {self.api_token}",
        ]
        if not local:
            lines += [
                f"{red}  Traffic is plain HTTP: anyone on the network path can read it,{reset}",
                f"{red}  password and token included. Use a trusted network.{reset}",
            ]
        lines.append(f"{color}{bar}{reset}\n")
        return "\n".join(lines)


def local_banner(host: str) -> str:
    """Console note for loopback without --require-auth."""
    green, reset = "\033[1;32m", "\033[0m"
    bar = "=" * 62
    return (
        f"\n{green}{bar}{reset}\n"
        f"{green}  Listening on {host} (localhost only).{reset}\n"
        f"  No password or API token is enforced: only this machine can\n"
        f"  connect. Start with --require-auth to enforce them anyway.\n"
        f"{green}{bar}{reset}\n"
    )


_SECRET_ALPHABET = string.ascii_letters + string.digits


def _random_secret(length: int) -> str:
    """Letters and digits only, so a double click in the console selects the
    whole value. 24 characters are about 143 bits, 43 about 256."""
    return "".join(secrets.choice(_SECRET_ALPHABET) for _ in range(length))


def _secret_from_env(name: str) -> str | None:
    value = os.environ.get(name)
    if value is None or value == "":
        return None
    if len(value) < MIN_SECRET_LEN or not value.isprintable() or " " in value:
        raise SystemExit(
            f"{name} must be at least {MIN_SECRET_LEN} printable characters without "
            f"spaces. Leave it unset to get a random one."
        )
    return value


# -- ASGI helpers --------------------------------------------------------------

def _header(scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _session_id(scope) -> str | None:
    raw = _header(scope, b"cookie")
    if not raw:
        return None
    try:
        jar = SimpleCookie()
        jar.load(raw)
    except CookieError:
        return None
    morsel = jar.get(COOKIE_NAME)
    return morsel.value if morsel else None


def _client(scope) -> str:
    client = scope.get("client")
    return client[0] if client else "unknown"


def _as_oracle(scope):
    """A copy of the ASGI scope with `X-Agent-Role` pinned to `oracle`, so the
    holder of the oracle token is scoped to the oracle endpoints whatever role
    header it sent (or omitted). The identity headers it sent are left intact."""
    headers = [(k, v) for (k, v) in scope.get("headers", []) if k.lower() != b"x-agent-role"]
    headers.append((b"x-agent-role", b"oracle"))
    new_scope = dict(scope)
    new_scope["headers"] = headers
    return new_scope


async def _respond(send, status: int, body: bytes, content_type: str, extra=()) -> None:
    headers = [
        (b"content-type", content_type.encode()),
        (b"content-length", str(len(body)).encode()),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
        *extra,
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _redirect(send, location: str, extra=()) -> None:
    await _respond(send, 303, b"", "text/plain", [(b"location", location.encode()), *extra])


async def _pass_lifespan_or_refuse(app, scope, receive, send) -> bool:
    """Handle non-HTTP scopes. Returns True when the scope was dealt with."""
    if scope["type"] == "http":
        return False
    if scope["type"] == "lifespan":
        await app(scope, receive, send)
    elif scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
    return True


async def _read_body(receive, limit: int) -> bytes | None:
    """The request body, or None once it grows past `limit`."""
    body = b""
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        body += message.get("body", b"")
        if len(body) > limit:
            return None
        if not message.get("more_body"):
            return body


# -- loopback guard ---------------------------------------------------------------

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _host_name(host_header: str) -> str:
    """The name part of a Host header: 'localhost:8000' -> 'localhost',
    '[::1]:8001' -> '::1'. Strict: anything but a name plus an optional
    numeric port comes back as '', which no check treats as local."""
    h = host_header.strip()
    if h.startswith("["):
        name, sep, rest = h[1:].partition("]")
        port_ok = rest == "" or (rest.startswith(":") and rest[1:].isdigit())
        return name if sep and port_ok else ""
    name, sep, port = h.partition(":")
    if sep and not port.isdigit():
        return ""
    return name


def _origin_is_local(origin: str) -> bool:
    """True for an Origin like http://localhost:8000; False for other sites,
    'null' (sandboxed frames, file://) and anything unparsable."""
    scheme, sep, rest = origin.partition("://")
    if not sep or scheme not in ("http", "https"):
        return False
    return is_local_host(_host_name(rest.split("/", 1)[0]))


class LocalOnly:
    """Guard for the loopback (no password) mode, against websites open in the
    operator's browser. Refuses non-loopback Host headers (DNS rebinding) and
    state-changing requests made from another site's page (cross-site forms)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if await _pass_lifespan_or_refuse(self.app, scope, receive, send):
            return
        host = _header(scope, b"host")
        if host is not None and not is_local_host(_host_name(host)):
            await _respond(send, 421, (
                "This shiftGRID only answers on localhost, 127.0.0.1 or [::1]. "
                "Open it under one of those names.\n").encode(), "text/plain; charset=utf-8")
            return
        if scope.get("method") not in _SAFE_METHODS:
            origin = _header(scope, b"origin")
            fetch_site = (_header(scope, b"sec-fetch-site") or "").lower()
            if (origin is not None and not _origin_is_local(origin)) or fetch_site == "cross-site":
                await _respond(send, 403, b"Cross-site request refused.\n",
                               "text/plain; charset=utf-8")
                return
        await self.app(scope, receive, send)


# -- web UI gate -----------------------------------------------------------------

_LOGIN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>shiftGRID sign in</title>
<style>
 body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
  font-family:system-ui,sans-serif;background:#0f1218;color:#e6e8ee}}
 form{{background:#181c25;padding:32px;border-radius:10px;width:300px;
  box-shadow:0 8px 30px rgba(0,0,0,.4)}}
 h1{{font-size:20px;margin:0 0 20px}} input::placeholder{{color:#6b7280}}
 input{{width:100%;box-sizing:border-box;padding:10px;border-radius:6px;border:1px solid #333a49;
  background:#0f1218;color:inherit;font-size:14px}}
 button{{margin-top:14px;width:100%;padding:10px;border:0;border-radius:6px;
  background:#3b6cf6;color:#fff;font-size:14px;cursor:pointer}}
 .err{{color:#ff6b6b;margin:12px 0 0;font-size:13px}}
</style></head><body>
<form method="post" action="{action}">
 <h1>shiftGRID</h1>
 <input type="password" name="password" placeholder="password" autocomplete="current-password" autofocus required maxlength="512">
 <button type="submit">Sign in</button>
 {error}
</form></body></html>"""

_PAGE_HEADERS = (
    (b"x-frame-options", b"DENY"),
    # Not no-referrer: with that, browsers send "Origin: null" on the page's
    # own form post, which the cross-site check would refuse.
    (b"referrer-policy", b"same-origin"),
    (b"content-security-policy",
     b"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"),
)


def _cookie_header(scope, value: str, max_age: int) -> tuple[bytes, bytes]:
    parts = [f"{COOKIE_NAME}={value}", "Path=/", "HttpOnly", "SameSite=Strict", f"Max-Age={max_age}"]
    if scope.get("scheme") == "https":
        parts.append("Secure")
    return (b"set-cookie", "; ".join(parts).encode())


def _same_origin_post(scope) -> bool:
    """True unless the request plainly comes from another site's page: an
    Origin other than this server's own address, or Sec-Fetch-Site saying
    cross-site. Clients that send neither (agents, curl) pass."""
    fetch_site = (_header(scope, b"sec-fetch-site") or "").lower()
    if fetch_site == "same-origin":
        return True
    if fetch_site == "cross-site":
        return False
    origin = _header(scope, b"origin")
    if origin is None:
        return True
    host = (_header(scope, b"host") or "").strip().lower()
    scheme = scope.get("scheme", "http")
    return bool(host) and origin.strip().lower() == f"{scheme}://{host}"


class OperatorAuth:
    """Gate for the web UI: a sign-in page, then a session cookie."""

    def __init__(self, app, auth: AuthConfig):
        self.app = app
        self.auth = auth

    async def __call__(self, scope, receive, send):
        if await _pass_lifespan_or_refuse(self.app, scope, receive, send):
            return
        path = scope.get("path", "")
        if path == LOGIN_PATH:
            await self._login(scope, receive, send)
            return
        if path == LOGOUT_PATH:
            self.auth.end_session(_session_id(scope))
            await _redirect(send, LOGIN_PATH, [_cookie_header(scope, "", 0)])
            return
        if self.auth.session_ok(_session_id(scope)):
            await self.app(scope, receive, send)
            return
        accept = _header(scope, b"accept") or ""
        if scope.get("method") in ("GET", "HEAD") and "text/html" in accept:
            await _redirect(send, LOGIN_PATH)
        else:
            await _respond(send, 401, b"Sign in required.\n", "text/plain; charset=utf-8")

    async def _login(self, scope, receive, send):
        method = scope.get("method")
        if method in ("GET", "HEAD"):
            if self.auth.session_ok(_session_id(scope)):
                await _redirect(send, "/")
            else:
                await self._page(send, 200, "")
            return
        if method != "POST":
            await _respond(send, 405, b"Method not allowed.\n", "text/plain; charset=utf-8",
                           [(b"allow", b"GET, POST")])
            return

        if not _same_origin_post(scope):
            # Another site's page posting to the sign-in form can't get in, but
            # its wrong guesses would lock the operator's own address out.
            await _respond(send, 403, b"Cross-site sign-in refused.\n", "text/plain; charset=utf-8")
            return
        client = _client(scope)
        if self.auth.locked_out(client):
            await self._page(send, 429, "Too many failed attempts. Try again later.")
            return
        body = await _read_body(receive, MAX_LOGIN_BODY)
        if body is None:
            await _respond(send, 413, b"Request too large.\n", "text/plain; charset=utf-8")
            return
        fields = parse_qs(body.decode("utf-8", "replace"), max_num_fields=5)
        given = (fields.get("password") or [""])[0]
        if given and self.auth.password_ok(given):
            self.auth.clear_failures(client)
            sid = self.auth.new_session()
            await _redirect(send, "/", [_cookie_header(scope, sid, SESSION_TTL)])
            return
        self.auth.record_failure(client)
        await asyncio.sleep(FAILED_LOGIN_DELAY)
        await self._page(send, 401, "Wrong password.")

    async def _page(self, send, status: int, error: str):
        err = f'<p class="err">{html.escape(error)}</p>' if error else ""
        body = _LOGIN_PAGE.format(action=LOGIN_PATH, error=err).encode()
        await _respond(send, status, body, "text/html; charset=utf-8", _PAGE_HEADERS)


# -- agent API gate ------------------------------------------------------------------

class ApiAuth:
    """Gate for the agent API: a bearer token (or a signed-in operator's cookie)."""

    def __init__(self, app, auth: AuthConfig):
        self.app = app
        self.auth = auth

    async def __call__(self, scope, receive, send):
        if await _pass_lifespan_or_refuse(self.app, scope, receive, send):
            return
        authz = _header(scope, b"authorization") or ""
        scheme, _, raw = authz.partition(" ")
        token = raw.strip()
        bearer = scheme.lower() == "bearer" and bool(token)
        # The oracle token authenticates an oracle and pins its role to 'oracle'
        # in the scope, whatever X-Agent-Role it sent (or didn't). From there the
        # deny-by-default oracle scoping (Api.oracle_access) confines it to the
        # oracle endpoints -- it can reach no project data and not even /help. A
        # forged or missing role header cannot widen that. Checked before the
        # public calls so an oracle token on /help or /agent-id is refused too.
        if bearer and self.auth.oracle_token_ok(token):
            await self.app(_as_oracle(scope), receive, send)
            return
        if (scope.get("method"), scope.get("path")) in PUBLIC_API_CALLS:
            await self.app(scope, receive, send)
            return
        if bearer and self.auth.token_ok(token):
            await self.app(scope, receive, send)
            return
        if self.auth.session_ok(_session_id(scope)):
            await self.app(scope, receive, send)
            return
        body = json.dumps({
            "error": "api_token_required",
            "message": (
                "This shiftGRID requires an API token, so every API request except "
                "GET /api/v1/help and GET /api/v1/agent-id needs the header "
                "'Authorization: Bearer <token>'. Ask the operator for the token: it is "
                "shown in the console where shiftGRID was started. An oracle uses the "
                "separate oracle token shown there, not the agent token."
            ),
        }).encode()
        await _respond(send, 401, body, "application/json",
                       [(b"www-authenticate", b'Bearer realm="shiftGRID"')])
