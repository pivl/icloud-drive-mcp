# iCloud Drive Bridge

Connect [Kimi](https://www.kimi.com/) (or any MCP client) to your personal
iCloud Drive through a self-hosted MCP server — no Mac required.

```
MCP client (Kimi)
   │  streamable HTTP + OAuth 2.1 (PKCE, dynamic client registration)
   ▼
icloud-drive-bridge  (this repo, runs on your server)
   │  iCloud web APIs (pyicloud), session cookies only — no password stored
   ▼
iCloud Drive
```

## Repository layout

- [`server/`](server) — the bridge itself: MCP-over-HTTP server with a built-in,
  single-user OAuth 2.1 authorization server. Docker-first. See
  [server/README.md](server/README.md) for deployment (in Russian).
- [`kimi-plugin/`](kimi-plugin) — a [Kimi](https://www.kimi.com/) custom plugin
  bundle (`.kplugin` source) wrapping the bridge. Replace
  `USER_DOMAIN_PLACEHOLDER` in `kimi.plugin.json` with your server URL, pack it,
  and publish it to your own *Custom → Created by me* list.

## Features

14 tools: `status`, `list`, `info`, `search`, `read_file`, `download`,
`upload`, `write_file`, `mkdir`, `rename`, `move`, `trash`, `list_trash`,
`restore`. Reads work whether or not a file is synced locally; writes go
straight to iCloud. Nothing is ever deleted permanently — `trash` +
`restore` only.

## Status & caveats

- Apple provides **no official iCloud Drive API**; this project uses the same
  unofficial web endpoints as icloud.com and can break if Apple changes them.
- Accounts with **Advanced Data Protection** are not supported.
- The Drive engine in `server/app/engine/` is vendored unchanged from
  [robworks-code/icloud-mcp](https://github.com/robworks-code/icloud-mcp) (MIT,
  © 2026 Ryan Robson and Robworks Software LLC).

## License

MIT. See [LICENSE](LICENSE).
