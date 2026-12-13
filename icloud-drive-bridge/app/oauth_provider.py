"""Single-user OAuth 2.1 provider: dynamic client registration, auth code + PKCE,
long-lived refresh tokens with rotation, JSON persistence for a one-user bridge."""

from __future__ import annotations

import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthTokenError

from .paths import data_dir

ACCESS_TTL = 30 * 24 * 3600   # access token: 30 days
REFRESH_TTL = 90 * 24 * 3600  # refresh token: 90 days


@dataclass
class _PendingLogin:
    params: AuthorizationParams
    redirect_uri: str
    client_id: str
    code_challenge: str | None
    code_challenge_method: str | None
    expires_at: float


class BridgeAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    """Single-user provider: approve via the /login page (setup password)."""

    def __init__(self, public_url: str, setup_password: str):
        self.public_url = public_url.rstrip("/")
        self.setup_password = setup_password
        self._pending: dict[str, _PendingLogin] = {}
        self._store: dict[str, Any] = {
            "clients": {},
            "authorization_codes": {},
            "access_tokens": {},
            "refresh_tokens": {},
        }
        path = data_dir() / "oauth-state.json"
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                for key in self._store:
                    if isinstance(raw.get(key), dict):
                        self._store[key] = raw[key]
            except Exception:
                pass
        self._path = path

    def _save(self) -> None:
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._store, indent=1), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(self._path)

    # ---- /login page ----

    def start_login(self, params: AuthorizationParams, redirect_uri: str) -> str:
        lid = secrets.token_urlsafe(16)
        self._pending[lid] = _PendingLogin(
            params=params,
            redirect_uri=redirect_uri,
            client_id=params.client_id,
            code_challenge=params.code_challenge,
            code_challenge_method=params.code_challenge_method,
            expires_at=time.time() + 600,
        )
        return f"{self.public_url}/login?lid={lid}"

    def approve_login(self, lid: str, password: str) -> str:
        """Verify the setup password and return the redirect to the MCP client."""
        if not hmac.compare_digest(password, self.setup_password):
            raise PermissionError("bad password")
        p = self._pending.get(lid)
        if p is None or p.expires_at < time.time():
            self._pending.pop(lid, None)
            raise LookupError("unknown or expired login request")
        code = secrets.token_urlsafe(32)
        now = int(time.time())
        self._store["authorization_codes"][code] = {
            "client_id": p.client_id,
            "redirect_uri": p.redirect_uri,
            "code_challenge": p.code_challenge,
            "code_challenge_method": p.code_challenge_method,
            "expires_at": now + 600,
        }
        self._save()
        del self._pending[lid]
        return construct_redirect_uri(p.redirect_uri, code=code, state=p.params.state)

    # ---- client registration ----

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        raw = self._store["clients"].get(client_id)
        return OAuthClientInformationFull(**raw) if raw else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self._store["clients"][client_info.client_id] = client_info.model_dump()
        self._save()

    # ---- authorization code ----

    async def authorize(
        self,
        client: OAuthClientInformationFull,
        params: AuthorizationParams,
        redirect_uri: str | None,
    ) -> str:
        return self.start_login(params, redirect_uri or client.redirect_uris[0])

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        raw = self._store["authorization_codes"].get(authorization_code)
        if not raw or raw["expires_at"] < time.time():
            self._store["authorization_codes"].pop(authorization_code, None)
            return None
        return AuthorizationCode(
            code=authorization_code,
            client_id=raw["client_id"],
            redirect_uri=raw["redirect_uri"],
            redirect_uri_provided_explicitly=True,
            expires_at=raw["expires_at"],
            scopes=["icloud-drive"],
            code_challenge=raw["code_challenge"],
            code_challenge_method=raw["code_challenge_method"],
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> tuple[RefreshToken, AccessToken | None]:
        self._store["authorization_codes"].pop(authorization_code.code, None)
        return self._mint(authorization_code.client_id)

    def _mint(self, client_id: str) -> tuple[RefreshToken, AccessToken]:
        now = int(time.time())
        refresh = RefreshToken(
            token=secrets.token_urlsafe(48),
            client_id=client_id,
            scopes=["icloud-drive"],
            expires_at=now + REFRESH_TTL,
        )
        access = AccessToken(
            token=secrets.token_urlsafe(48),
            client_id=client_id,
            scopes=["icloud-drive"],
            expires_at=now + ACCESS_TTL,
            resource="",
        )
        self._store["refresh_tokens"][refresh.token] = {
            "client_id": client_id,
            "expires_at": refresh.expires_at,
            "revoked": False,
        }
        self._store["access_tokens"][access.token] = {
            "client_id": client_id,
            "expires_at": access.expires_at,
            "revoked": False,
        }
        self._save()
        return refresh, access

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken
    ) -> tuple[RefreshToken, AccessToken | None]:
        raw = self._store["refresh_tokens"].get(refresh_token.token)
        if not raw or raw.get("revoked") or raw["expires_at"] < time.time():
            raise OAuthTokenError("invalid_grant", "refresh token revoked or expired")
        raw["revoked"] = True
        return self._mint(refresh_token.client_id)

    # ---- token verification ----

    async def load_access_token(self, token: str) -> AccessToken | None:
        raw = self._store["access_tokens"].get(token)
        if raw is None:
            return None
        if raw.get("revoked") or raw["expires_at"] < time.time():
            self._store["access_tokens"].pop(token, None)
            return None
        return AccessToken(
            token=token,
            client_id=raw["client_id"],
            scopes=["icloud-drive"],
            expires_at=raw["expires_at"],
        )

    async def load_refresh_token(self, token: str) -> RefreshToken | None:
        raw = self._store["refresh_tokens"].get(token)
        if raw is None or raw.get("revoked"):
            return None
        return RefreshToken(
            token=token,
            client_id=raw["client_id"],
            scopes=["icloud-drive"],
            expires_at=raw["expires_at"],
        )

    async def revoke_token(self, token: str, token_type_hint: str | None = None) -> None:
        for bucket in ("refresh_tokens", "access_tokens"):
            raw = self._store[bucket].get(token)
            if raw is not None:
                raw["revoked"] = True
                self._save()
                return
