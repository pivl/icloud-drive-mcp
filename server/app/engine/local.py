"""Local sync folder: where a Drive path would live on disk and whether it is really there.

Vendored unchanged from robworks-code/icloud-mcp (MIT).
"""

from __future__ import annotations

import os
import sys
from enum import StrEnum
from pathlib import Path

# Windows cloud-files placeholders carry one of these attributes.
_FILE_ATTRIBUTE_OFFLINE = 0x1000
_FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
_PLACEHOLDER_ATTRS = _FILE_ATTRIBUTE_OFFLINE | _FILE_ATTRIBUTE_RECALL_ON_OPEN | _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS


class LocalState(StrEnum):
    HYDRATED = "hydrated"  # full bytes on disk, size matches iCloud
    PLACEHOLDER = "placeholder"  # name exists but bytes are not (or not current)
    ABSENT = "absent"  # nothing on disk, or no local root at all


def local_path(root: Path, parts: list[str]) -> Path:
    return root.joinpath(*parts) if parts else root


def _is_windows_placeholder(st: os.stat_result) -> bool:
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _PLACEHOLDER_ATTRS)


def _mac_stub(path: Path) -> Path:
    # macOS writes `.name.icloud` next to where the evicted file would be.
    return path.with_name(f".{path.name}.icloud")


def local_state(
    root: Path | None,
    parts: list[str],
    online_size: int | None,
    is_dir: bool,
    platform: str | None = None,
) -> LocalState:
    """Classify the local copy of a Drive item.

    `online_size` is iCloud's size for a file (None for folders). A file whose
    on-disk size differs from iCloud is reported as a placeholder so it is never
    read in place of the current cloud copy.
    """
    if root is None:
        return LocalState.ABSENT
    platform = sys.platform if platform is None else platform
    path = local_path(root, parts)

    if is_dir:
        return LocalState.HYDRATED if path.is_dir() else LocalState.ABSENT

    try:
        st = path.stat()
    except FileNotFoundError:
        if platform == "darwin" and _mac_stub(path).exists():
            return LocalState.PLACEHOLDER
        return LocalState.ABSENT
    except OSError:
        return LocalState.PLACEHOLDER

    if _is_windows_placeholder(st):
        return LocalState.PLACEHOLDER
    if online_size is not None and st.st_size != online_size:
        return LocalState.PLACEHOLDER
    return LocalState.HYDRATED
