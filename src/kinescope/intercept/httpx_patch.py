"""Record httpx clients Kinescope didn't build (ADR-0003).

`kinescope.http_client()` only helps when the caller constructs the client. Libraries build
their own (litellm, the OpenAI and Anthropic SDKs) and often cache them across calls, so
there is nothing to hand a Kinescope client to. While installed, this patcher wraps the
transport every `httpx.Client` / `httpx.AsyncClient` in the process is about to use, so the
exchange goes through the same transport shim as `http_client()`: same events, same replay,
same divergence detection.

The hook is `_transport_for_url`, the one place a client picks a transport for a request.
Hooking there, rather than at client construction or on `httpx.HTTPTransport`, is what
covers clients built before the session opened, per-URL mounts and proxies, and custom
transports (litellm sends through an aiohttp-backed one).

The transports are bound to the session that installed the patch, not to the active-session
contextvar, so requests made on worker threads are recorded too.
"""

from __future__ import annotations

import threading
from typing import Any

import httpx

from ..session import Session
from .http import KinescopeAsyncTransport, KinescopeTransport

HTTPX = "httpx"  # the capture kind stored in Run.capture
_HOOK = "_transport_for_url"  # where an httpx client picks the transport for a request

_lock = threading.Lock()
_installed: HttpxPatcher | None = None


def installed_for(session: Session) -> bool:
    """Whether `session` is the one currently patching httpx.

    Args:
        session: The session.

    Returns:
        Whether it is.
    """
    return _installed is not None and _installed.s is session


class HttpxPatcher:
    """Patches httpx so every client in the process records through one session.

    Args:
        session: The session.
    """

    def __init__(self, session: Session) -> None:
        self.s = session
        self._saved: tuple[Any, Any] | None = None

    def install(self) -> None:
        """Patch httpx's clients to record through the patcher's Session; a no-op if already done.

        Raises:
            RuntimeError: If another session is already patching httpx, or httpx lacks what
                the patch replaces.
        """
        global _installed
        with _lock:
            if _installed is self:
                return
            if _installed is not None:
                raise RuntimeError(
                    "another Kinescope session is already patching httpx; "
                    "only one session can patch it at a time"
                )
            sync_orig = getattr(httpx.Client, _HOOK, None)
            async_orig = getattr(httpx.AsyncClient, _HOOK, None)
            if sync_orig is None or async_orig is None:
                raise RuntimeError(
                    f"kinescope.patch() doesn't support httpx {httpx.__version__}: it has no "
                    "Client._transport_for_url to hook. Use kinescope.http_client() instead."
                )
            session = self.s

            def sync_patched(client: httpx.Client, url: httpx.URL) -> httpx.BaseTransport:
                transport: httpx.BaseTransport = sync_orig(client, url)
                if isinstance(transport, KinescopeTransport):
                    return transport  # an explicit kinescope.http_client(): already recorded
                return KinescopeTransport(transport, session)

            def async_patched(
                client: httpx.AsyncClient, url: httpx.URL
            ) -> httpx.AsyncBaseTransport:
                transport: httpx.AsyncBaseTransport = async_orig(client, url)
                if isinstance(transport, KinescopeAsyncTransport):
                    return transport
                return KinescopeAsyncTransport(transport, session)

            setattr(httpx.Client, _HOOK, sync_patched)
            setattr(httpx.AsyncClient, _HOOK, async_patched)
            self._saved = (sync_orig, async_orig)
            _installed = self

    def uninstall(self) -> None:
        """Restore httpx's clients; a no-op if this patcher installed nothing."""
        global _installed
        with _lock:
            if self._saved is None:
                return
            sync_orig, async_orig = self._saved
            setattr(httpx.Client, _HOOK, sync_orig)
            setattr(httpx.AsyncClient, _HOOK, async_orig)
            self._saved = None
            if _installed is self:
                _installed = None
