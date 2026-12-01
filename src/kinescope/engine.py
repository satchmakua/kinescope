"""The record() and replay() context managers, and the http_client() factories.

They are the public entry points that drive a Session (DESIGN.md §6.2, §6.3).
"""

from __future__ import annotations

import contextlib
import platform
from collections.abc import Callable, Iterator
from time import time as _wall
from typing import Any

import httpx

from ._version import __version__
from .intercept import httpx_patch
from .intercept.capture import CapturePatcher
from .intercept.http import KinescopeAsyncTransport, KinescopeTransport
from .intercept.httpx_patch import HTTPX, HttpxPatcher
from .intercept.stdlib import normalize_capture
from .model import Run, new_run_id
from .session import Policy, Session, active_session
from .store.base import TraceStore
from .store.local import LocalStore


def _versions() -> dict[str, str]:
    vers = {"kinescope": __version__, "python": platform.python_version()}
    with contextlib.suppress(Exception):
        import anthropic

        vers["anthropic"] = anthropic.__version__
    return vers


@contextlib.contextmanager
def record(
    label: str = "run",
    store: TraceStore | None = None,
    *,
    policy: Policy = "warn",
    capture: Any = (),
    snapshot: Callable[[], Any] | None = None,
) -> Iterator[Session]:
    """Record the nondeterministic boundaries of the agent code run inside this block.

    `capture` opts into stdlib interception: any of "clock", "rng", "uuid" (or "all").
    `capture=["httpx"]` records every httpx client in the process, as `patch()` does.
    Tool boundaries (`@kinescope.tool`) and HTTP/LLM boundaries are always captured.
    `snapshot` is an optional zero-arg callable; if given, agent state is auto-snapshotted
    after every LLM event (in addition to any explicit `kinescope.snapshot()` calls).

    Args:
        label: The run's label.
        store: The trace store; the local one by default.
        policy: The divergence policy the run is replayed under later.
        capture: The extra capture kinds.
        snapshot: Returns the agent's state, for a snapshot after every LLM event.

    Yields:
        The recording session.

    Raises:
        BaseException: Whatever the block raises, after the run is marked as an error.
    """
    store = store or LocalStore()
    capture_kinds = normalize_capture(capture)
    run = Run(
        run_id=new_run_id(),
        label=label,
        created_at=_wall(),
        status="recording",
        sdk_versions=_versions(),
        capture=capture_kinds,
    )
    store.create_run(run)
    ses = Session(store=store, run=run, mode="record", policy=policy)
    ses.snapshot_fn = snapshot
    patcher = CapturePatcher(ses, capture_kinds)
    token = ses.activate()
    try:
        patcher.install()  # inside the try: a failed install must still be undone below
        yield ses
        if run.status == "recording":
            run.status = "complete"
    except BaseException:
        run.status = "error"
        raise
    finally:
        ses.run_close_hooks()
        patcher.uninstall()
        store.update_run(run)
        store.commit()  # flush buffered events durably
        ses.deactivate(token)


@contextlib.contextmanager
def replay(
    run_id: str,
    store: TraceStore | None = None,
    *,
    policy: Policy = "warn",
) -> Iterator[Session]:
    """Re-run the same agent code; boundaries return recorded outputs instead of calling out.

    The exact stdlib capture set recorded with the run is re-applied so the boundary
    sequence stays aligned.

    Args:
        run_id: The run to replay.
        store: The trace store; the local one by default.
        policy: What a divergence does: strict raises, warn records it, off ignores it.

    Yields:
        The replay session.
    """
    store = store or LocalStore()
    run = store.get_run(run_id)
    run.divergences = []  # fresh divergence report for this replay
    recorded = store.events(run_id)
    ses = Session(store=store, run=run, mode="replay", policy=policy, recorded=recorded)
    patcher = CapturePatcher(ses, run.capture)
    token = ses.activate()
    try:
        patcher.install()  # inside the try: a failed install must still be undone below
        yield ses
        ses.finalize_replay()  # surface any recorded events the agent didn't reach
    finally:
        ses.run_close_hooks()
        patcher.uninstall()
        store.update_run(run)
        store.commit()  # flush buffered events durably
        ses.deactivate(token)


def patch() -> None:
    """Record every httpx client in the process through the active session.

    For clients you don't construct: libraries build their own (litellm, the OpenAI and
    Anthropic SDKs) and often cache them, so there's nowhere to pass `http_client()`. Call
    this inside `record()`; the run remembers it, so `replay()` and `fork()` re-apply it on
    their own. It is undone when the session closes. Calling it again is a no-op.

    Only httpx traffic is seen. Requests made with `requests`, raw aiohttp, or from a
    subprocess never reach the session.

    Raises:
        RuntimeError: If no session is active.
    """
    ses = active_session()
    if ses is None:
        raise RuntimeError("kinescope.patch() must be called inside record()/replay()")
    if not httpx_patch.installed_for(ses):
        patcher = HttpxPatcher(ses)
        patcher.install()
        ses.on_close(patcher.uninstall)
    if ses.mode != "replay" and HTTPX not in ses.run.capture:
        ses.run.capture.append(HTTPX)  # persisted when the session closes


def http_client(*, inner: httpx.BaseTransport | None = None, **kwargs: Any) -> httpx.Client:
    """A sync httpx.Client whose transport records/replays through the active session.

    Pass to the SDK, e.g. `anthropic.Anthropic(http_client=kinescope.http_client())`.
    `inner` overrides the real network transport (used by tests to inject a stub). It
    raises RuntimeError outside a session.

    Args:
        inner: The real transport; httpx's default when omitted.
        **kwargs: Passed on to httpx.Client.

    Returns:
        The client.
    """
    ses = _require_session()
    inner = inner if inner is not None else httpx.HTTPTransport()
    return httpx.Client(transport=KinescopeTransport(inner, ses), **kwargs)


def async_http_client(
    *, inner: httpx.AsyncBaseTransport | None = None, **kwargs: Any
) -> httpx.AsyncClient:
    """An async httpx.AsyncClient for `anthropic.AsyncAnthropic(http_client=...)`.

    Args:
        inner: The real transport; httpx's default when omitted.
        **kwargs: Passed on to httpx.AsyncClient.

    Returns:
        The client.
    """
    ses = _require_session()
    inner = inner if inner is not None else httpx.AsyncHTTPTransport()
    return httpx.AsyncClient(transport=KinescopeAsyncTransport(inner, ses), **kwargs)


def snapshot(state: Any, label: str | None = None) -> None:
    """Capture a content-addressed snapshot of document-shaped agent state at this point.

    A no-op outside a session and during replay (the recorded snapshots are authoritative).

    Args:
        state: The state, JSON-serializable.
        label: A label for the timeline.
    """
    ses = active_session()
    if ses is not None:
        ses.take_snapshot(state, label=label)


def _require_session() -> Session:
    ses = active_session()
    if ses is None:
        raise RuntimeError("kinescope.http_client() must be called inside record()/replay()")
    return ses
