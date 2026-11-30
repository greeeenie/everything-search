"""The gateway's read-only Samokat OAuth client and integration routes."""

import asyncio
from base64 import urlsafe_b64encode
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from html import escape
import json
from math import isfinite
import os
from pathlib import Path
import re
import secrets
import sqlite3
from time import time
from urllib.parse import urlencode, urlsplit

from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from .network import AccessError, validate_url


AUTHORIZE_URL = "https://auth.samokat.ru/oauth2/authorize"
TOKEN_URL = "https://auth.samokat.ru/oauth2/token"
REVOKE_URL = "https://auth.samokat.ru/oauth2/revoke"
DEFAULT_MCP_URL = "https://ai.samokat.ru/mcp"
DEFAULT_SCOPE = "mcp.samokat.showcase:view"
CIMD_PATH = "/.well-known/samokat-client.json"
CONNECT_PATH = "/integrations/samokat/connect"
CALLBACK_PATH = "/integrations/samokat/callback"
STATE_COOKIE = "research_samokat_state"
STATE_TTL = 600
PUBLIC_PATHS = {CIMD_PATH, CONNECT_PATH, CALLBACK_PATH}


@dataclass(frozen=True)
class SamokatToken:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    scope: str
    expires_at: float | None
    client_id: str


class SamokatOAuthClient:
    def __init__(self, settings, transport, *, memory_db=None):
        self.database = settings.database
        self.memory_db = memory_db
        if self.database == ":memory:" and self.memory_db is None:
            self.memory_db = sqlite3.connect(self.database)
        self.transport = transport
        self.base_url = settings.public_base_url.rstrip("/")
        self.mcp_url = os.getenv("RESEARCH_SAMOKAT_MCP_URL") or DEFAULT_MCP_URL
        self.scope = " ".join((os.getenv("RESEARCH_SAMOKAT_SCOPES") or DEFAULT_SCOPE).split()) or DEFAULT_SCOPE
        self.configured_client_id = os.getenv("RESEARCH_SAMOKAT_CLIENT_ID", "").strip()
        self.lock = asyncio.Lock()
        self.use_env_token = True
        self.initialized = False

    def client_id(self, base=""):
        base = base or self.base_url
        return self.configured_client_id or (base + CIMD_PATH if base else "")

    @contextmanager
    def _connect(self):
        if not self.initialized and self.memory_db is None:
            Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        db = self.memory_db if self.memory_db is not None else sqlite3.connect(self.database)
        try:
            with db:
                if not self.initialized:
                    db.execute("""
                        CREATE TABLE IF NOT EXISTS upstream_oauth_tokens (
                            provider TEXT PRIMARY KEY, access_token TEXT NOT NULL, refresh_token TEXT,
                            scope TEXT, expires_at REAL, updated_at REAL NOT NULL, meta TEXT
                        )
                    """)
                yield db
            self.initialized = True
        finally:
            if self.memory_db is None:
                db.close()

    def current_token(self):
        with self._connect() as db:
            row = db.execute("""
                SELECT access_token, refresh_token, scope, expires_at, meta
                FROM upstream_oauth_tokens WHERE provider = 'samokat'
            """).fetchone()
        if row:
            return SamokatToken(*row[:4], json.loads(row[4] or "{}").get("client_id") or self.client_id())
        if self.use_env_token and (access := os.getenv("RESEARCH_SAMOKAT_ACCESS_TOKEN", "").strip()):
            refresh = os.getenv("RESEARCH_SAMOKAT_REFRESH_TOKEN", "").strip() or None
            return SamokatToken(access, refresh, self.scope, None, self.client_id())
        return None

    def connected(self, token):
        return bool(token and (
            token.expires_at is None or token.expires_at > time() or (token.refresh_token and token.client_id)
        ))

    def _save(self, token):
        with self._connect() as db:
            db.execute("""
                INSERT OR REPLACE INTO upstream_oauth_tokens
                    (provider, access_token, refresh_token, scope, expires_at, updated_at, meta)
                VALUES ('samokat', ?, ?, ?, ?, ?, ?)
            """, (
                token.access_token, token.refresh_token, token.scope, token.expires_at, time(),
                json.dumps({"client_id": token.client_id}),
            ))

    async def _exchange(self, client_id, params, *, scope, refresh_token=None):
        response = await self.transport.http_post(TOKEN_URL, data={"client_id": client_id, **params})
        if not response.is_success:
            raise AccessError("samokat_oauth_exchange_failed")
        try:
            payload = response.json()
            access = payload["access_token"]
            token_type = payload.get("token_type", "Bearer")
            refresh = payload.get("refresh_token") or refresh_token
            if (
                not isinstance(access, str) or not re.fullmatch(r"[!-~]+", access)
                or not isinstance(token_type, str) or token_type.casefold() != "bearer"
                or (refresh is not None and not isinstance(refresh, str))
            ):
                raise ValueError
            ttl = payload.get("expires_in")
            ttl = float(ttl) if ttl is not None else None
            if ttl is not None and (not isfinite(ttl) or ttl < 0):
                raise ValueError
            scope = payload.get("scope", scope)
            if not isinstance(scope, str):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            raise AccessError("samokat_oauth_invalid_response") from None
        token = SamokatToken(access, refresh, scope, time() + ttl if ttl is not None else None, client_id)
        self._save(token)
        return token

    async def exchange_code(self, *, client_id, code, code_verifier, redirect_uri):
        async with self.lock:
            return await self._exchange(client_id, {
                "grant_type": "authorization_code", "code": code,
                "code_verifier": code_verifier, "redirect_uri": redirect_uri,
            }, scope=self.scope)

    async def access_token(self, *, rejected=None):
        async with self.lock:
            token = self.current_token()
            if token is None:
                return None
            expired = token.expires_at is not None and token.expires_at <= time()
            if (rejected is not None and rejected != token.access_token and not expired):
                return token.access_token
            expiring = token.expires_at is not None and token.expires_at <= time() + 60
            if rejected is None and not expiring:
                return token.access_token
            if token.refresh_token and token.client_id:
                try:
                    refreshed = await self._exchange(token.client_id, {
                        "grant_type": "refresh_token", "refresh_token": token.refresh_token,
                    }, scope=token.scope, refresh_token=token.refresh_token)
                    return refreshed.access_token
                except AccessError:
                    pass
            return token.access_token if rejected is None and not expired else None

    async def disconnect(self):
        async with self.lock:
            token = self.current_token()
            self.use_env_token = False
            with self._connect() as db:
                db.execute("DELETE FROM upstream_oauth_tokens WHERE provider = 'samokat'")
            if not token or not token.client_id:
                return
            for value, hint in ((token.refresh_token, "refresh_token"), (token.access_token, "access_token")):
                if value:
                    try:
                        await self.transport.http_post(REVOKE_URL, data={
                            "client_id": token.client_id, "token": value, "token_type_hint": hint,
                        })
                    except AccessError:
                        pass


@dataclass(frozen=True)
class PendingAuthorization:
    verifier: str
    redirect_uri: str
    client_id: str
    expires: float


class SamokatIntegration:
    def __init__(self, connector, tokens, base_url):
        self.connector = connector
        self.oauth = connector.oauth
        self.tokens = tokens
        self.base_url = base_url
        self.pending = OrderedDict()

    def routes(self):
        return [
            Route(CIMD_PATH, self.metadata),
            Route(CONNECT_PATH, self.connect, methods=["GET", "POST"]),
            Route(CALLBACK_PATH, self.callback),
            Route("/integrations/samokat/status", self.status),
            Route("/integrations/samokat/disconnect", self.disconnect, methods=["POST"]),
        ]

    async def metadata(self, request):
        base = self.base_url(request.scope)
        return JSONResponse({
            "client_id": base + CIMD_PATH,
            "client_name": "Everything Search",
            "redirect_uris": [base + CALLBACK_PATH],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "scope": self.oauth.scope,
        })

    @staticmethod
    def _page(message, *, form=False, status=200):
        from .oauth import SENSITIVE_HEADERS

        body = f"<p>{escape(message)}</p>"
        if form:
            body += f'''<form action="{CONNECT_PATH}" method="post">
<label>Gateway API token <input type="password" name="api_token" required></label>
<button type="submit">Connect Samokat</button>
</form>'''
        return HTMLResponse(f"""<!doctype html><html lang="en">
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connect Samokat</title><main><h1>Connect Samokat</h1>{body}</main></html>""",
            status_code=status, headers={
                **SENSITIVE_HEADERS,
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def connect(self, request):
        from .auth import supplied_token
        from .oauth import SENSITIVE_HEADERS, read_parameters, valid_redirect_uri

        supplied = supplied_token(request.headers)
        if self.tokens and request.method == "POST" and not supplied:
            try:
                supplied = (await read_parameters(request)).get("api_token", "").strip()
            except ValueError:
                return self._page("Invalid request.", form=True, status=400)
        if self.tokens and not self.tokens.verify(supplied):
            if request.method == "GET":
                return self._page("Enter a gateway API token to connect Samokat.", form=True)
            return self._page("Invalid gateway API token.", form=True, status=401)
        base = self.base_url(request.scope)
        redirect_uri = base + CALLBACK_PATH
        if not valid_redirect_uri(redirect_uri):
            return self._page("Configure an HTTPS gateway address to connect Samokat.", status=400)
        try:
            parsed, _ = validate_url(self.oauth.mcp_url)
            if parsed.scheme != "https":
                raise AccessError("invalid_samokat_mcp_url")
        except AccessError:
            return self._page("The Samokat MCP URL is invalid.", status=400)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        client_id = self.oauth.client_id(base)
        while self.pending and (next(iter(self.pending.values())).expires <= time() or len(self.pending) >= 1024):
            self.pending.popitem(last=False)
        self.pending[state] = PendingAuthorization(verifier, redirect_uri, client_id, time() + STATE_TTL)
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {
            "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
            "scope": self.oauth.scope, "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256", "resource": self.oauth.mcp_url,
        }
        response = RedirectResponse(AUTHORIZE_URL + "?" + urlencode(params), 302, headers=SENSITIVE_HEADERS)
        response.set_cookie(STATE_COOKIE, state, max_age=STATE_TTL, path=CALLBACK_PATH,
                            httponly=True, samesite="lax", secure=urlsplit(base).scheme == "https")
        return response

    async def callback(self, request):
        state = request.query_params.get("state", "")
        browser = request.cookies.get(STATE_COOKIE, "")
        pending = self.pending.pop(state, None) if state and state == browser else None
        if not pending or pending.expires <= time():
            return self._page("This Samokat connection request has expired or is invalid.", status=400)
        code = request.query_params.get("code")
        if not code or request.query_params.get("error"):
            response = self._page("Samokat authorization did not complete.", status=400)
        else:
            try:
                await self.oauth.exchange_code(
                    client_id=pending.client_id, code=code, code_verifier=pending.verifier,
                    redirect_uri=pending.redirect_uri,
                )
            except AccessError:
                response = self._page("Samokat could not complete the connection. Try connecting again.", status=502)
            else:
                response = self._page("Samokat is connected. You can close this page.")
        response.delete_cookie(STATE_COOKIE, path=CALLBACK_PATH)
        return response

    async def status(self, request):
        from .oauth import SENSITIVE_HEADERS

        details = []
        error = None
        if request.query_params.get("probe") == "1" and self.oauth.connected(self.oauth.current_token()):
            try:
                details = await self.connector.probe_tools()
            except AccessError as exc:
                error = str(exc)
        token = self.oauth.current_token()
        result = {
            "connected": self.oauth.connected(token),
            "scope": token.scope if token else self.oauth.scope,
            "expires_at": token.expires_at if token else None,
            "connect_url": self.base_url(request.scope) + CONNECT_PATH,
            "tools": details,
        }
        if error:
            result["error"] = error
        return JSONResponse(result, headers=SENSITIVE_HEADERS)

    async def disconnect(self, request):
        from .oauth import SENSITIVE_HEADERS

        self.pending.clear()
        await self.oauth.disconnect()
        return JSONResponse({"connected": False}, headers=SENSITIVE_HEADERS)
