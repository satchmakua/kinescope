"""Secrets never reach the store: not in headers, and not in the URL.

`patch()` records traffic from libraries the caller doesn't control, and some of them put a
key in the query string or in a header with an unusual name. Both are stripped before any
blob is written.
"""

from __future__ import annotations

import gzip
import json

import httpx

import kinescope
from kinescope.store.local import LocalStore

SECRET = "SUPERSECRETVALUE123"


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"ok": True})


def _forbidden(request: httpx.Request) -> httpx.Response:
    raise AssertionError("replay touched the network")


def _everything_on_disk(root) -> bytes:
    out = b""
    for path in root.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            out += gzip.decompress(data) if path.suffix == ".gz" else data
    return out


def _stored_input(store: LocalStore, run_id: str) -> dict:
    event = store.events(run_id)[0]
    return json.loads(store.get_blob(event.input_ref))


def test_key_in_query_string_never_reaches_the_store(tmp_path):
    root = tmp_path / ".kinescope"
    store = LocalStore(root)
    with kinescope.record("query-key", store=store) as rec:
        client = kinescope.http_client(inner=httpx.MockTransport(_ok))
        client.get(f"https://x.test/v1/models/m:gen?key={SECRET}&alt=sse")
    store.commit()

    assert SECRET.encode() not in _everything_on_disk(root)
    url = _stored_input(store, rec.run_id)["url"]
    assert "key=REDACTED" in url
    assert "alt=sse" in url


def test_every_key_like_parameter_is_redacted(tmp_path):
    store = LocalStore(tmp_path / ".kinescope")
    with kinescope.record("params", store=store) as rec:
        client = kinescope.http_client(inner=httpx.MockTransport(_ok))
        client.get(
            "https://x.test/p?api_key=a1&apikey=a2&API-KEY=a3&access_token=a4&token=a5&Key=a6&q=keep"
        )
    url = _stored_input(store, rec.run_id)["url"]
    for leaked in ("a1", "a2", "a3", "a4", "a5", "a6"):
        assert leaked not in url
    assert "q=keep" in url


def test_replay_matches_with_a_different_key(tmp_path):
    """The key is not part of a call's identity, so a recording made with one key replays
    for someone holding another (or none)."""
    store = LocalStore(tmp_path / ".kinescope")
    with kinescope.record("rekey", store=store) as rec:
        client = kinescope.http_client(inner=httpx.MockTransport(_ok))
        recorded = client.get(f"https://x.test/v1/gen?key={SECRET}").json()

    with kinescope.replay(rec.run_id, store=store) as rep:
        client = kinescope.http_client(inner=httpx.MockTransport(_forbidden))
        replayed = client.get("https://x.test/v1/gen?key=OTHERKEY").json()

    assert replayed == recorded
    assert rep.divergences == []


def test_url_without_key_params_is_unchanged(tmp_path):
    """Existing recordings must keep matching: a URL with nothing to redact is stored, and
    hashed, exactly as it was sent."""
    store = LocalStore(tmp_path / ".kinescope")
    sent = "https://x.test/a?b=1&c=two%20words&d=x%2By"
    with kinescope.record("plain", store=store) as rec:
        client = kinescope.http_client(inner=httpx.MockTransport(_ok))
        client.get(sent)
    assert _stored_input(store, rec.run_id)["url"] == sent


def test_unusual_auth_header_names_are_redacted(tmp_path):
    root = tmp_path / ".kinescope"
    store = LocalStore(root)
    headers = {
        "Proxy-Authorization": "Basic " + SECRET,
        "X-OpenRouter-Token": SECRET,
        "X-Client-Secret": SECRET,
        "X-Custom-Api-Key": SECRET,
        "User-Agent": "agent/1.0",
        "anthropic-version": "2023-06-01",
    }
    with kinescope.record("headers", store=store) as rec:
        client = kinescope.http_client(inner=httpx.MockTransport(_ok))
        client.post("https://x.test/v1/messages", headers=headers, json={"q": 1})
    store.commit()

    assert SECRET.encode() not in _everything_on_disk(root)
    stored = {k.lower(): v for k, v in _stored_input(store, rec.run_id)["headers"].items()}
    for name in headers:
        if name not in ("User-Agent", "anthropic-version"):
            assert stored[name.lower()] == "<redacted>"
    assert stored["user-agent"] == "agent/1.0"
    assert stored["anthropic-version"] == "2023-06-01"


def test_response_cookies_are_not_stored(tmp_path):
    root = tmp_path / ".kinescope"
    store = LocalStore(root)

    def with_cookie(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True},
                              headers={"set-cookie": f"sid={SECRET}; Path=/", "x-request-id": "r1"})

    with kinescope.record("cookie", store=store) as rec:
        client = kinescope.http_client(inner=httpx.MockTransport(with_cookie))
        client.get("https://x.test/v1/c")
    store.commit()

    assert SECRET.encode() not in _everything_on_disk(root)
    stored = store.events(rec.run_id)[0].meta["resp_headers"]
    assert stored["x-request-id"] == "r1"  # ordinary response headers are kept for replay
