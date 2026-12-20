# iCloud Drive Bridge

Self-hosted MCP server that connects AI assistants (Kimi, Claude, any MCP
client) to your personal iCloud Drive over HTTP with OAuth 2.1 — no Mac
required. Ships as a **Home Assistant add-on** (Raspberry Pi friendly,
aarch64) and as a plain Docker image.

```
MCP client (Kimi cloud)
   │  streamable HTTP + OAuth 2.1 (PKCE, dynamic client registration)
   ▼
icloud-drive-bridge  (HA add-on or Docker, runs on your machine)
   │  iCloud web APIs (pyicloud), session cookies only — no password stored
   ▼
iCloud Drive
```

## Repository layout

- [iCloud Drive agent skill](skills/icloud-drive/SKILL.md) — guides agents to use MCP for Drive operations and the [Mac CLI](cli/README.md) for local transfers. To install for the current user, copy the entire `skills/icloud-drive` directory into `~/.agents/skills/` and start a new chat.

- [`icloud-drive-bridge/`](icloud-drive-bridge) — the server itself, packaged
  as a Home Assistant add-on (installable from this repo via the HA Add-on
  Store) and as a standalone Docker image. See
  [icloud-drive-bridge/README.md](icloud-drive-bridge/README.md) for the full
  deployment guide (in Russian).
- [`kimi-plugin/`](kimi-plugin) — a [Kimi](https://www.kimi.com/) custom
  plugin bundle (`.kplugin` source) wrapping the bridge. Replace
  `USER_DOMAIN_PLACEHOLDER` in `kimi.plugin.json` with your server URL, pack it,
  and publish it to your own *Custom → Created by me* list.

## Quick start (Home Assistant)

1. Make this repository **public** (HA Supervisor cannot clone private repos).
2. On your HA: **Settings → Add-ons → Add-on Store → ⋮ → Repositories** →
   add `https://github.com/pivl/icloud-drive-mcp`.
3. Install **iCloud Drive Bridge**, set `public_url` and `setup_password`,
   start it, then sign in once:
   `docker exec --user 1000:1000 -it <bridge-container> python -m app.cli login`
   (find the container name with `docker ps`; current HA uses `app_` and older
   versions use `addon_` followed by the repository id and add-on slug).
4. Open the add-on web UI in HA. Start Kimi OAuth, approve its pending client in HA, then reload the consent page and enter the setup password.
5. Manage issued grants and revoke access in the HA web UI; token values are never displayed.

## Features

19 tools: `status`, `list`, `info`, `search`, `read_file`, `download`,
`upload`, `write_file`, `mkdir`, `rename`, `move`, `trash`, `list_trash`,
`restore`, `download_file_content`, `upload_begin`, `upload_chunk`, `upload_finish`,
`transfer_close` (all prefixed with `icloud_`). Legacy upload/download use exchange filenames.
The [macOS CLI](cli/README.md) transfers binary files without passing the bytes through agent output. Writes go
straight to iCloud. Nothing is ever deleted permanently — `trash` +
`restore` only.

## Status & caveats

- Apple provides **no official iCloud Drive API**; this project uses the same
  unofficial web endpoints as icloud.com and can break if Apple changes them.
- Accounts with **Advanced Data Protection** are not supported.
- The Drive engine in `icloud-drive-bridge/app/engine/` is derived
  from [robworks-code/icloud-mcp](https://github.com/robworks-code/icloud-mcp)
  (MIT, © 2026 Ryan Robson and Robworks Software LLC).

## License

MIT. See [LICENSE](LICENSE).
