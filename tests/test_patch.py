"""kinescope.patch(): record httpx clients Kinescope didn't build.

Libraries build their own clients (litellm, the OpenAI and Anthropic SDKs) and often cache
them, so a caller can't hand them `kinescope.http_client()`. `patch()` routes every httpx
request in the process through the open session instead.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

import kinescope
from kinescope.intercept.stdlib import normalize_capture
from kinescope.store.local import LocalStore


def _canned(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"path": request.url.path, "q": request.url.query.decode()})


def _forbidden(request: httpx.Request) -> httpx.Response:
    raise AssertionError("replay touched the network")


def _store(tmp_path):
    return LocalStore(tmp_path / ".kinescope")


def test_patch_records_a_client_built_before_the_session(tmp_path):
    store = _store(tmp_path)
    client = httpx.Client(transport=httpx.MockTransport(_canned))  # built first, like a cached SDK

    with kinescope.record("patched", store=store) as rec:
        kinescope.patch()
        recorded = client.get("https://api.example.test/v1/a").json()

    events = store.events(rec.run_id)
    assert [(e.kind, e.name) for e in events] == [("llm", "/v1/a")]

    offline = httpx.Client(transport=httpx.MockTransport(_forbidden))
    with kinescope.replay(rec.run_id, store=store) as rep:
        kinescope.patch()
        replayed = offline.get("https://api.example.test/v1/a").json()

    assert replayed == recorded
    assert rep.divergences == []


def test_patch_records_async_clients(tmp_path):
    store = _store(tmp_path)

    async def call(transport):
        async with httpx.AsyncClient(transport=transport) as client:
            return (await client.get("https://api.example.test/v1/b")).json()

    async def do_record():
        with kinescope.record("patched-async", store=store) as rec:
            kinescope.patch()
            return rec.run_id, await call(httpx.MockTransport(_canned))

    run_id, recorded = asyncio.run(do_record())
    assert len(store.events(run_id)) == 1

    async def do_replay():
        with kinescope.replay(run_id, store=store) as rep:
            kinescope.patch()
            return await call(httpx.MockTransport(_forbidden)), list(rep.divergences)

    replayed, divergences = asyncio.run(do_replay())
    assert replayed == recorded
    assert divergences == []


def test_patch_is_undone_when_the_session_closes(tmp_path):
    store = _store(tmp_path)
    sync_before = httpx.Client._transport_for_url
    async_before = httpx.AsyncClient._transport_for_url
    client = httpx.Client(transport=httpx.MockTransport(_canned))

    with kinescope.record("undo", store=store) as rec:
        kinescope.patch()
        assert httpx.Client._transport_for_url is not sync_before
        client.get("https://api.example.test/v1/in")

    assert httpx.Client._transport_for_url is sync_before
    assert httpx.AsyncClient._transport_for_url is async_before
    client.get("https://api.example.test/v1/after")  # not recorded: the session is closed
    assert [e.name for e in store.events(rec.run_id)] == ["/v1/in"]


def test_patch_is_undone_when_the_block_raises(tmp_path):
    before = httpx.Client._transport_for_url
    store = _store(tmp_path)
    with pytest.raises(ValueError, match="boom"), kinescope.record("raises", store=store):
        kinescope.patch()
        raise ValueError("boom")
    assert httpx.Client._transport_for_url is before


def test_explicit_http_client_is_not_recorded_twice(tmp_path):
    store = _store(tmp_path)
    with kinescope.record("explicit", store=store) as rec:
        kinescope.patch()
        explicit = kinescope.http_client(inner=httpx.MockTransport(_canned))
        explicit.get("https://api.example.test/v1/once")
    assert len(store.events(rec.run_id)) == 1


def test_capture_httpx_reapplies_on_replay(tmp_path):
    """Recorded with capture=["httpx"], a run replays with no Kinescope call in the agent's
    code at all: the capture set stored with the run is re-applied."""
    store = _store(tmp_path)

    def agent(transport):  # knows nothing about Kinescope
        return httpx.Client(transport=transport).get("https://api.example.test/v1/c").json()

    with kinescope.record("capture-kind", store=store, capture=["httpx"]) as rec:
        recorded = agent(httpx.MockTransport(_canned))
    assert store.get_run(rec.run_id).capture == ["httpx"]

    with kinescope.replay(rec.run_id, store=store) as rep:
        replayed = agent(httpx.MockTransport(_forbidden))
    assert replayed == recorded
    assert rep.divergences == []


def test_patch_marks_the_run_so_replay_reapplies_it(tmp_path):
    store = _store(tmp_path)
    with kinescope.record("marks", store=store) as rec:
        kinescope.patch()
    assert "httpx" in store.get_run(rec.run_id).capture


def test_patch_reaches_worker_threads(tmp_path):
    store = _store(tmp_path)
    client = httpx.Client(transport=httpx.MockTransport(_canned))

    with kinescope.record("threads", store=store) as rec:
        kinescope.patch()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda i: client.get(f"https://api.example.test/v1/t?i={i}"), range(8)))

    assert len(store.events(rec.run_id)) == 8


def test_patch_outside_a_session_raises():
    with pytest.raises(RuntimeError, match="inside record"):
        kinescope.patch()


def test_patch_twice_is_a_noop(tmp_path):
    store = _store(tmp_path)
    client = httpx.Client(transport=httpx.MockTransport(_canned))
    with kinescope.record("twice", store=store) as rec:
        kinescope.patch()
        kinescope.patch()
        client.get("https://api.example.test/v1/d")
    assert len(store.events(rec.run_id)) == 1
    assert store.get_run(rec.run_id).capture == ["httpx"]


def test_all_does_not_include_httpx():
    assert "httpx" not in normalize_capture("all")
    assert normalize_capture(["httpx"]) == ["httpx"]
    assert normalize_capture("httpx") == ["httpx"]
