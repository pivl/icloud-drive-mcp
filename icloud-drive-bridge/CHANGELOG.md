# Changelog

## 1.2.1

- Expose read explicitly on named files for multipart uploads with requests on Python 3.12. Covers both legacy exchange and binary uploads.

## 1.2.0

- Transfer binary files through five new grant-bound MCP tools with Base64 chunks, SHA-256 validation and automatic cleanup. Existing grants and exchange tools remain valid.
- Add a companion Mac CLI with separate OAuth login, Keychain storage and metadata-only transfer results.

## 1.1.4

- Preserve same-origin browser form submissions on OAuth consent with Referrer-Policy strict-origin. The previous no-referrer policy caused Origin:null and rejected valid login attempts. Query strings remain excluded from outgoing referrers; foreign/null origins and invalid CSRF remain rejected.

## 1.1.3

- Restore Apple sessions without consulting a headless password keyring.
- Bound outgoing Apple connection/read times and use certificate-verified TLS 1.2 for API POST network compatibility. Public HTTPS TLS remains managed by the proxy.
- Add credential-free network-stage diagnostics: host, HTTP status, elapsed time only.

## 1.1.0

- Add an administrator-only HA ingress panel to approve clients, see grants and last MCP access, and revoke one or all grants.
- Require HA approval before OAuth consent can issue tokens; show actual client identity, callback and Drive permissions.
- Enable OAuth revocation, with public-client compatibility and transactional invalidation of the full grant.
- Replace JSON OAuth storage with private SQLite and hashed opaque tokens. Old JSON state is invalidated on upgrade; reconnect MCP clients. Apple sessions are preserved.
- Confine upload/download to flat exchange filenames; reject absolute paths, traversal, symlinks, hard links and nonregular files. Enforce file/directory quotas and serialize transfers.
- Drop runtime privileges, protect application code, remove default host port exposure, add HTTP input limits and separate anonymous/client rate quotas.
- Pin base image digest and all Python dependency versions/hashes; add security regression tests.
- Keep full Drive read/write, access-token lifetime 30 days and refresh-token lifetime 90 days.
