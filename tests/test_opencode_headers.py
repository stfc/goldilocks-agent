"""Wire-level check that OpenCode Go requests carry `x-opencode-session` and a
goldilocks-agent `User-Agent`, exercised through the real `resolve_model` ->
`litellm.acompletion` path against a local stdlib HTTP stub.

The production host check only matches opencode.ai hosts, so the test swaps
`_is_opencode_host` for a predicate that accepts the stub's 127.0.0.1 address.
Nothing else in the path is patched.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import litellm
import pytest

from goldilocks_agent.graph import resolve_model

THREAD_ID = "thread-0123-abcd"

_CHUNKS = [
    {"delta": {"role": "assistant", "content": "hel"}, "finish_reason": None},
    {"delta": {"content": "lo"}, "finish_reason": None},
    {"delta": {}, "finish_reason": "stop"},
]


class _Stub(BaseHTTPRequestHandler):
    recorded: ClassVar[list[dict]] = []

    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).recorded.append(
            {
                "path": self.path,
                "session": self.headers.get("x-opencode-session"),
                "user_agent": self.headers.get("User-Agent"),
                "stream": body.get("stream", False),
            }
        )
        if body.get("stream"):
            payload = (
                b"".join(
                    b"data: "
                    + json.dumps(
                        {
                            "id": "cmpl-1",
                            "object": "chat.completion.chunk",
                            "created": 0,
                            "model": body["model"],
                            "choices": [{"index": 0, **chunk}],
                        }
                    ).encode()
                    + b"\n\n"
                    for chunk in _CHUNKS
                )
                + b"data: [DONE]\n\n"
            )
            content_type = "text/event-stream"
        else:
            payload = json.dumps(
                {
                    "id": "cmpl-1",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body["model"],
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "hello"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                    },
                }
            ).encode()
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def stub_base_url():
    _Stub.recorded = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def hosted_vllm_env(monkeypatch, stub_base_url):
    monkeypatch.setenv("GOLDILOCKS_AGENT_MODEL", "hosted_vllm/glm-5.3")
    monkeypatch.setenv("VLLM_API_BASE", stub_base_url)
    monkeypatch.setenv("HOSTED_VLLM_API_KEY", "stub-key")
    monkeypatch.setattr(
        "goldilocks_agent.graph._is_opencode_host",
        lambda api_base: api_base.startswith("http://127.0.0.1:"),
    )
    return stub_base_url


async def _complete(model: str, extra: dict, stream: bool) -> str:
    response = await litellm.acompletion(
        model=model,
        messages=[{"role": "user", "content": "hi"}],
        stream=stream,
        **extra,
    )
    if not stream:
        return response.choices[0].message.content
    text = ""
    async for chunk in response:
        text += chunk.choices[0].delta.content or ""
    return text


@pytest.mark.parametrize("stream", [True, False])
def test_opencode_endpoint_receives_session_and_user_agent(
    hosted_vllm_env, stream
) -> None:
    model, extra = resolve_model("anything", thread_id=THREAD_ID)
    assert "extra_headers" in extra

    text = asyncio.run(_complete(model, extra, stream))
    assert text == "hello"

    (request,) = _Stub.recorded
    assert request["path"] == "/v1/chat/completions"
    assert request["stream"] is stream
    assert request["session"] == THREAD_ID
    assert request["user_agent"].startswith("goldilocks-agent/")


def test_non_opencode_endpoint_gets_no_session_header(
    monkeypatch, hosted_vllm_env
) -> None:
    monkeypatch.setattr(
        "goldilocks_agent.graph._is_opencode_host", lambda api_base: False
    )
    model, extra = resolve_model("anything", thread_id=THREAD_ID)
    assert "extra_headers" not in extra

    asyncio.run(_complete(model, extra, stream=True))

    (request,) = _Stub.recorded
    assert request["session"] is None
    assert not (request["user_agent"] or "").startswith("goldilocks-agent/")
