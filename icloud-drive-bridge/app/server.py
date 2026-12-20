"""MCP server (streamable HTTP + OAuth) exposing iCloud Drive tools.

Run: python -m app.server
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import signal
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.server import ResourceSecurity
from pydantic import AnyHttpUrl, StrictInt
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response, JSONResponse
from starlette.routing import Route
from mcp.server.auth.middleware.client_auth import ClientAuthenticator, AuthenticationError

from .engine.binary import CHUNK, TransferError
from .engine.config import load_config
from .engine.online import NotAFolder, NotFound, SessionError
from .engine.paths import BadPath
from .engine.service import DriveService
from .oauth_provider import SCOPES, BridgeAuthProvider
from .http_security import HTTPGuard
from .admin import admin_app

# Errors whose message is meant for the caller. Anything else stays a server-side crash.
_REPORTABLE: tuple[type[BaseException], ...] = (
    SessionError,
    NotFound,
    NotAFolder,
    BadPath,
    FileExistsError,
    FileNotFoundError,
    IsADirectoryError,
    PermissionError,
    ValueError,
)

INSTRUCTIONS = (
    "iCloud Drive access over the owner's saved Apple session. "
    "Drive paths are relative to the Drive root; empty string is the root. "
    "Reads and writes go directly to iCloud. Legacy icloud_upload and icloud_download accept plain filenames "
    "in the private exchange directory only; absolute paths and directories are forbidden. "
    "If the session is unusable, the owner must run python -m app.cli login in a terminal."
)


def _reporting(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except _REPORTABLE as e:
            raise ToolError(str(e)) from e
        except Exception as e:  # pyicloud API errors and the like
            if type(e).__module__.startswith("pyicloud"):
                raise ToolError(f"iCloud error: {e}") from e
            raise

    return wrapper


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value else default


def build_server() -> tuple[MCPServer, BridgeAuthProvider]:
    public_url = _env("PUBLIC_URL", "http://localhost:8080")
    data_dir = Path(_env("DATA_DIR", "/data"))
    provider = BridgeAuthProvider(
        state_path=data_dir / "state" / "auth.sqlite",
        setup_password=_env("SETUP_PASSWORD", ""),
        public_url=public_url,
    )

    mcp: MCPServer = MCPServer(
        name="icloud-drive",
        title="iCloud Drive",
        description="Read and write files in iCloud Drive directly from Kimi.",
        instructions=INSTRUCTIONS,
        version="1.1.4",
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(public_url),
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=SCOPES,
                default_scopes=SCOPES,
            ),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=SCOPES,
            resource_server_url=AnyHttpUrl(public_url.rstrip("/") + "/mcp"),
            # The provider always binds tokens to the canonical resource,
            # including clients which omit the RFC 8707 resource parameter.
            validate_token_resource=True,
        ),
        # Remote local-transfer arguments are plain exchange filenames only.
        resource_security=ResourceSecurity(reject_absolute_paths=True, reject_path_traversal=True),
    )

    # ---- /login: setup-password consent page ------------------------------

    @mcp.custom_route("/login", methods=["GET", "POST"])
    async def login(request: Request):
        lid = request.query_params.get("lid", "")
        if request.method == "GET":
            page = provider.render_login_page(lid)
            if page is None:
                return HTMLResponse(
                    "<p>Ссылка недействительна или истекла. Начните авторизацию заново в Kimi.</p>",
                    status_code=400,
                )
            return HTMLResponse(page)
        form = await request.form()
        try:
            redirect_url = provider.approve_login(lid, str(form.get("password", "")), str(form.get("csrf", "")))
        except ValueError:
            page = provider.render_login_page(lid, error="Проверьте одобрение в HA и пароль, затем обновите страницу.")
            if page is None:
                return HTMLResponse(
                    "<p>Ссылка недействительна или истекла. Начните авторизацию заново в Kimi.</p>",
                    status_code=400,
                )
            return HTMLResponse(page, status_code=401)
        if redirect_url is None:
            return HTMLResponse(
                "<p>Ссылка недействительна или истекла. Начните авторизацию заново в Kimi.</p>",
                status_code=400,
            )
        return RedirectResponse(url=redirect_url, status_code=302)

    # ---- a tiny status page so the base URL isn't a 404 ---------------------

    @mcp.custom_route("/", methods=["GET"])
    async def index(request: Request):
        return HTMLResponse(
            "<p>iCloud Drive Bridge is running. MCP endpoint: <code>/mcp</code>.</p>"
        )

    # ---- tools ---------------------------------------------------------------

    svc = DriveService(load_config())
    mcp.drive_service = svc

    def transfer(operation, *args):
        try:
            token = get_access_token()
            grant = provider.access_grant(token.token) if token else None
            if not grant:
                raise TransferError("Authorization required")
            return operation(grant, *args)
        except TransferError as exc:
            raise ToolError(str(exc)) from None
        except Exception:
            raise ToolError("Drive transfer failed") from None

    @mcp.tool(name="icloud_download_file_content")
    def download_file_content(path: str | None = None, transferId: str | None = None,
                              offset: StrictInt | None = None, length: StrictInt = CHUNK) -> dict[str, Any]:
        """Read a binary snapshot as Base64. Start with path, then use transferId and offset."""
        return transfer(svc.binary.download, path, transferId, offset, length)

    @mcp.tool(name="icloud_upload_begin")
    def upload_begin(path: str, size: StrictInt, sha256: str) -> dict[str, Any]:
        """Reserve up to 100 MiB for a new Drive file. Supply its full path and SHA-256 hex."""
        return transfer(svc.binary.begin, path, size, sha256)

    @mcp.tool(name="icloud_upload_chunk")
    def upload_chunk(transferId: str, offset: StrictInt, content: str) -> dict[str, Any]:
        """Append one Base64 chunk of up to 262144 original bytes or repeat the last chunk."""
        return transfer(svc.binary.chunk, transferId, offset, content)

    @mcp.tool(name="icloud_upload_finish")
    def upload_finish(transferId: str) -> dict[str, Any]:
        """Verify and publish a new file without overwriting. Safe to repeat before close."""
        return transfer(svc.binary.finish, transferId)

    @mcp.tool(name="icloud_transfer_close")
    def transfer_close(transferId: str) -> dict[str, Any]:
        """Release a snapshot or cancel an unfinished upload. Never removes a Drive file."""
        return transfer(svc.binary.close, transferId)

    @mcp.tool(name="icloud_status")
    @_reporting
    def status() -> dict[str, Any]:
        """Report the Apple ID in use, whether the saved iCloud session works, and the local sync folder."""
        return svc.status()

    @mcp.tool(name="icloud_list")
    @_reporting
    def list_folder(path: str = "") -> list[dict[str, Any]]:
        """List a Drive folder (default: root). Each entry has path, name, type, size, modified, local."""
        return svc.list(path)

    @mcp.tool(name="icloud_info")
    @_reporting
    def info(path: str) -> dict[str, Any]:
        """Metadata for one file or folder, including its local sync state."""
        return svc.info(path)

    @mcp.tool(name="icloud_search")
    @_reporting
    def search(query: str, path: str = "", max_depth: int = 3, max_results: int = 100) -> dict[str, Any]:
        """Find items by name under a folder. Substring match, or a glob if the query has * ? [."""
        return svc.search(query, path, max_depth=max_depth, max_results=max_results)

    @mcp.tool(name="icloud_read_file")
    @_reporting
    def read_file(path: str, offset: int = 0, max_bytes: int | None = None) -> dict[str, Any]:
        """Read a file as UTF-8 text (lossy for binary). Capped per call; page with offset. Local copy first."""
        return svc.read_file(path, offset=offset, max_bytes=max_bytes)

    @mcp.tool(name="icloud_download")
    @_reporting
    def download(path: str, dest: str, overwrite: bool = False) -> dict[str, Any]:
        """Save a Drive file to a plain filename in the private exchange directory (100 MiB maximum)."""
        return svc.download(path, dest, overwrite=overwrite)

    @mcp.tool(name="icloud_upload")
    @_reporting
    def upload(
        local_file: str, dest_folder: str = "", name: str | None = None, overwrite: bool = False
    ) -> dict[str, Any]:
        """Upload a plain filename from the private exchange directory into Drive. Absolute paths are forbidden."""
        return svc.upload(local_file, dest_folder, name=name, overwrite=overwrite)

    @mcp.tool(name="icloud_write_file")
    @_reporting
    def write_file(path: str, content: str, overwrite: bool = False) -> dict[str, Any]:
        """Create a text file in Drive from a string. Existing names fail unless overwrite is true."""
        return svc.write_file(path, content, overwrite=overwrite)

    @mcp.tool(name="icloud_mkdir")
    @_reporting
    def mkdir(path: str) -> dict[str, Any]:
        """Create a folder (parent must exist). Returns the existing folder if it is already there."""
        return svc.mkdir(path)

    @mcp.tool(name="icloud_rename")
    @_reporting
    def rename(path: str, new_name: str) -> dict[str, Any]:
        """Rename a file or folder in place."""
        return svc.rename(path, new_name)

    @mcp.tool(name="icloud_move")
    @_reporting
    def move(path: str, dest_folder: str) -> dict[str, Any]:
        """Move a file or folder into another folder."""
        return svc.move(path, dest_folder)

    @mcp.tool(name="icloud_trash")
    @_reporting
    def trash(path: str) -> dict[str, Any]:
        """Move a file or folder to the iCloud trash (recoverable with icloud_restore)."""
        return svc.trash(path)

    @mcp.tool(name="icloud_list_trash")
    @_reporting
    def list_trash() -> list[dict[str, Any]]:
        """List items in the iCloud Drive trash."""
        return svc.list_trash()

    @mcp.tool(name="icloud_restore")
    @_reporting
    def restore(name: str) -> dict[str, Any]:
        """Restore an item from the trash by name."""
        return svc.restore(name)

    return mcp, provider


def public_app(mcp, provider):
    app = mcp.streamable_http_app(host='0.0.0.0',stateless_http=True,json_response=True,
                                  max_request_body_size=1024*1024,max_sessions=32)
    # SDK 2.3.0's revocation parser incorrectly requires client_secret even for
    # public clients. Keep its discovery metadata, use the same authenticator,
    # and implement RFC 7009's idempotent public-client-compatible endpoint.
    async def revoke(request):
        try:
            client = await ClientAuthenticator(provider).authenticate_request(request)
        except AuthenticationError:
            return JSONResponse({'error':'invalid_client'},status_code=401)
        form = await request.form()
        value = str(form.get('token',''))
        if not value:
            return JSONResponse({'error':'invalid_request'},status_code=400)
        token = await provider.load_access_token(value)
        if token is None:
            token = await provider.load_refresh_token(client,value)
        if token is not None and token.client_id == client.client_id:
            await provider.revoke_token(token)
        return Response(status_code=200)
    app.routes[:] = [Route('/revoke',revoke,methods=['POST']) if getattr(r,'path',None)=='/revoke' else r for r in app.routes]
    # Stateless MCP opens a session per request. Sweep once per ASGI process.
    original_lifespan = app.router.lifespan_context
    service = mcp.drive_service

    async def sweep():
        while True:
            await asyncio.sleep(60)
            await asyncio.to_thread(service.binary.expire)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with original_lifespan(app) as state:
            task = asyncio.create_task(sweep())
            try:
                yield state
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                await asyncio.to_thread(service.binary.shutdown)
                service._transfers().close()

    app.router.lifespan_context = lifespan
    return HTTPGuard(app, provider._public_url, provider)


async def serve():
    import uvicorn
    mcp, provider = build_server()
    public = uvicorn.Server(uvicorn.Config(public_app(mcp, provider),host='0.0.0.0',port=8080,
                            proxy_headers=False,access_log=False,limit_concurrency=32,timeout_keep_alive=5))
    admin = uvicorn.Server(uvicorn.Config(admin_app(provider),host='0.0.0.0',port=8099,
                           proxy_headers=False,access_log=False,limit_concurrency=8,timeout_keep_alive=5))
    # One signal owner for both listeners; any listener failure stops the service.
    public.capture_signals = admin.capture_signals = __import__('contextlib').nullcontext
    loop = asyncio.get_running_loop()
    def stop():
        public.should_exit = admin.should_exit = True
    for sig in (signal.SIGINT, signal.SIGTERM): loop.add_signal_handler(sig,stop)
    tasks=[asyncio.create_task(public.serve()),asyncio.create_task(admin.serve())]
    try:
        await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
        stop()
        await asyncio.gather(*tasks)
    finally:
        provider.close()


def main() -> None:
    if not os.environ.get('SETUP_PASSWORD'):
        raise SystemExit('SETUP_PASSWORD is required')
    asyncio.run(serve())


if __name__ == '__main__':
    main()
