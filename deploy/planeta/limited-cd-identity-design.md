# Future limited Planeta CD identity (design only; NOT INSTALLED)

Scope: one PlanetaHost IP and pinned ED25519 host identity; one reviewed app service per release; no source-host fallback. ServGo and Flight share root-owned `/run/lock/planeta-cd-host.lock` across the entire transaction.

## Minimal access

- A separate unprivileged principal, not root, not in docker group, no interactive shell access, and no standing access.
- Generate a fresh ephemeral ED25519 key per authorized transaction in the disposable runner. The owner separately authorizes that public key for the specific one-time ticket. The future server-side authorized_keys entry must use OpenSSH `restrict`, a forced absolute root-owned executable, and bounded expiry; do not put a key or password in this PR.
- Intended shape (placeholder only, not install instructions): `restrict,expiry-time="<UTC expiry>",command="/usr/local/libexec/planeta-cd-gate" ssh-ed25519 <ephemeral public key>`. A dedicated principal's normal shell must not offer an interactive fallback; forced command implementation must reject SSH_ORIGINAL_COMMAND arguments, forwarding, file upload/SCP and arbitrary env.
- Forced command reads only bounded structured ticket on stdin. If privileged work is later approved, use one root-owned helper invoked via a narrowly scoped no-argument sudo rule or local authenticated control socket; no arbitrary docker, shell, file copy, systemctl, sudo argument or writable helper/script path. No production service password is available to the runner.
- The root-owned helper validates pinned host, operation, expiry, one-time nonce, exact repository/source/candidate/rollback/backup/schema receipt digests, one allowlisted service, immutable local image identity and explicit approval. Verify ticket authenticity against a separately held owner approval/signing key; the private owner key is never in GitHub. Do not equate repository write permission, key possession or synthetic evidence with live authority.

## Transaction boundary

Default operation is plan only. A future apply ticket is a distinct reviewed operation; the current PR cannot execute it. The helper must take the shared exclusive host lock using a root-owned regular file with symlink/ownership guards, verify encrypted fresh backup and clone schema evidence, then perform only an exact service-only no-deps/no-build/no-pull release, preserve protected volumes and all other services, and verify health. Keep lock held until verified health or exact app rollback. Never automatically restore databases or replay external notifications/paid work. The helper creates a redacted durable journal only; no raw environment, database rows, credentials, client tokens or logs in GitHub.

Revoke/expire the exact ephemeral key on completion or timeout; retain only the nonsecret proof and protected server-side audit journal. Independent post-state verification must prove key removal. Existing legacy deployment credentials remain disabled. No principal, sudo rule, forced command, lock file or key is installed by this draft.
