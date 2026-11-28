# 3. Recording httpx clients Kinescope didn't build

- **Status:** Accepted
- **Date:** 2026-11-28

## Context

ADR-0002 put interception at the httpx transport and had the caller pass
`http_client=kinescope.http_client()`. That works when the caller builds the client. It
doesn't work for the code I most wanted to record:

- **Libraries build their own clients.** litellm, and frameworks on top of it, never give
  the caller a place to pass one.
- **They cache them.** The client is often built on the first call and reused, sometimes
  before any recording starts.
- **They don't always use httpx's own network transport.** litellm 1.x puts an
  aiohttp-backed transport inside an `httpx.AsyncClient`.

I hit this trying to record my forecasting bot, whose model calls go through
`forecasting_tools`, then litellm.

Options considered:

1. **Wrap clients as they are constructed** (patch `Client.__init__`). Misses every client
   built before the session opened, which is the cached case.
2. **Patch `httpx.HTTPTransport.handle_request`.** Covers clients built earlier, but misses
   custom transports, including litellm's.
3. **Patch `Client._transport_for_url`**, the one place a client picks the transport for a
   request, and wrap whatever it returns.

## Decision

**Option 3, opt-in.** `kinescope.patch()`, or `capture=["httpx"]` (CLI: `--capture httpx`),
replaces `_transport_for_url` on `httpx.Client` and `httpx.AsyncClient` while a session is
open. Each request's transport is wrapped in the same `KinescopeTransport` /
`KinescopeAsyncTransport` that `http_client()` uses, so events, replay, forking and the
divergence detector are unchanged.

- **It is a capture kind.** `"httpx"` is stored in `Run.capture`, so replay and fork
  re-apply it without the agent's code asking. A script that has never heard of Kinescope
  records and replays from the CLI.
- **It is process-wide while installed, and bound to one session.** The wrapped transports
  hold the session directly, not through the contextvar, so requests on worker threads are
  recorded. Only one session can patch at a time.
- **It is always undone** when the session closes, including when the block raises.
- **`"all"` still means clock, rng and uuid.** Recording every httpx client in the process
  is its own choice, not something `capture="all"` should start doing to existing callers.
- **A client from `http_client()` is left alone**, so it isn't recorded twice.
- **One request is one event.** A transport that sends through another httpx client, or
  wraps a Kinescope transport, would otherwise be wrapped at both levels. While a Kinescope
  transport is calling the transport it wraps, any Kinescope transport reached from inside
  it passes straight through.

This keeps ADR-0002's rule: interception is at the httpx transport, and no SDK method is
patched. It widens the monkeypatch surface from clock/RNG/UUID to include one httpx method,
scoped to the open session.

Recording clients I don't control also means meeting credentials in places nobody listed in
advance, so redaction grew with it:

- **Request headers** are stripped by a broad name pattern as well as by the fixed list.
  They are neither part of a call's identity nor served back on replay, so stripping one
  too many costs nothing.
- **Credentials in the URL** are stripped from the stored URL and left out of the call's
  identity: a `user:password@`, and an explicit list of query parameter names. The list is
  exact, not a pattern, because these values leave the identity. A pattern would make
  `?page_token=A` and `?page_token=B` the same call.
- **`Set-Cookie`** is dropped from the stored response headers. The live response keeps it:
  recording must not change what the program sees.
- **Bodies and URL paths are not redacted.** `export_bundle` is the backstop: it refuses to
  write a bundle that contains the value of a credential-looking environment variable.

## Consequences

- **A private httpx method.** `_transport_for_url` isn't public API. It exists in httpx
  0.27 through 0.29, `install()` checks for it and raises a clear error if it's gone, and
  the dependency is already capped at `<1`. If httpx renames it, `patch()` fails loudly and
  `http_client()` keeps working.
- **Only httpx is seen.** `requests`, raw aiohttp, and subprocesses never reach the session.
  A run that also fetches with `requests` records its model calls and nothing else, and its
  replay diverges wherever that unrecorded input changes a prompt.
- **Everything httpx sends is recorded**, not just model calls: telemetry, token refreshes,
  anything. That is the point for determinism. It also means whatever those calls carry in
  their bodies is stored as sent, a token refresh's body included. Recordings are local by
  default, and the export scan only finds values it has been given.
- **Responses are read to the end** before they are handed back, as with `http_client()`.
  Under `patch()` that now applies to every client, so a stream that never ends blocks.
- **Ordering is still positional.** Concurrent calls can reorder between record and replay.
  That is flagged as a divergence, as before, and not repaired.
