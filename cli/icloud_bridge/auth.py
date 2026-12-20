"""Public OAuth client for the bridge's fixed same-origin endpoints."""
import base64
import fcntl
import hashlib
import json
import secrets
import time
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2 as httpx

_SERVICE = "icloud-bridge"
_LOCK = Path.home() / "Library/Application Support/icloud-bridge/auth.lock"


class AuthError(Exception):
    """Only fixed, user-facing messages may leave this module."""


def _keychain():
    from keyring.backends.macOS import Keyring
    return Keyring()


@contextmanager
def _locked():
    # Keep the read, rotating refresh exchange and Keychain write in one lock.
    try:
        _LOCK.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _LOCK.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield _keychain()
    except AuthError:
        raise
    except Exception:
        raise AuthError("Authentication failed. Check macOS Keychain and server availability.") from None


def _validate(server):
    url = urlsplit(server)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.path != "/mcp" or server != f"https://{url.netloc}/mcp"
            or "\\" in server or url.netloc.endswith(":") or url.port == 0):
        raise AuthError("Use an HTTPS server URL ending in /mcp")
    return server


def _callback(path, state):
    route, _, query = path.partition("?")
    params = parse_qs(query, keep_blank_values=True)
    if route != "/callback" or params.get("state") != [state]:
        return None
    if "error" in params:
        return ""
    codes = params.get("code", [])
    return codes[0] if len(codes) == 1 and codes[0] else None


class _Handler(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *args):
        pass  # The query string contains the authorization code.

    def do_GET(self):
        code = _callback(self.path, self.server.state)
        self.server.code = code
        self.send_response(200 if code else 400)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(b"Return to the terminal." if code else b"Invalid callback.")


class _Listener(TCPServer):
    # No reverse DNS lookup is needed on loopback.
    allow_reuse_address = True
    code = None

    def handle_error(self, request, client_address):
        pass  # Ignore disconnected browser requests without emitting tracebacks.


def _wait(listener):
    deadline = time.monotonic() + 600
    while listener.code is None:
        listener.timeout = deadline - time.monotonic()
        if listener.timeout <= 0:
            raise AuthError("Login timed out")
        listener.handle_request()
    if not listener.code:
        raise AuthError("Login denied")
    return listener.code


def _post(server, path, **kwargs):
    response = httpx.post(server.removesuffix("/mcp") + path, timeout=30,
                          follow_redirects=False, **kwargs)
    response.raise_for_status()
    return response


def _exchange(store, server, client, **grant):
    tokens = _post(server, "/token", data=dict(client_id=client["client_id"],
                                              resource=server, **grant)).json()
    if (tokens["token_type"].lower() != "bearer"
            or not all(isinstance(tokens[k], str) and tokens[k] for k in ("access_token", "refresh_token"))):
        raise AuthError("Invalid OAuth response")
    client.pop("pending_until", None)
    client.update(access=tokens["access_token"], refresh=tokens["refresh_token"],
                  expires=time.time() + int(tokens["expires_in"]))
    store.set_password(_SERVICE, server, json.dumps(client))


def login(server: str):
    with _locked() as store:
        _validate(server)
        client = json.loads(store.get_password(_SERVICE, server) or "{}")
        if client.get("pending_until", float("inf")) <= time.time():
            client = {}
        port = urlsplit(client["redirect_uri"]).port if client else 0
        with _Listener(("127.0.0.1", port), _Handler) as listener:
            redirect = f"http://127.0.0.1:{listener.server_address[1]}/callback"
            if not client:
                registration = _post(server, "/register", json=dict(
                    client_name="iCloud Bridge CLI", redirect_uris=[redirect],
                    token_endpoint_auth_method="none", scope="icloud-drive",
                    grant_types=["authorization_code", "refresh_token"], response_types=["code"],
                )).json()
                if registration["redirect_uris"] != [redirect]:
                    raise AuthError("Unexpected registered callback")
                client = dict(client_id=registration["client_id"], redirect_uri=redirect,
                              pending_until=time.time() + 900)
                store.set_password(_SERVICE, server, json.dumps(client))
            if client["redirect_uri"] != redirect:
                raise AuthError("Invalid saved callback")
            listener.state = secrets.token_urlsafe(32)
            verifier = secrets.token_urlsafe(48)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            query = urlencode(dict(client_id=client["client_id"], redirect_uri=redirect,
                                   state=listener.state, response_type="code", scope="icloud-drive",
                                   code_challenge_method="S256", resource=server,
                                   code_challenge=challenge.decode().rstrip("=")))
            if not webbrowser.open(server.removesuffix("/mcp") + "/authorize?" + query):
                raise AuthError("Could not open browser")
            code = _wait(listener)
        if "refresh" in client:
            _post(server, "/revoke", data=dict(client_id=client["client_id"], token=client["refresh"],
                                               token_type_hint="refresh_token"))
        client["generation"] = secrets.token_hex(16)
        _exchange(store, server, client, grant_type="authorization_code",
                  code=code, code_verifier=verifier, redirect_uri=redirect)
        store.set_password(_SERVICE, "active", server)


def _active(store):
    server = store.get_password(_SERVICE, "active")
    if server:
        client = json.loads(store.get_password(_SERVICE, _validate(server)) or "{}")
        if "refresh" in client:
            return server, client
    raise AuthError("Run icloud-bridge login first")


def credentials(force_refresh: bool = False) -> tuple[str, str]:
    return session(force_refresh)[:2]


def session(force_refresh=False):
    with _locked() as store:
        server, client = _active(store)
        if force_refresh or client["expires"] <= time.time() + 60:
            _exchange(store, server, client, grant_type="refresh_token", refresh_token=client["refresh"])
        if "generation" not in client:
            client["generation"] = secrets.token_hex(16)
            store.set_password(_SERVICE, server, json.dumps(client))
        return server, client["access"], client["generation"]


def renew(endpoint, rejected, generation):
    with _locked() as store:
        server, client = _active(store)
        if server != endpoint or client.get("generation") != generation or not generation:
            raise AuthError("Login changed during transfer")
        if client["access"] == rejected:
            _exchange(store, server, client, grant_type="refresh_token", refresh_token=client["refresh"])
        return client["access"]


def logout():
    with _locked() as store:
        server, client = _active(store)
        try:
            _post(server, "/revoke", data=dict(client_id=client["client_id"], token=client["refresh"],
                                               token_type_hint="refresh_token"))
        except Exception:
            raise AuthError("Grant revocation failed") from None
        finally:
            registration = {k: client[k] for k in ("client_id", "redirect_uri")}
            store.set_password(_SERVICE, server, json.dumps(registration))
