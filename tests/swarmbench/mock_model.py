"""Deterministic local SSE model: no egress, no API key, no provider SDK.

Every SwarmBench scenario speaks to the model the same way a real runner does — one
OpenAI-shaped ``POST /v1/chat/completions`` with ``stream: true`` — except the server is
this module, bound to ``127.0.0.1`` on an ephemeral port, and the answers come from a
pure function of the request (``policy``) rather than a network provider.

Two properties matter and are both asserted by the suite:

* **Determinism** — the same policy + the same request sequence yields byte-identical
  completions. The policy receives the message list and the 1-based turn index; nothing
  samples from a clock or ``random``.
* **Real SSE** — the client parses ``text/event-stream`` frames, assembles streamed tool
  call argument deltas and stops on ``[DONE]``. A change that breaks SSE framing breaks
  the bench, so the transport is not mocked out of existence.

Fault injection is deliberate: ``fault`` values ``"429"`` (rate limit response body) and
``"refused"`` (the socket is closed without a response) model a provider outage the way
the runner sees one — a typed transport failure, not an exception from a helper.
"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable, Mapping

__all__ = ["MockModelServer", "ModelClient", "sse_frames", "parse_sse"]


class _SseHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # Injected by MockModelServer via a per-instance subclass.
    server_version = "swarmbench-mock/1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - http.server API
        return

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        owner: "MockModelServer" = self.server.owner  # type: ignore[attr-defined]
        if owner.path not in (self.path, self.path.split("?", 1)[0]):
            self.send_error(404, "unknown path")
            return
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            self.send_error(400, "invalid json")
            return
        if not payload.get("stream"):
            self.send_error(400, "SwarmBench mock only speaks SSE (stream: true)")
            return
        reply = owner.reply_for(payload)
        fault = str((reply or {}).get("fault") or "")
        if fault == "refused":
            # Abrupt close: what a dropped provider connection looks like to a client.
            owner.note_fault("refused")
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            finally:
                self.connection.close()
            self.close_connection = True
            return
        if fault == "429":
            owner.note_fault("429")
            body = json.dumps(
                {
                    "error": {
                        "type": "rate_limit_error",
                        "code": "rate_limit_exceeded",
                        "message": "mock provider quota exceeded",
                    }
                }
            ).encode("utf-8")
            self.send_response(429)
            self.send_header("content-type", "application/json")
            self.send_header("retry-after", "7")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        frames = list(sse_frames(reply))
        self.send_response(200)
        self.send_header("content-type", "text/event-stream; charset=utf-8")
        self.send_header("cache-control", "no-store")
        self.send_header("connection", "close")
        self.end_headers()
        for frame in frames:
            self.wfile.write(frame)
            self.wfile.flush()
        self.close_connection = True

    def do_GET(self) -> None:  # noqa: N802
        owner: "MockModelServer" = self.server.owner  # type: ignore[attr-defined]
        if self.path.split("?", 1)[0] == "/healthz":
            body = json.dumps({"ok": True, "served": owner.served, "faults": owner.faults}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)


class _NoopCtx:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_exc: Any) -> None:
        return None


def sse_frames(reply: Mapping[str, Any]) -> Iterable[bytes]:
    """Encode one deterministic assistant turn as SSE frames.

    A tool call is streamed in two argument fragments on purpose: the client must
    concatenate deltas, which is the part of SSE handling that silently breaks.
    """
    model = str(reply.get("model") or "swarmbench/mock")
    call_id = str(reply.get("tool_call_id") or "call_mock_1")
    msg_id = f"chatcmpl-{reply.get('seq', 1)}"

    def chunk(delta: Mapping[str, Any], finish: str | None = None) -> bytes:
        body = {
            "id": msg_id,
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [{"index": 0, "delta": dict(delta), "finish_reason": finish}],
        }
        return f"data: {json.dumps(body, sort_keys=True)}\n\n".encode("utf-8")

    yield chunk({"role": "assistant"})
    tool = reply.get("tool")
    if tool:
        name, arguments = tool
        raw_args = json.dumps(arguments, sort_keys=True)
        cut = max(1, len(raw_args) // 2)
        yield chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": raw_args[:cut]},
                    }
                ]
            }
        )
        yield chunk(
            {
                "tool_calls": [
                    {"index": 0, "function": {"arguments": raw_args[cut:]}},
                ]
            }
        )
        yield chunk({}, finish="tool_calls")
    else:
        text = str(reply.get("content") or "")
        for piece in (text[: len(text) // 2], text[len(text) // 2 :]):
            if piece:
                yield chunk({"content": piece})
        yield chunk({}, finish="stop")
    yield b"data: [DONE]\n\n"


def parse_sse(raw: bytes) -> dict[str, Any]:
    """Assemble a completion from raw SSE bytes (``data:`` frames, ``[DONE]`` terminal)."""
    tool_name = ""
    tool_args = ""
    tool_id = ""
    content = ""
    finish = ""
    saw_done = False
    for line in raw.split(b"\n"):
        line = line.strip()
        if not line.startswith(b"data:"):
            continue
        body = line[5:].strip()
        if body == b"[DONE]":
            saw_done = True
            continue
        try:
            event = json.loads(body)
        except ValueError:
            continue
        for choice in event.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                content += str(delta["content"])
            for call in delta.get("tool_calls") or []:
                fn = call.get("function") or {}
                if fn.get("name"):
                    tool_name = str(fn["name"])
                if fn.get("arguments"):
                    tool_args += str(fn["arguments"])
                if call.get("id"):
                    tool_id = str(call["id"])
            if choice.get("finish_reason"):
                finish = str(choice["finish_reason"])
    out: dict[str, Any] = {
        "content": content,
        "finish_reason": finish,
        "saw_done": saw_done,
        "tool_call_id": tool_id,
    }
    if tool_name:
        try:
            out["arguments"] = json.loads(tool_args or "{}")
        except ValueError:
            out["arguments"] = {}
            out["arguments_error"] = tool_args
        out["tool"] = tool_name
    return out


class MockModelServer:
    """A single-threaded-per-request SSE server bound to loopback.

    ``policy(messages, turn_index) -> reply`` where ``reply`` is either
    ``{"tool": (name, args_dict)}``, ``{"content": "..."}`` or ``{"fault": "429"|"refused"}``.
    """

    def __init__(self, policy: Callable[[list[Any], int], Mapping[str, Any]], *, path: str = "/v1/chat/completions"):
        self.policy = policy
        self.path = path
        self.served = 0
        self.faults: dict[str, int] = {}
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.requests: list[dict[str, Any]] = []

    # -- lifecycle ---------------------------------------------------------
    def __enter__(self) -> "MockModelServer":
        return self.start()

    def __exit__(self, *_exc: Any) -> None:
        self.stop()

    def start(self) -> "MockModelServer":
        handler = _SseHandler
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        server.owner = self  # type: ignore[attr-defined]
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server, self._thread = None, None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(timeout=5)

    @property
    def url(self) -> str:
        assert self._server is not None, "server is not running"
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}{self.path}"

    # -- request path ------------------------------------------------------
    def reply_for(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.served += 1
            turn = self.served
            self.requests.append(
                {
                    "turn": turn,
                    "model": payload.get("model"),
                    "messages": len(payload.get("messages") or []),
                }
            )
        reply = dict(self.policy(list(payload.get("messages") or []), turn) or {})
        reply.setdefault("seq", turn)
        return reply

    def note_fault(self, kind: str) -> None:
        with self._lock:
            self.faults[kind] = self.faults.get(kind, 0) + 1


class ModelClient:
    """Minimal streaming client: loopback only, SSE only, no provider SDK."""

    def __init__(self, url: str, *, model: str = "swarmbench/mock", timeout_s: float = 10.0):
        self.url = url
        self.model = model
        self.timeout_s = timeout_s
        self.calls = 0

    def complete(self, messages: list[Mapping[str, Any]], *, tools: list[Mapping[str, Any]] | None = None) -> dict[str, Any]:
        if not self.url.startswith("http://127.0.0.1:"):
            raise AssertionError(f"SwarmBench refuses non-loopback model URLs: {self.url!r}")
        import http.client
        import urllib.parse

        parsed = urllib.parse.urlsplit(self.url)
        body = json.dumps(
            {
                "model": self.model,
                "stream": True,
                "messages": list(messages),
                "tools": list(tools or []),
            }
        ).encode("utf-8")
        conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=self.timeout_s)
        self.calls += 1
        try:
            conn.request(
                "POST",
                parsed.path or "/",
                body=body,
                headers={"content-type": "application/json", "connection": "close"},
            )
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status == 429:
                return {"status": 429, "fault": "429", "retry_after": resp.getheader("retry-after") or ""}
            if resp.status != 200:
                return {"status": resp.status, "fault": "http", "body": raw[:400].decode("utf-8", "replace")}
            out = parse_sse(raw)
            out["status"] = 200
            return out
        except (ConnectionError, OSError) as exc:
            return {"status": 0, "fault": "refused", "error": f"{type(exc).__name__}: {exc}"}
        finally:
            conn.close()
