"""MCP server (streamable HTTP + OAuth) exposing iCloud Drive tools.

Run: python -m app.server
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.server import ResourceSecurity
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from .engine.config import load_config
from .engine.online import NotAFolder, NotFound, SessionError
from .engine.paths import BadPath
from .engine.service import DriveService
from .oauth_provider import SCOPES, BridgeAuthProvider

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
    "iCloud Drive access that works whether or not a file is in the local sync folder. "
    "Paths are forward-slash and relative to the Drive root (e.g. 'Documents/notes.txt'; '' is the root). "
    "Listings come from iCloud and each entry's 'local' field says whether a full copy is on this machine "
    "(hydrated), only a stub (placeholder), or nothing (absent). Reads use a hydrated local copy when "
    "present, otherwise stream from iCloud. Writes always go to iCloud. "
    "If tools report the session is not usable, the owner must run `python -m app.cli login` "
    "in a terminal on the server."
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
        state_path=data_dir / "oauth-state.json",
        setup_password=_env("SETUP_PASSWORD", ""),
        public_url=public_url,
    )

    mcp: MCPServer = MCPServer(
        name="icloud-drive",
        title="iCloud Drive",
        description="Read and write files in iCloud Drive directly from Kimi.",
        instructions=INSTRUCTIONS,
        version="1.0.0",
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(public_url),
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=SCOPES,
                default_scopes=SCOPES,
            ),
            required_scopes=SCOPES,
            resource_server_url=AnyHttpUrl(public_url.rstrip("/") + "/mcp"),
            # Tokens minted for this single resource server; audience checks would
            # break when a client omits the RFC 8707 `resource` parameter.
            validate_token_resource=False,
        ),
        # Tool arguments include ordinary local file paths (download targets, upload sources),
        # so absolute paths must be allowed. Drive paths are validated in engine.paths.split_path.
        resource_security=ResourceSecurity(reject_absolute_paths=False, reject_path_traversal=False),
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
            redirect_url = provider.approve_login(lid, str(form.get("password", "")))
        except ValueError:
            page = provider.render_login_page(lid, error="Неверный пароль. Попробуйте ещё раз.")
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
        """Save a Drive file to a local path on the server (a directory keeps the file's name)."""
        return svc.download(path, dest, overwrite=overwrite)

    @mcp.tool(name="icloud_upload")
    @_reporting
    def upload(
        local_file: str, dest_folder: str = "", name: str | None = None, overwrite: bool = False
    ) -> dict[str, Any]:
        """Upload a file from a local server path into a Drive folder. Existing names fail unless overwrite is true."""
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


def main() -> None:
    if not os.environ.get("SETUP_PASSWORD"):
        raise SystemExit("SETUP_PASSWORD is required")
    host = _env("HOST", "0.0.0.0")
    port = int(_env("PORT", "8080"))
    mcp, _ = build_server()
    mcp.run(transport="streamable-http", host=host, port=port)


if __name__ == "__main__":
    main()
