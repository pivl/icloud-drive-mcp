# Bridge security and HA administration

Approved by the owner on 2026-12-13: confined upload/download exchange directory, HA approval of new clients, access to the entire Drive. Implement and publish to main, deploy HA, revoke all legacy tokens. No user domain or secrets in this repository; examples use USER_DOMAIN_PLACEHOLDER.

## Approach
Keep the current Python MCP application. Add a separate admin listener on 8099 via HA ingress, accepting only the Supervisor peer and admin identity. The public 8080 listener must never serve administration. A public admin URL with another password was rejected because HA already supplies identity. Removing upload/download was rejected in favor of a confined exchange directory.

## Behavior
- SQLite transactions replace JSON OAuth state. Store token digests and metadata, not raw token values. Legacy JSON is deleted on initial upgrade and its clients/tokens are intentionally not migrated. Preserve the Apple session. Access TTL remains 30 days, refresh TTL 90 days; no new absolute grant expiry or refresh replay-family policy (review finding 6 excluded).
- A new client is pending until explicitly approved in the HA panel. Display client identity, redirect URIs and full Drive permissions in consent. Escaping, CSRF, frame protection, body/rate limits and bounded registration storage are mandatory.
- Admin panel lists clients and grants, dates, expiry, last authenticated MCP use and token identifiers, never token secrets. Approve/delete clients, revoke a grant or all grants. A grant revoke invalidates all access and refresh tokens. Admin operations require a CSRF nonce and trusted ingress admin identity.
- Local transfers are flat filenames under /data/transfers. Reject absolute paths, traversal, symlinks, nonregular files and hard links; use descriptor-relative nofollow operations. Default per-file max 100 MiB, total 512 MiB, at most 256 files. Bound streaming and clean partial files; no local sync fallback in the public service. Full Drive read/write operations remain available.
- Root bootstrap only repairs ownership of private runtime data, then drops to UID/GID 1000 with a cleared secret-bearing environment. Code is root owned and not writable by the runtime. No host port publication. Internal MCP access limited to proxy/loopback/ingress paths as appropriate; token resource canonicalized and validated.
- Dependency versions and hashes are locked; base image digest pinned. Add regression tests and rerun external auth, ingress denial, revocation and filesystem controls after HA deployment.

## Builder choices
Use stdlib sqlite3, HTML forms, Starlette and existing MCP SDK; no frontend framework. Server-side forms avoid browser storage of tokens. Quotas/rates are conservative defaults documented in the add-on README. HA panel uses relative URLs and no external assets.
