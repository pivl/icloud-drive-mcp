# Bridge Security Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Close findings 1–5 and supporting risks, add HA token administration, deploy and revoke old tokens.
**Architecture:** MCP and ingress-only admin listeners share one transactional SQLite provider. Exchange operations use a descriptor-based sandbox. Root entrypoint prepares private runtime directories then drops privileges.
**Tech Stack:** Python 3.12, MCP 2.3.0, Starlette, SQLite, HA ingress.
**Spec:** ../specs/2026-12-13-security-admin-design.md

## Global Constraints
- No real domain/IP/secrets in git. Example hostname USER_DOMAIN_PLACEHOLDER.
- Keep access TTL 30 days and refresh TTL 90 days; no new replay-family policy.
- Keep full Drive read/write and upload/download inside the exchange directory.
- Owner approved publication to main, HA deployment and legacy-token revocation.

## Review Focus
- Symlinks/hardlinks/path races: descriptor-relative nofollow transfer tests.
- Refresh after revoke/restart: grant revocation and SQLite persistence tests.
- Fake ingress headers/public admin URLs: peer/admin/CSRF checks and listener separation tests.
- Unauthorized pending clients and unsafe callback schemes: registration/consent tests.
- Limits, storage errors, hostile Unicode input: bounds, rollback and error handling tests.

### Task 1: OAuth storage and client approval
Files: app/oauth_provider.py, app/auth_store.py, tests/test_security.py.
Interfaces: BridgeAuthProvider implements SDK API; approve_client(id), list_admin(), revoke_grant(id), revoke_all(); tokens carry hashed storage and grant ids.
- [x] Write and run failing tests for pending clients, revoke endpoint/SDK contract, old-state invalidation, persistence, no raw token storage, scopes and resource.
- [x] Implement bounded SQLite storage, approval state, escaped consent, grants and transactional revocation.
- [x] Run tests, commit security OAuth changes.

### Task 2: Transfer sandbox
Files: app/engine/transfers.py, service.py, config.py; tests/test_transfers.py.
Interfaces: Exchange.read(name), Exchange.write(name,stream,overwrite); Config.transfer_root.
- [x] Write/run failing tests: absolute/traversal, symlink/hardlink, quotas and rollback on interrupted/oversize stream.
- [x] Implement safe regular-file access, bounded stream transfers and public local fallback removal.
- [x] Run tests, commit confinement.

### Task 3: Ingress panel and HTTP integration
Files: app/admin.py, app/http_security.py, server.py; tests/test_http.py.
Interfaces: admin_app(provider); public_app built with body/rate/trusted host checks, no admin routes.
- [x] Write/run failing tests for peer/admin/CSRF denial, approval, token metadata, last use, revoke and public listener isolation.
- [x] Implement forms, distinct listener, rate/bounds middleware, resource validation and revoke routes.
- [x] Run complete suite, commit integration.

### Task 4: Container, docs, deployment
Files: Dockerfile, run.sh/bootstrap.py, config.yaml, requirements.lock, README files and plugin skill.
- [x] Pin dependencies/image; enable ingress and remove port mappings; bootstrap private ownership and drop privileges.
- [x] Run tests, image/build checks and independent whole-branch review; resolve important findings.
- [x] Scan changes for secrets, commit and push main; refresh HA store and update installed addon.
- [x] Remove existing host 8081 mapping. Confirm legacy JSON invalidated and Apple session still online without displaying identity.
- [x] Verify public 401, admin isolation, approval, fresh grant use, revoke->401/invalid_grant, no old tokens, and nginx/core checks.


## Completion record

Implemented inline after owner approval. Independent read-only security review found and prompted fixes for consent CSP redirects, first-transfer initialization, buffered-upload concurrency and shared anonymous/authenticated rate quotas. All were fixed before final validation.

Deployment revealed Apple POST transport timeouts. Final 1.1.3 uses a certificate-verified TLS 1.2 outbound Apple adapter with 10/30-second deadlines; public reverse-proxy TLS policy is unchanged. Restoring saved sessions bypasses headless password keyring lookup. This is a compatibility ruling based on direct API probes and successful deployed online status, not a change to OAuth token lifetimes.

Final result: 26 tests pass; 55 locked packages returned no OSV findings at verification time. Version 1.1.3 built and started on HA. Legacy JSON was removed and pre-upgrade access and refresh probes were rejected. A new unapproved client was blocked; HA approval enabled OAuth; unsafe transfer paths were rejected remotely; ingress UI showed last-use timestamps. Revocation by the UI produced MCP 401 and refresh invalid_grant. The test client and all its remaining grants were deleted. Saved Apple session online=true. HA core configuration check passed; existing HA HTTPS remained available; direct forged ingress requests received 403; host port mapping is disabled.

No product changes deferred other than the owner's explicit exclusion of finding 6. Access TTL remains 30 days, refresh TTL 90 days, with the original renewal/replay behavior. Full Drive read/write remains intentional.
