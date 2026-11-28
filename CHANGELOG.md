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
  fixed list (`proxy-authorization`, `x-openrouter-token`, `x-client-secret`). Key-like
  query parameters (`key`, `api_key`, `apikey`, `api-key`, `access_token`, `token`) are
  stripped from the stored URL and left out of a call's identity. `Set-Cookie` is dropped
  from stored response headers. URLs with nothing to redact are stored and matched exactly
  as before, so existing recordings still replay.
- **`export_bundle` refuses a bundle that holds a secret.** It searches what it is about to
  write for the value of every credential-looking environment variable, and for any string
  passed in `secrets=`, and raises `SecretLeakError` naming the variable and the event.
  `scan_env=False`, or `--no-secret-scan` on the CLI, skips it.
- **Runs are stamped with the real Kinescope version.** Every run used to say 0.0.1.

## 0.0.3 (2026-11-28)

- **Recording from worker threads.** `LocalStore` shares one SQLite connection across
  threads behind a lock. Before this, a boundary crossed on any thread other than the one
  that opened the store failed with SQLite's same-thread error, so a harness that runs
  tasks on a thread pool couldn't be recorded. Found by recording a gatecheck run.
