"""Configuration: environment, session directory, local sync root.

Vendored unchanged from robworks-code/icloud-mcp (MIT).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

APPLE_ID_FILE = "apple_id"
DEFAULT_MAX_READ_BYTES = 200_000


@dataclass(frozen=True)
class Config:
    apple_id: str | None
    session_dir: Path
    local_root: Path | None
    max_read_bytes: int = DEFAULT_MAX_READ_BYTES
    transfer_root: Path = Path("/data/transfers")


def default_local_root(home: Path, platform: str) -> Path | None:
    if platform.startswith("win"):
        return home / "iCloudDrive"
    if platform == "darwin":
        return home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    return None


def read_saved_apple_id(session_dir: Path) -> str | None:
    f = session_dir / APPLE_ID_FILE
    try:
        value = f.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def save_apple_id(session_dir: Path, apple_id: str) -> None:
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / APPLE_ID_FILE).write_text(apple_id.strip() + "\n", encoding="utf-8")


def load_config(
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    platform: str | None = None,
) -> Config:
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    platform = sys.platform if platform is None else platform

    session_dir = Path(env.get("ICLOUD_SESSION_DIR") or (home / ".icloud-session"))
    apple_id = env.get("ICLOUD_APPLE_ID") or read_saved_apple_id(session_dir)

    raw_root = env.get("ICLOUD_LOCAL_ROOT")
    local_root = Path(raw_root) if raw_root else default_local_root(home, platform)
    if local_root is not None and not local_root.is_dir():
        local_root = None

    try:
        max_read = int(env.get("ICLOUD_MAX_READ_BYTES", DEFAULT_MAX_READ_BYTES))
    except ValueError:
        max_read = DEFAULT_MAX_READ_BYTES

    return Config(
        apple_id=apple_id,
        session_dir=session_dir,
        local_root=local_root,
        max_read_bytes=max(1, min(max_read, DEFAULT_MAX_READ_BYTES)),
        transfer_root=Path(env.get("TRANSFER_ROOT", "/data/transfers")),
    )
