"""Failure paths and awkward inputs for patch() and the transport shim.

Recording every httpx client in a process means meeting things `http_client()` users rarely
did: a second session trying to patch, bodies that are streamed, transports that send
through other clients, and credentials in places nobody listed.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import time

import httpx
import pytest

import kinescope
from kinescope.intercept.stdlib import normalize_capture
from kinescope.store.local import LocalStore

SECRET = "SUPERSECRETVALUE123"


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "path": request.url.path})


def _forbidden(request: httpx.Request) -> httpx.Response:
    raise AssertionError("replay touched the network")


def _on_disk(root) -> bytes:
    out = b""
    for path in root.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            out += gzip.decompress(data) if path.suffix == ".gz" else data
    return out


def _stored_input(store: LocalStore, run_id: str, index: int = 0) -> dict:
    return json.loads(store.get_blob(store.events(run_id)[index].input_ref))


# --- a failed install leaves nothing behind ---------------------------------


def test_failed_install_leaves_nothing_behind(tmp_path):
    """A second session can't patch httpx while one already is. When that fails, the first
    session must still be the active one and the clock must not stay patched."""
    store = LocalStore(tmp_path / ".kinescope")
    real_time = time.time

    with kinescope.record("outer", store=store) as outer:
        kinescope.patch()
        with pytest.raises(RuntimeError, match="already patching"):  # noqa: PT012
            with kinescope.record("inner", store=store, capture=["clock", "httpx"]):
                pass
        assert kinescope.active_session() is outer
        assert time.time is real_time

    assert time.time is real_time
    assert kinescope.active_session() is None
    inner = next(r for r in store.list_runs() if r.label == "inner")
    assert inner.status == "error"


# --- recording doesn't change what the program sees --------------------------


def test_cookies_still_reach_the_program_while_recording(tmp_path):
    root = tmp_path / ".kinescope"
    store = LocalStore(root)
    seen_cookies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(request.headers.get("cookie"))
        return httpx.Response(200, json={"ok": True}, headers={"set-cookie": f"sid={SECRET}"})

    with kinescope.record("cookies", store=store):
        client = kinescope.http_client(inner=httpx.MockTransport(handler))
        client.get("https://x.test/login")
        client.get("https://x.test/next")
    store.commit()

    assert seen_cookies == [None, f"sid={SECRET}"]  # the jar worked: recording is transparent
    assert SECRET.encode() not in _on_disk(root)  # and the cookie still isn't stored


# --- request bodies that aren't already in memory ----------------------------


def test_streamed_request_body_records_and_replays(tmp_path):
    store = LocalStore(tmp_path / ".kinescope")

    def post(transport: httpx.BaseTransport) -> dict:
        client = httpx.Client(transport=transport)
        return client.post("https://x.test/upload", content=(c for c in [b"ab", b"cd"])).json()

    with kinescope.record("stream-body", store=store) as rec:
        kinescope.patch()
        recorded = post(httpx.MockTransport(_ok))
    assert _stored_input(store, rec.run_id)["body"] == "abcd"

    with kinescope.replay(rec.run_id, store=store) as rep:
        replayed = post(httpx.MockTransport(_forbidden))
    assert replayed == recorded
    assert rep.divergences == []


def test_async_streamed_request_body_records(tmp_path):
    store = LocalStore(tmp_path / ".kinescope")

    async def chunks():
        yield b"ab"
        yield b"cd"

    async def run():
        with kinescope.record("async-stream-body", store=store) as rec:
            kinescope.patch()
            async with httpx.AsyncClient(transport=httpx.MockTransport(_ok)) as client:
                await client.post("https://x.test/upload", content=chunks())
            return rec.run_id

    run_id = asyncio.run(run())
    assert _stored_input(store, run_id)["body"] == "abcd"


def test_multipart_upload_records(tmp_path):
    store = LocalStore(tmp_path / ".kinescope")
    with kinescope.record("multipart", store=store) as rec:
        kinescope.patch()
        client = httpx.Client(transport=httpx.MockTransport(_ok))
        reply = client.post("https://x.test/files", files={"f": ("a.txt", b"hello")})
    assert reply.json()["ok"] is True
    assert len(store.events(rec.run_id)) == 1


# --- one request is one event, however the transports are stacked ------------


class _Through(httpx.BaseTransport):
    """A transport that sends each request on through another httpx client."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        inner = self._client.get(str(request.url))
        return httpx.Response(inner.status_code, content=inner.content)


def test_a_transport_that_uses_another_client_is_recorded_once(tmp_path):
    store = LocalStore(tmp_path / ".kinescope")

    def ask(inner_transport: httpx.BaseTransport) -> list[dict]:
        outer = httpx.Client(transport=_Through(httpx.Client(transport=inner_transport)))
        return [outer.get(f"https://x.test/q{i}").json() for i in range(2)]

    with kinescope.record("nested", store=store) as rec:
        kinescope.patch()
        recorded = ask(httpx.MockTransport(_ok))
    assert len(store.events(rec.run_id)) == 2

    with kinescope.replay(rec.run_id, store=store) as rep:
        replayed = ask(httpx.MockTransport(_forbidden))
    assert replayed == recorded
    assert rep.divergences == []


class _Wrapper(httpx.BaseTransport):
    """A user's own transport wrapper (a retry layer, say) around another transport."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self._inner.handle_request(request)


def test_explicit_client_under_a_user_wrapper_is_recorded_once(tmp_path):
    store = LocalStore(tmp_path / ".kinescope")
    with kinescope.record("wrapped", store=store) as rec:
        kinescope.patch()
        explicit = kinescope.http_client(inner=httpx.MockTransport(_ok))
        client = httpx.Client(transport=_Wrapper(explicit._transport))
        client.get("https://x.test/once")
    assert len(store.events(rec.run_id)) == 1


# --- credentials in places nobody listed -------------------------------------


@pytest.mark.parametrize(
    "header",
    ["Ocp-Apim-Subscription-Key", "X-Auth-Key", "x-functions-key", "DD-APPLICATION-KEY",
     "X-Hub-Signature", "X-Amz-Security-Token"],
)
def test_more_auth_header_names_are_redacted(tmp_path, header):
    root = tmp_path / ".kinescope"
    store = LocalStore(root)
    with kinescope.record("hdr", store=store) as rec:
        client = kinescope.http_client(inner=httpx.MockTransport(_ok))
        client.get("https://x.test/v1/a", headers={header: SECRET})
    store.commit()
    assert SECRET.encode() not in _on_disk(root)
    stored = {k.lower(): v for k, v in _stored_input(store, rec.run_id)["headers"].items()}
    assert stored[header.lower()] == "<redacted>"


@pytest.mark.parametrize(
    "param",
    ["client_secret", "refresh_token", "password", "sig", "X-Amz-Signature", "auth_token",
     "id_token", "signature"],
)
def test_more_credential_query_parameters_are_redacted(tmp_path, param):
    root = tmp_path / ".kinescope"
    store = LocalStore(root)
    with kinescope.record("qp", store=store) as rec:
        client = kinescope.http_client(inner=httpx.MockTransport(_ok))
        client.get(f"https://x.test/v1/a?{param}={SECRET}&page=2")
    store.commit()
    assert SECRET.encode() not in _on_disk(root)
    assert "page=2" in _stored_input(store, rec.run_id)["url"]


def test_password_in_the_url_userinfo_is_not_stored(tmp_path):
    root = tmp_path / ".kinescope"
    store = LocalStore(root)
    with kinescope.record("userinfo", store=store) as rec:
        client = kinescope.http_client(inner=httpx.MockTransport(_ok))
        client.get(f"https://alice:{SECRET}@x.test/v1/a")
    store.commit()
    assert SECRET.encode() not in _on_disk(root)
    assert "x.test/v1/a" in _stored_input(store, rec.run_id)["url"]

    with kinescope.replay(rec.run_id, store=store) as rep:
        client = kinescope.http_client(inner=httpx.MockTransport(_forbidden))
        client.get("https://bob:otherpassword@x.test/v1/a")
    assert rep.divergences == []


# --- capture kinds -----------------------------------------------------------


def test_all_can_be_combined_with_httpx():
    assert sorted(normalize_capture(["httpx", "all"])) == ["clock", "httpx", "rng", "uuid"]
    assert sorted(normalize_capture(["all", "clock"])) == ["clock", "rng", "uuid"]
