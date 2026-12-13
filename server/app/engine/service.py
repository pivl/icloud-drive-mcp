"""Hybrid routing: online iCloud Drive is the source of truth, the local sync folder is a read fast path.

Vendored unchanged from robworks-code/icloud-mcp (MIT).
"""

from __future__ import annotations

import fnmatch
import shutil
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .config import Config
from .local import LocalState, local_path, local_state
from .online import NamedBytes, NotFound, SessionError, child, connect, is_folder, resolve
from .paths import BadPath, join_path, parent_and_name, split_path

CHUNK = 1 << 16


class DriveService:
    """All operations return plain dicts/lists so the MCP layer stays thin."""

    def __init__(self, cfg: Config, connect_fn: Callable[[Config], Any] = connect) -> None:
        self.cfg = cfg
        self._connect = connect_fn
        self._api: Any = None
        self._session_error: str | None = None

    # ---- session -------------------------------------------------------

    def _drive(self) -> Any:
        if self._api is None:
            try:
                self._api = self._connect(self.cfg)
            except SessionError as e:
                self._session_error = str(e)
                raise
            self._session_error = None
        return self._api.drive

    def _root(self) -> Any:
        return self._drive().root

    def _node(self, path: str) -> Any:
        return resolve(self._root(), split_path(path))

    def _folder(self, path: str) -> Any:
        node = self._node(path)
        if not is_folder(node):
            raise NotFound(f"'{path or '/'}' is a file, not a folder")
        return node

    # ---- metadata ------------------------------------------------------

    def _describe(self, node: Any, parts: list[str]) -> dict[str, Any]:
        folder = is_folder(node)
        size = None if folder else node.size
        modified = node.date_modified
        return {
            "path": join_path(parts),
            "name": node.name,
            "type": "folder" if folder else "file",
            "size": size,
            "modified": modified.isoformat() if modified else None,
            "local": str(local_state(self.cfg.local_root, parts, size, folder)),
        }

    def status(self) -> dict[str, Any]:
        online = True
        error = None
        try:
            self._root()
        except SessionError as e:
            online, error = False, str(e)
        return {
            "apple_id": self.cfg.apple_id,
            "session_dir": str(self.cfg.session_dir),
            "online": online,
            "online_error": error,
            "local_root": str(self.cfg.local_root) if self.cfg.local_root else None,
        }

    def list(self, path: str = "") -> list[dict[str, Any]]:
        parts = split_path(path)
        node = self._folder(path)
        return [self._describe(c, parts + [c.name]) for c in node.get_children()]

    def info(self, path: str) -> dict[str, Any]:
        parts = split_path(path)
        return self._describe(self._node(path), parts)

    def search(
        self,
        query: str,
        path: str = "",
        max_depth: int = 3,
        max_results: int = 100,
        max_folders: int = 2000,
    ) -> dict[str, Any]:
        """Breadth-first name search under `path`. Glob if the query has wildcards, else substring."""
        use_glob = any(ch in query for ch in "*?[")
        needle = query.casefold()
        start_parts = split_path(path)
        start = self._folder(path)
        results: list[dict[str, Any]] = []
        queue: deque[tuple[Any, list[str], int]] = deque([(start, start_parts, 0)])
        visited = 0
        truncated = False
        while queue:
            node, parts, depth = queue.popleft()
            visited += 1
            if visited > max_folders:
                truncated = True
                break
            for c in node.get_children():
                name = c.name
                hit = fnmatch.fnmatchcase(name.casefold(), needle) if use_glob else needle in name.casefold()
                cparts = parts + [name]
                if hit:
                    results.append(self._describe(c, cparts))
                    if len(results) >= max_results:
                        return {"results": results, "truncated": True, "folders_visited": visited}
                if is_folder(c) and depth + 1 < max_depth:
                    queue.append((c, cparts, depth + 1))
        return {"results": results, "truncated": truncated, "folders_visited": visited}

    # ---- reads ---------------------------------------------------------

    def _local_file_if_hydrated(self, parts: list[str], online_size: int | None) -> Path | None:
        root = self.cfg.local_root
        if root is None:
            return None
        if local_state(root, parts, online_size, is_dir=False) is LocalState.HYDRATED:
            return local_path(root, parts)
        return None

    def _open_online(self, node: Any) -> Any:
        resp = node.open(stream=True)
        return resp.raw

    def read_file(self, path: str, offset: int = 0, max_bytes: int | None = None) -> dict[str, Any]:
        """Return up to max_bytes of a file as text (UTF-8, lossy). Local copy first."""
        if offset < 0:
            raise BadPath("offset must be >= 0")
        limit = self.cfg.max_read_bytes if max_bytes is None else min(max_bytes, self.cfg.max_read_bytes)
        parts = split_path(path)

        source = "online"
        size: int | None
        warning = None
        try:
            node = self._node(path)
            if is_folder(node):
                raise NotFound(f"'{path}' is a folder")
            size = node.size
            local = self._local_file_if_hydrated(parts, size)
        except SessionError as e:
            # Degraded: no session, but a local copy may exist. Size cannot be verified.
            local = self._local_file_if_hydrated(parts, None)
            if local is None:
                raise
            node, size, warning = None, local.stat().st_size, f"served from local copy without online verification: {e}"

        if local is not None:
            source = "local"
            with local.open("rb") as f:
                f.seek(offset)
                data = f.read(limit)
        else:
            raw = self._open_online(node)
            data = _read_window(raw, offset, limit)

        total = size if size is not None else offset + len(data)
        out = {
            "path": join_path(parts),
            "source": source,
            "offset": offset,
            "bytes": len(data),
            "total_size": total,
            "truncated": offset + len(data) < (total or 0),
            "text": data.decode("utf-8", errors="replace"),
        }
        if warning:
            out["warning"] = warning
        return out

    def download(self, path: str, dest: str, overwrite: bool = False) -> dict[str, Any]:
        """Copy a Drive file to a local path. Local copy first, else stream from iCloud."""
        parts = split_path(path)
        target = Path(dest).expanduser()
        if target.is_dir():
            target = target / parts[-1]
        if target.exists() and not overwrite:
            raise FileExistsError(f"{target} exists; pass overwrite=true to replace it")

        warning = None
        try:
            node = self._node(path)
            if is_folder(node):
                raise NotFound(f"'{path}' is a folder; download files one at a time")
            local = self._local_file_if_hydrated(parts, node.size)
        except SessionError as e:
            local = self._local_file_if_hydrated(parts, None)
            if local is None:
                raise
            node, warning = None, f"copied from local copy without online verification: {e}"

        target.parent.mkdir(parents=True, exist_ok=True)
        if local is not None:
            shutil.copyfile(local, target)
            source = "local"
        else:
            with target.open("wb") as f:
                shutil.copyfileobj(self._open_online(node), f, CHUNK)
            source = "online"
        out = {"path": join_path(parts), "saved_to": str(target), "size": target.stat().st_size, "source": source}
        if warning:
            out["warning"] = warning
        return out

    # ---- writes (always online) ---------------------------------------

    def _existing_child(self, folder: Any, name: str) -> Any | None:
        try:
            return child(folder, name)
        except NotFound:
            return None

    def _put(self, folder_path: str, name: str, data: bytes, overwrite: bool) -> dict[str, Any]:
        folder = self._folder(folder_path)
        existing = self._existing_child(folder, name)
        if existing is not None:
            if not overwrite:
                raise FileExistsError(f"'{join_path(split_path(folder_path) + [name])}' exists; pass overwrite=true")
            existing.move_to_trash()
            folder.get_children(force=True)
        folder.upload(NamedBytes(data, name))
        folder.get_children(force=True)
        node = child(folder, name)
        return self._describe(node, split_path(folder_path) + [node.name])

    def upload(
        self, local_file: str, dest_folder: str = "", name: str | None = None, overwrite: bool = False
    ) -> dict[str, Any]:
        src = Path(local_file).expanduser()
        if not src.is_file():
            raise FileNotFoundError(f"{src} is not a file")
        return self._put(dest_folder, name or src.name, src.read_bytes(), overwrite)

    def write_file(self, path: str, content: str, overwrite: bool = False) -> dict[str, Any]:
        parent, name = parent_and_name(path)
        return self._put(join_path(parent), name, content.encode("utf-8"), overwrite)

    def mkdir(self, path: str) -> dict[str, Any]:
        parent, name = parent_and_name(path)
        folder = self._folder(join_path(parent))
        existing = self._existing_child(folder, name)
        if existing is not None:
            if is_folder(existing):
                return self._describe(existing, parent + [existing.name])
            raise FileExistsError(f"'{path}' exists and is a file")
        folder.mkdir(name)
        folder.get_children(force=True)
        node = child(folder, name)
        return self._describe(node, parent + [node.name])

    def rename(self, path: str, new_name: str) -> dict[str, Any]:
        parent, _ = parent_and_name(path)
        if split_path(new_name) != [new_name.strip()]:
            raise BadPath("new_name must be a bare name, not a path")
        node = self._node(path)
        node.rename(new_name.strip())
        folder = self._folder(join_path(parent))
        folder.get_children(force=True)
        node = child(folder, new_name.strip())
        return self._describe(node, parent + [node.name])

    def move(self, path: str, dest_folder: str) -> dict[str, Any]:
        node = self._node(path)
        dest = self._folder(dest_folder)
        if self._existing_child(dest, node.name) is not None:
            raise FileExistsError(f"'{node.name}' already exists in '{dest_folder or '/'}'")
        self._drive().move_nodes_to_node([node], dest)
        src_parent, _ = parent_and_name(path)
        self._folder(join_path(src_parent)).get_children(force=True)
        dest.get_children(force=True)
        moved = child(dest, node.name)
        return self._describe(moved, split_path(dest_folder) + [moved.name])

    def trash(self, path: str) -> dict[str, Any]:
        parent, _ = parent_and_name(path)
        node = self._node(path)
        desc = self._describe(node, split_path(path))
        node.move_to_trash()
        self._folder(join_path(parent)).get_children(force=True)
        desc["trashed"] = True
        return desc

    def list_trash(self) -> list[dict[str, Any]]:
        trash = self._drive().trash
        trash.get_children(force=True)
        return [self._describe(c, ["(trash)", c.name]) for c in trash.get_children()]

    def restore(self, name: str) -> dict[str, Any]:
        trash = self._drive().trash
        trash.get_children(force=True)
        node = child(trash, name)
        node.recover()
        trash.get_children(force=True)
        self._root().get_children(force=True)
        return {"name": node.name, "restored": True}


def _read_window(raw: Any, offset: int, limit: int) -> bytes:
    """Read `limit` bytes starting at `offset` from a non-seekable stream."""
    skipped = 0
    while skipped < offset:
        chunk = raw.read(min(CHUNK, offset - skipped))
        if not chunk:
            return b""
        skipped += len(chunk)
    buf = bytearray()
    while len(buf) < limit:
        chunk = raw.read(min(CHUNK, limit - len(buf)))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)
