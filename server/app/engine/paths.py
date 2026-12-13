"""Drive path handling: forward-slash paths relative to the iCloud Drive root.

Vendored unchanged from robworks-code/icloud-mcp (MIT).
"""

from __future__ import annotations


class BadPath(ValueError):
    pass


def split_path(path: str | None) -> list[str]:
    """Turn 'A/B/c.txt' into ['A', 'B', 'c.txt']. Root is [] (empty or '/').

    Backslashes are accepted as separators. '.' segments are dropped.
    '..' and empty-after-strip names are rejected.
    """
    if path is None:
        return []
    parts: list[str] = []
    for raw in path.replace("\\", "/").split("/"):
        seg = raw.strip()
        if seg in ("", "."):
            continue
        if seg == "..":
            raise BadPath("'..' is not allowed in iCloud Drive paths")
        if "\x00" in seg:
            raise BadPath("null byte in path")
        parts.append(seg)
    return parts


def join_path(parts: list[str]) -> str:
    return "/".join(parts)


def parent_and_name(path: str) -> tuple[list[str], str]:
    parts = split_path(path)
    if not parts:
        raise BadPath("the Drive root has no parent")
    return parts[:-1], parts[-1]
