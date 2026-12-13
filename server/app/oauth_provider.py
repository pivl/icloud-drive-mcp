"""Single-user OAuth 2.1 authorization server for the iCloud Drive bridge.

Implements mcp.server.auth.provider.OAuthAuthorizationServerProvider:

- dynamic client registration (Kimi registers itself as an OAuth client),
- authorization-code + PKCE(S256) flow with a setup-password consent page,
- refresh-token rotation,
- token revocation.

All state is kept in a JSON file under the data directory so a container
restart does not force re-authorization in Kimi.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

SCOPES = ["icloud-drive"]
SUBJECT = "owner"

LOGIN_PAGE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>iCloud Drive Bridge — доступ</title>
<style>
  body {{ font-family: -apple-system, system-ui, sans-serif; background: #f5f5f7;
         display: flex; min-height: 100vh; align-items: center; justify-content: center; margin: 0; }}
  .card {{ background: #fff; border-radius: 16px; padding: 32px; max-width: 400px;
          width: 100%; box-shadow: 0 8px 30px rgba(0,0,0,.08); }}
  h1 {{ font-size: 20px; margin: 0 0 8px; }}
  p {{ color: #555; font-size: 14px; line-height: 1.5; }}
  input {{ width: 100%; box-sizing: border-box; padding: 10px 12px; margin: 8px 0 16px;
          border: 1px solid #d2d2d7; border-radius: 8px; font-size: 15px; }}
  button {{ width: 100%; padding: 12px; border: 0; border-radius: 10px;
           background: #0071e3; color: #fff; font-size: 15px; cursor: pointer; }}
  .err {{ color: #d70015; font-size: 13px; }}
</style>
</head>
<body>
<div class="card">
  <h1>Доступ к iCloud Drive Bridge</h1>
  <p>Приложение <b>Kimi</b> запрашивает доступ к вашему iCloud Drive через этот сервер.
     Введите пароль настройки, чтобы разрешить доступ.</p>
  {error}
  <form method="post">
    <input type="password" name="password" placeholder="Пароль настройки" autofocus required>
    <button type="submit">Разрешить доступ</button>
  </form>
</div>
</body>
</html>
"""


@dataclass
class _PendingLogin:
    client_id: str
    redirect_uri: str
    state: str | None
    scopes: list[str]
    code_challenge: str
    redirect_uri_provided_explicitly: bool
    resource: str | None
    expires_at: float


@dataclass
class _Store:
    clients: dict[str, dict[str, Any]] = field(default_factory=dict)
    access_tokens: dict[str, dict[str, Any]] = field(default_factory=dict)
    refresh_tokens: dict[str, dict[str, Any]] = field(default_factory=dict)


class BridgeAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    """In-memory + JSON-file OAuth AS for a single owner."""

    def __init__(
        self,
        state_path: Path,
        setup_password: str,
        public_url: str,
        access_token_ttl: int = 30 * 24 * 3600,
        refresh_token_ttl: int = 90 * 24 * 3600,
        login_page_ttl: int = 600,
    ) -> None:
        self._state_path = state_path
        self._setup_password = setup_password
        self._public_url = public_url.rstrip("/")
        self._access_ttl = access_token_ttl
        self._refresh_ttl = refresh_token_ttl
        self._login_ttl = login_page_ttl
        self._lock = threading.Lock()
        self._pending: dict[str, _PendingLogin] = {}
        self._store = self._load()

    # ---- persistence ---------------------------------------------------

    def _load(self) -> _Store:
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            return _Store(**raw)
        except Exception:
            return _Store()

    def _save(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(self._store)), encoding="utf-8")
            tmp.chmod(0o600)
            tmp.replace(self._state_path)
        except OSError:
            pass  # auth state is best-effort; losing it only forces re-auth

    # ---- client registration -------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._lock:
            raw = self._store.clients.get(client_id)
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        with self._lock:
            self._store.clients[client_info.client_id] = client_info.model_dump(mode="json")
            self._save()

    # ---- authorization (called by the SDK /authorize route) --------------

    async def authorize(self, client: OAuthClientInformationFull, params) -> str:  # AuthorizationParams
        lid = secrets.token_urlsafe(24)
        with self._lock:
            self._pending = {
                k: v for k, v in self._pending.items() if v.expires_at > time.time()
            }
            self._pending[lid] = _PendingLogin(
                client_id=client.client_id,
                redirect_uri=str(params.redirect_uri),
                state=params.state,
                scopes=list(params.scopes or SCOPES),
                code_challenge=params.code_challenge,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=params.resource,
                expires_at=time.time() + self._login_ttl,
            )
        return f"{self._public_url}/login?lid={lid}"

    # ---- login page (called by our /login custom route) ------------------

    def render_login_page(self, lid: str, error: str | None = None) -> str | None:
        """Return the HTML page, or None if the lid is unknown/expired."""
        with self._lock:
            pending = self._pending.get(lid)
        if pending is None or pending.expires_at < time.time():
            return None
        err_html = f'<p class="err">{error}</p>' if error else ""
        return LOGIN_PAGE.format(error=err_html)

    def approve_login(self, lid: str, password: str) -> str | None:
        """Verify the setup password and return the redirect URL with the code.

        Raises ValueError on wrong password; returns None on unknown/expired lid.
        """
        if not hmac.compare_digest(password, self._setup_password):
            raise ValueError("wrong password")
        with self._lock:
            pending = self._pending.pop(lid, None)
        if pending is None or pending.expires_at < time.time():
            return None
        code = AuthorizationCode(
            code=secrets.token_urlsafe(32),
            scopes=pending.scopes,
            expires_at=time.time() + 600,
            client_id=pending.client_id,
            code_challenge=pending.code_challenge,
            redirect_uri=pending.redirect_uri,
            redirect_uri_provided_explicitly=pending.redirect_uri_provided_explicitly,
            resource=pending.resource,
            subject=SUBJECT,
        )
        with self._lock:
            self._store_access_code(code)
        return construct_redirect_uri(pending.redirect_uri, code=code.code, state=pending.state)

    def _store_access_code(self, code: AuthorizationCode) -> None:
        # authorization codes live only in memory for 10 minutes
        self._codes = getattr(self, "_codes", {})
        self._codes[code.code] = code

    # ---- token grants (called by the SDK /token route) --------------------

    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        codes: dict[str, AuthorizationCode] = getattr(self, "_codes", {})
        return codes.get(authorization_code)

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        codes: dict[str, AuthorizationCode] = getattr(self, "_codes", {})
        codes.pop(authorization_code.code, None)  # single use
        access, refresh = self._mint_token_pair(
            client.client_id, list(authorization_code.scopes or SCOPES), authorization_code.resource
        )
        return OAuthToken(
            access_token=access.token,
            token_type="Bearer",
            expires_in=self._access_ttl,
            scope=" ".join(access.scopes),
            refresh_token=refresh.token,
        )

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        with self._lock:
            raw = self._store.refresh_tokens.get(refresh_token)
        if not raw:
            return None
        return RefreshToken(**raw)

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        with self._lock:
            current = self._store.refresh_tokens.get(refresh_token.token)
            if current is None:
                from mcp.server.auth.provider import TokenError

                raise TokenError(error="invalid_grant", error_description="refresh token revoked")
            self._store.refresh_tokens.pop(refresh_token.token)
        access, refresh = self._mint_token_pair(client.client_id, list(scopes), refresh_token.resource)
        return OAuthToken(
            access_token=access.token,
            token_type="Bearer",
            expires_in=self._access_ttl,
            scope=" ".join(access.scopes),
            refresh_token=refresh.token,
        )

    def _mint_token_pair(self, client_id: str, scopes: list[str], resource: str | None):
        now = time.time()
        access = AccessToken(
            token=secrets.token_urlsafe(48),
            client_id=client_id,
            scopes=scopes,
            expires_at=int(now + self._access_ttl),
            resource=resource,
            subject=SUBJECT,
            claims={},
        )
        refresh = RefreshToken(
            token=secrets.token_urlsafe(48),
            client_id=client_id,
            scopes=scopes,
            expires_at=int(now + self._refresh_ttl),
            resource=resource,
            subject=SUBJECT,
        )
        with self._lock:
            self._store.access_tokens[access.token] = access.model_dump(mode="json")
            self._store.refresh_tokens[refresh.token] = refresh.model_dump(mode="json")
            self._save()
        return access, refresh

    # ---- resource-server verification --------------------------------------

    async def load_access_token(self, token: str) -> AccessToken | None:
        with self._lock:
            raw = self._store.access_tokens.get(token)
            if raw is None:
                return None
            if raw.get("expires_at", 0) < time.time():
                self._store.access_tokens.pop(token, None)
                self._save()
                return None
        return AccessToken(**raw)

    # ---- revocation -----------------------------------------------------------

    async def revoke_token(self, token: str) -> None:
        with self._lock:
            self._store.access_tokens.pop(token, None)
            self._store.refresh_tokens.pop(token, None)
            self._save()
