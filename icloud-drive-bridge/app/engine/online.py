"""Online backend: pyicloud session and Drive node lookup.

Vendored unchanged from robworks-code/icloud-mcp (MIT).
"""

from __future__ import annotations

import io
import logging
from datetime import datetime
from typing import Any, Protocol

from .config import Config
from .paths import join_path
from ..apple_transport import configure_session

LOGIN_HINT = "run `python -m app.cli login` in a terminal to sign in (password and 2FA are typed there)"


class SessionError(RuntimeError):
    """The saved iCloud session is missing or no longer valid."""


class NotFound(LookupError):
    pass


class NotAFolder(ValueError):
    pass


class DriveNodeLike(Protocol):
    """The subset of pyicloud's DriveNode the service uses (lets tests use a fake)."""

    @property
    def name(self) -> str: ...
    @property
    def type(self) -> str: ...
    @property
    def size(self) -> int | None: ...
    @property
    def date_modified(self) -> datetime | None: ...
    def get_children(self, force: bool = False) -> list[Any]: ...
    def open(self, **kwargs: Any) -> Any: ...
    def upload(self, file_object: Any, **kwargs: Any) -> Any: ...
    def mkdir(self, folder: str) -> Any: ...
    def rename(self, name: str) -> Any: ...
    def move_to_trash(self) -> Any: ...
    def recover(self) -> Any: ...


class DriveLike(Protocol):
    @property
    def root(self) -> Any: ...
    @property
    def trash(self) -> Any: ...
    def move_nodes_to_node(self, nodes: list[Any], destination: Any) -> Any: ...


def connect(cfg: Config) -> Any:
    """Open the saved session. Never prompts; raises SessionError with the login hint."""
    if not cfg.apple_id:
        raise SessionError(f"no Apple ID configured; {LOGIN_HINT} or set ICLOUD_APPLE_ID")
    try:
        from pyicloud import PyiCloudService
        from pyicloud.exceptions import PyiCloudException
    except ImportError as e:  # pragma: no cover
        raise SessionError(f"pyicloud is not installed: {e}") from e

    try:
        # Only restore the saved session. Password entry belongs to the interactive CLI,
        # never to a headless keyring backend that may prompt or block.
        logging.getLogger(__name__).info("Apple restore: constructing session client")
        api = PyiCloudService(cfg.apple_id, None, cookie_directory=str(cfg.session_dir), authenticate=False, verify=True)
        configure_session(api)
        logging.getLogger(__name__).info("Apple restore: authenticating saved session")
        api.authenticate()
        logging.getLogger(__name__).info("Apple restore: authenticated")
    except PyiCloudException as e:
        raise SessionError(f"saved iCloud session is not usable ({type(e).__name__}); {LOGIN_HINT}") from e
    if getattr(api, "requires_2fa", False):
        raise SessionError(f"saved iCloud session needs 2FA again; {LOGIN_HINT}")
    return api


def is_folder(node: Any) -> bool:
    return node.type in ("folder", "app_library", "trash")


def child(node: Any, name: str) -> Any:
    """Find a direct child by name. Exact match first, then case-insensitive."""
    if not is_folder(node):
        raise NotAFolder(f"'{node.name}' is a file, not a folder")
    children = node.get_children()
    for c in children:
        if c.name == name:
            return c
    lowered = name.casefold()
    for c in children:
        if c.name.casefold() == lowered:
            return c
    raise NotFound(f"'{name}' not found in '{node.name}'")


def resolve(root: Any, parts: list[str]) -> Any:
    node = root
    for i, part in enumerate(parts):
        try:
            node = child(node, part)
        except NotFound as e:
            raise NotFound(f"'{join_path(parts[: i + 1])}' does not exist in iCloud Drive") from e
    return node


class NamedBytes(io.BytesIO):
    """BytesIO with a `name`, which pyicloud uses as the upload filename."""

    def __init__(self, data: bytes, name: str) -> None:
        super().__init__(data)
        self.name = name
