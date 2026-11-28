"""patch() against real libraries that build their own clients.

The OpenAI SDK wraps an httpx client of its own. litellm goes further: it sends through an
aiohttp-backed transport inside an httpx.AsyncClient that it builds and caches itself, so
there is no client to hand `kinescope.http_client()` to. Neither test builds a Kinescope
client anywhere.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

import kinescope
from kinescope.store.local import LocalStore

COMPLETION = {
    "id": "chatcmpl-test",
    "object": "chat.completion",
    "created": 1700000000,
    "model": "test/model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "forty-two"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11},
}


def _forbidden(request: httpx.Request) -> httpx.Response:
    raise AssertionError("replay touched the network")


def _on_disk(root) -> bytes:
    out = b""
    for path in root.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            out += gzip.decompress(data) if path.suffix == ".gz" else data
    return out


def test_openai_sdk_client_built_normally(tmp_path):
    openai = pytest.importorskip("openai")
    store = LocalStore(tmp_path / ".kinescope")

    async def ask(transport: httpx.AsyncBaseTransport) -> str:
        client = openai.AsyncOpenAI(
            api_key="sk-test-openai-0123456789",
            base_url="https://api.openai.test/v1",
            http_client=httpx.AsyncClient(transport=transport),  # a plain httpx client
            max_retries=0,
        )
        reply = await client.chat.completions.create(
            model="test/model", messages=[{"role": "user", "content": "6 x 7?"}]
        )
        return reply.choices[0].message.content

    async def do_record():
        with kinescope.record("openai-sdk", store=store) as rec:
            kinescope.patch()
            live = httpx.MockTransport(lambda request: httpx.Response(200, json=COMPLETION))
            return rec.run_id, await ask(live)

    run_id, recorded = asyncio.run(do_record())
    assert recorded == "forty-two"
    assert [e.name for e in store.events(run_id)] == ["/v1/chat/completions"]

    async def do_replay():
        with kinescope.replay(run_id, store=store) as rep:  # no patch(): the run re-applies it
            return await ask(httpx.MockTransport(_forbidden)), list(rep.divergences)

    replayed, divergences = asyncio.run(do_replay())
    assert replayed == recorded
    assert divergences == []
    store.commit()
    assert b"sk-test-openai-0123456789" not in _on_disk(tmp_path / ".kinescope")


class _Stub:
    """An OpenAI-shaped chat endpoint on 127.0.0.1. litellm builds its own client, so there
    is no transport to swap for a mock: it has to reach a real socket."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append({"path": self.path, "body": body})
                payload = json.dumps(COMPLETION).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args) -> None:
                pass

        self._httpd = HTTPServer(("127.0.0.1", 0), Handler)

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> _Stub:
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def test_litellm_acompletion_with_its_own_client(tmp_path):
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")  # no price-list download
    litellm = pytest.importorskip("litellm")
    store = LocalStore(tmp_path / ".kinescope")
    key = "sk-or-test-0123456789abcdef"

    async def ask(base_url: str) -> str:
        reply = await litellm.acompletion(
            model="openrouter/test/model",
            api_base=base_url,
            api_key=key,
            messages=[{"role": "user", "content": "6 x 7?"}],
            num_retries=0,
        )
        return reply.choices[0].message.content

    async def do_record(base_url: str):
        with kinescope.record("litellm", store=store) as rec:
            kinescope.patch()
            return rec.run_id, await ask(base_url)

    with _Stub() as stub:
        base_url = stub.base_url
        run_id, recorded = asyncio.run(do_record(base_url))
        assert len(stub.requests) == 1

    assert recorded == "forty-two"
    events = store.events(run_id)
    assert [e.kind for e in events] == ["llm"]
    assert events[0].name.endswith("/chat/completions")

    async def do_replay():
        with kinescope.replay(run_id, store=store) as rep:  # the stub is gone: offline
            return await ask(base_url), list(rep.divergences)

    replayed, divergences = asyncio.run(do_replay())
    assert replayed == recorded
    assert divergences == []
    store.commit()
    assert key.encode() not in _on_disk(tmp_path / ".kinescope")
