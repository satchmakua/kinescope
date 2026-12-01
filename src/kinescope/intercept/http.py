"""HTTP interception via custom httpx transports (DESIGN.md §4.4, §6.1).

This is the LLM/retrieval boundary. We wrap the real transport so we capture the exact
wire exchange — including SSE streaming bodies, which we buffer and re-materialize on
replay (chunks arrive batched: we reproduce *what* streamed, not its latency). The SDK's
own parser then rebuilds identical typed objects.

Time is imported by-value (`from time import ...`) so that a session capturing the clock
cannot intercept Kinescope's own internal timing.
"""

from __future__ import annotations

import base64
import json
from contextvars import ContextVar
from time import perf_counter
from time import time as _wall
from typing import Any

import httpx

from ..adapters import normalize_meta
from ..model import (
    REDACT_HEADER_FRAGMENTS,
    REDACT_HEADERS,
    REDACT_QUERY_PARAMS,
    REDACT_RESPONSE_HEADERS,
    Event,
    canon_hash,
)
from ..session import Session

# Stored response headers that would corrupt a re-materialized body (we store the
# already-decoded content), so we drop them when reconstructing the Response.
_STRIP_RESP_HEADERS = {"content-encoding", "content-length", "transfer-encoding"}

# True while a Kinescope transport is calling the transport it wraps. A transport can send
# through another httpx client, or wrap one of ours; under patch() that inner hop would be
# wrapped as well. One request is one event, so the inner hop passes straight through.
_inside: ContextVar[bool] = ContextVar("kinescope_inside_transport", default=False)


def _decode_body(body: bytes) -> Any:
    if not body:
        return None
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError):
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError:
            return {"__b64__": base64.b64encode(body).decode("ascii")}


def _is_secret_header(name: str) -> bool:
    lowered = name.lower()
    return lowered in REDACT_HEADERS or any(part in lowered for part in REDACT_HEADER_FRAGMENTS)


def _redact(headers: dict[str, str]) -> dict[str, str]:
    return {k: ("<redacted>" if _is_secret_header(k) else v) for k, v in headers.items()}


def _redacted_url(url: httpx.URL) -> str:
    """The URL as stored and hashed: credentials in it lose their values.

    That covers the query parameters in REDACT_QUERY_PARAMS and a `user:password@` in front
    of the host. The path is left alone. A URL with nothing to redact comes back exactly as
    sent, so recordings made before this existed keep matching.

    Args:
        url: The request's URL.

    Returns:
        The redacted URL.
    """
    items = url.params.multi_items()
    has_secret_param = any(name.lower() in REDACT_QUERY_PARAMS for name, _ in items)
    if not has_secret_param and not url.userinfo:
        return str(url)
    out = url
    if url.userinfo:
        out = out.copy_with(userinfo=b"REDACTED")
    if has_secret_param:
        kept = tuple((n, "REDACTED" if n.lower() in REDACT_QUERY_PARAMS else v) for n, v in items)
        out = out.copy_with(query=str(httpx.QueryParams(kept)).encode("ascii"))
    return str(out)


def _identity(request: httpx.Request) -> dict[str, Any]:
    """The match key for replay: method + url + body, deliberately header-free (§4.2).

    The URL is the redacted one: a key in the query string is no more part of a call's
    identity than a key in a header, so a recording replays for someone holding another.

    Args:
        request: The request.

    Returns:
        The identity.
    """
    return {
        "method": request.method,
        "url": _redacted_url(request.url),
        "body": _decode_body(request.content),
    }


def _full_payload(request: httpx.Request) -> dict[str, Any]:
    return {**_identity(request), "headers": _redact(dict(request.headers))}


def _live_headers(headers: httpx.Headers) -> list[tuple[str, str]]:
    """The response headers handed back to the caller while recording.

    Everything the server sent except the framing headers, which no longer describe the
    already-decoded body. Repeated headers stay separate, and `Set-Cookie` is kept: recording
    must not change what the program sees.

    Args:
        headers: The response's headers.

    Returns:
        The headers, as pairs.
    """
    return [(k, v) for k, v in headers.multi_items() if k.lower() not in _STRIP_RESP_HEADERS]


def _stored_headers(headers: httpx.Headers) -> dict[str, str]:
    """The response headers written to the recording: no framing headers, no credentials.

    Args:
        headers: The response's headers.

    Returns:
        The headers.
    """
    drop = _STRIP_RESP_HEADERS | REDACT_RESPONSE_HEADERS
    return {k: v for k, v in headers.items() if k.lower() not in drop}


def _replay_response(
    s: Session, seq: int, request: httpx.Request, input_hash: str
) -> httpx.Response:
    ev = s.expect(seq, "llm", input_hash, name=request.url.path)
    body = s.store.get_blob(ev.output_ref) if ev.output_ref else b""
    return httpx.Response(
        ev.meta.get("http.status", 200),
        headers=ev.meta.get("resp_headers", {}),
        content=body,
        request=request,
    )


def _persist(
    s: Session,
    seq: int,
    request: httpx.Request,
    status_code: int,
    raw: bytes,
    headers: dict[str, str],
    dur_ms: float,
    input_hash: str,
) -> None:
    meta = normalize_meta(_redacted_url(request.url), _decode_body(request.content), raw)
    meta["http.status"] = status_code
    meta["resp_headers"] = headers
    s.record_event(
        Event(
            run_id=s.run_id,
            seq=seq,
            kind="llm",
            name=request.url.path,
            input_hash=input_hash,
            input_ref=s.store.put_blob(_full_payload(request)),
            output_ref=s.store.put_blob(raw),
            status="ok" if status_code < 400 else "error",
            ts_wall=_wall(),
            dur_ms=dur_ms,
            meta=meta,
        )
    )


class KinescopeTransport(httpx.BaseTransport):
    """An httpx transport that records each request through the session, or replays it.

    Args:
        inner: The real transport.
        session: The session.
    """

    def __init__(self, inner: httpx.BaseTransport, session: Session) -> None:
        self._inner = inner
        self._s = session

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        # Nested inside a recorded tool body, or inside another Kinescope transport.
        """Record the request's exchange, or answer it from the recording.

        Args:
            request: The request.

        Returns:
            The response: the real one while recording, the recorded one while replaying.
        """
        if self._s.suppressed() or _inside.get():
            return self._inner.handle_request(request)
        request.read()  # a streamed or multipart body has to be in memory to be hashed
        seq = self._s.next_seq()
        input_hash = canon_hash(_identity(request))
        if self._s.should_replay(seq):
            return _replay_response(self._s, seq, request, input_hash)

        t0 = perf_counter()
        token = _inside.set(True)
        try:
            resp = self._inner.handle_request(request)
            raw = resp.read()
        finally:
            _inside.reset(token)
        dur_ms = (perf_counter() - t0) * 1000.0
        stored = _stored_headers(resp.headers)
        _persist(self._s, seq, request, resp.status_code, raw, stored, dur_ms, input_hash)
        return httpx.Response(
            resp.status_code, headers=_live_headers(resp.headers), content=raw, request=request
        )

    def close(self) -> None:
        """Close the real transport."""
        self._inner.close()


class KinescopeAsyncTransport(httpx.AsyncBaseTransport):
    """The async twin of `KinescopeTransport`.

    Args:
        inner: The real transport.
        session: The session.
    """

    def __init__(self, inner: httpx.AsyncBaseTransport, session: Session) -> None:
        self._inner = inner
        self._s = session

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Record the request's exchange, or answer it from the recording.

        Args:
            request: The request.

        Returns:
            The response: the real one while recording, the recorded one while replaying.
        """
        if self._s.suppressed() or _inside.get():
            return await self._inner.handle_async_request(request)
        await request.aread()  # a streamed or multipart body has to be in memory to be hashed
        seq = self._s.next_seq()
        input_hash = canon_hash(_identity(request))
        if self._s.should_replay(seq):
            return _replay_response(self._s, seq, request, input_hash)

        t0 = perf_counter()
        token = _inside.set(True)
        try:
            resp = await self._inner.handle_async_request(request)
            raw = await resp.aread()
        finally:
            _inside.reset(token)
        dur_ms = (perf_counter() - t0) * 1000.0
        stored = _stored_headers(resp.headers)
        _persist(self._s, seq, request, resp.status_code, raw, stored, dur_ms, input_hash)
        return httpx.Response(
            resp.status_code, headers=_live_headers(resp.headers), content=raw, request=request
        )

    async def aclose(self) -> None:
        """Close the real transport."""
        await self._inner.aclose()
