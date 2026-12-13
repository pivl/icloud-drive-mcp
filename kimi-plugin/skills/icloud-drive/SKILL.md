---
name: icloud-drive
description: Use when the user asks about files in their iCloud Drive — list or search folders, read or download files, upload, create folders, rename, move, trash or restore items. Triggers on phrases like "iCloud Drive", "my iCloud files", "айклауд", "файлы в iCloud". Uses the icloud_* MCP tools.
---

# iCloud Drive

This plugin connects Kimi to the user's personal iCloud Drive through their
self-hosted iCloud Drive Bridge (an MCP-over-HTTP server running on the user's
own machine, authorized via OAuth). The bridge talks to iCloud directly, so
files work whether or not they exist on any local device.

## When to use

- The user asks to list, browse or search files/folders in iCloud Drive.
- The user asks to read, summarize or download a file stored in iCloud Drive.
- The user asks to create, upload, rename, move or organize content in iCloud Drive.
- The user asks what is in their iCloud trash or wants something restored.

## Tools

- `icloud_status` — Apple ID in use, whether the saved session works, local sync folder. Call first when something fails.
- `icloud_list` — list a folder (default: root). Entries: path, name, type, size, modified, local.
- `icloud_info` — metadata for one item.
- `icloud_search` — name search under a folder; substring or glob (`* ? [`).
- `icloud_read_file` — read a file as UTF-8 text (lossy for binary), paged with `offset`/`max_bytes`.
- `icloud_download` — save a Drive file to a plain filename in the private exchange directory (maximum 100 MiB).
- `icloud_upload` — upload a plain filename from that same exchange directory into a Drive folder.
- `icloud_write_file` — create a text file from a string.
- `icloud_mkdir`, `icloud_rename`, `icloud_move` — folder organization.
- `icloud_trash`, `icloud_list_trash`, `icloud_restore` — trash management; nothing is permanently deleted.

Transfer arguments accept only bare filenames; absolute paths and directories are forbidden.
New OAuth clients require approval by the HA administrator in the add-on web UI.

Drive paths are forward-slash relative paths from the Drive root (`Documents/notes.txt`);
empty string is the root. `..` is rejected.

## Rules

1. Before `overwrite=true`, `icloud_trash`, `icloud_rename` or `icloud_move`, state
   what will change and proceed unless the user objects.
2. If a tool reports the iCloud session is not usable, tell the user to re-run
   `python -m app.cli login` inside the bridge container (needs the Apple ID
   password and a 2FA code). Do not retry such calls in a loop.
3. Report only what the tools return; never invent file listings or contents.
4. For large or binary files, prefer `icloud_download` over `icloud_read_file`;
   for long text files, page through with `offset`.
