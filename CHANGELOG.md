# Changelog

## 0.0.4 (2026-11-28)

- **`kinescope.patch()`** records every httpx client in the process while a session is
  open: clients a library built, clients cached before recording started, and custom
  transports such as litellm's aiohttp-backed one. It reaches worker threads and is undone
  when the session closes. `capture=["httpx"]` does the same, and the run remembers it, so
  replay and fork re-apply it. See ADR-0003.
- **`kinescope record --capture httpx -- python agent.py`** records a script that has no
  Kinescope code in it.
- **Redaction covers more.** Request headers are stripped by name pattern as well as by the
  fixed list (`proxy-authorization`, `x-openrouter-token`, `ocp-apim-subscription-key`,
  `x-hub-signature`). Credentials in the URL are stripped from the stored URL and left out
  of a call's identity: a `user:password@`, and the query parameters in
  `REDACT_QUERY_PARAMS` (`key`, `api_key`, `access_token`, `token`, `client_secret`,
  `refresh_token`, `password`, `sig`, `signature`, the AWS and Google presigned-URL
  parameters). `Set-Cookie` is dropped from stored response headers. URLs with nothing to
  redact are stored and matched exactly as before. Request and response bodies and URL
  paths are not redacted.
- **One request is one event.** A transport that sends through another httpx client, or
  wraps a Kinescope transport, is no longer recorded at both levels.
- **Streamed and multipart request bodies record.** They used to raise
  `httpx.RequestNotRead`, because the body was hashed before it was read.
- **A capture kind that fails to install is undone.** The failed run is marked as an error,
  and the session that was active before stays active.
- **`all` combines with other kinds:** `--capture httpx,all`.
- **`export_bundle` refuses a bundle that holds a secret.** It searches what it is about to
  write for the value of every credential-looking environment variable, and for any string
  passed in `secrets=`, and raises `SecretLeakError` naming the variable and the event.
  Values are found as they are, JSON-escaped, or URL-encoded. `scan_env=False`, or
  `--no-secret-scan` on the CLI, skips it.
- **Runs are stamped with the real Kinescope version.** Every run used to say 0.0.1.

### Upgrading from 0.0.3

- **Recordings whose URLs carry a credential.** A recording made before 0.0.4 whose URLs
  hold one of the listed query parameters, or a `user:password@`, reports an input mismatch
  on replay, because those values have left the call's identity. It still replays by
  position.
- **Calls that differ only in such a value now match.** `?token=A` and `?token=B` have the
  same identity.
- **The `httpx` capture kind needs 0.0.4.** A run or bundle recorded with it doesn't replay
  on an older Kinescope.
- **Replay sets no cookies.** `Set-Cookie` isn't stored. While recording, the program still
  receives it.

## 0.0.3 (2026-11-28)

- **Recording from worker threads.** `LocalStore` shares one SQLite connection across
  threads behind a lock. Before this, a boundary crossed on any thread other than the one
  that opened the store failed with SQLite's same-thread error, so a harness that runs
  tasks on a thread pool couldn't be recorded. Found by recording a gatecheck run.
