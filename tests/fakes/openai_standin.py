"""A stand-in OpenAI-compatible server for the Local server tests (#363).

A real http.server on 127.0.0.1 in a thread, so the requests go through the
real socket, the real http.send local path and the real address rule. It is
not LM Studio: it answers the way the research found LM Studio, Jan,
llama-server and Ollama's /v1 answer, in one of these modes:

    good            models, schema JSON, tool calls
    no_tools        400 "does not support tools" when tools are sent
    prose           answers in plain text, never JSON
    no_json_object  400 on response_format json_object/json_schema (LM Studio's shape)
    small_context   400 about the context length
    cuts            drops part of a long prompt and answers 200 (Ollama's /v1
                    at 4,096): only usage.prompt_tokens shows it, and the
                    tool list never reaches the model
    full            the prompt fits, the answer doesn't: finish_reason length,
                    nothing written
    half_json       the same, with half a JSON answer written
    wrong_shape     JSON, but not the JSON asked for
    echo_key        400 repeating the Authorization header back
    trickle         one byte of the answer every 0.2 s
    slow            sleeps past a short timeout
    needs_key       401 without the right Bearer
    redirect        302 to somewhere else
    empty           lists no models
    path_names      lists one model, under its file's path (llama-server -m)
    some_bad_names  the usual models and one with spaces in its name

Run by hand, from the repository: python tests/fakes/openai_standin.py 8935 good
"""

from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODELS = ["standin-7b-instruct", "standin-small"]
PATH_NAME = "C:\\models\\qwen2.5-7b-instruct-q4_k_m.gguf"
KEY = "standin-key-1234567890"
CLIP_JSON = {"clips": [{"start": 12.0, "end": 41.0, "score": 82, "title": "The moment it went wrong"}]}


class StandIn:
    def __init__(self, mode: str = "good", port: int = 0, slow_seconds: float = 3.0):
        self.mode = mode
        self.slow_seconds = slow_seconds
        self.requests: list[dict] = []
        self.hung_up = threading.Event()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status: int, body, headers: dict | None = None):
                data = json.dumps(body).encode("utf-8") if not isinstance(body, bytes) else body
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _gate(self) -> bool:
                owner.requests.append({"path": self.path, "method": self.command,
                                       "auth": self.headers.get("Authorization"),
                                       "host": self.headers.get("Host")})
                if owner.mode == "redirect":
                    self._send(302, {}, {"Location": "http://8.8.8.8/v1/models"})
                    return False
                if owner.mode == "needs_key" and self.headers.get("Authorization") != f"Bearer {KEY}":
                    self._send(401, {"error": {"message": "Invalid API key"}})
                    return False
                if owner.mode == "slow":
                    time.sleep(owner.slow_seconds)
                return True

            def do_GET(self):
                if not self._gate():
                    return
                if self.path.rstrip("/") == "/v1/models":
                    models = {"empty": [], "path_names": [PATH_NAME],
                              "some_bad_names": [*MODELS, "Llama 3 (8B)"]}.get(owner.mode, MODELS)
                    self._send(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in models]})
                else:
                    self._send(404, {"error": {"message": "not found"}})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if not self._gate():
                    return
                owner.requests[-1]["body"] = body
                if self.path.rstrip("/") != "/v1/chat/completions":
                    self._send(404, {"error": {"message": "not found"}})
                    return
                if body.get("model") not in MODELS:
                    self._send(404, {"error": {"message": f"model '{body.get('model')}' not found"}})
                    return
                mode = owner.mode
                if mode == "small_context":
                    self._send(400, {"error": {"message": "the request exceeds the available context size, "
                                                          "try increasing the context size (n_ctx)"}})
                    return
                if mode == "echo_key":
                    self._send(400, {"error": {"message": "wrong key " + self.headers.get("Authorization", "")}})
                    return
                if mode == "trickle":
                    self.send_response(200)
                    self.send_header("Content-Length", "100000")
                    self.end_headers()
                    try:
                        for _ in range(100):
                            self.wfile.write(b" ")
                            self.wfile.flush()
                            time.sleep(0.2)
                    except OSError:
                        owner.hung_up.set()
                    return
                if mode in ("full", "half_json"):
                    self._send(200, _answer('{"clips": [{"start": 1' if mode == "half_json" else "",
                                            usage=(3423, 673), finish="length"))
                    return
                if mode == "cuts" and length > 8000:
                    content = ("I do not have a tool called queue_status." if body.get("tools")
                               else json.dumps(CLIP_JSON))
                    self._send(200, _answer(content, usage=(2051, 40)))
                    return
                if body.get("tools"):
                    if mode == "no_tools":
                        self._send(400, {"error": {"message": "this model does not support tools"}})
                        return
                    if mode == "prose":
                        self._send(200, _answer("I would say OK, but I can't call anything."))
                        return
                    call = {"id": "call_1", "type": "function",
                            "function": {"name": body["tools"][0]["function"]["name"], "arguments": "{}"}}
                    self._send(200, _answer(None, [call]))
                    return
                fmt = (body.get("response_format") or {}).get("type")
                if mode == "no_json_object" and fmt in ("json_object", "json_schema"):
                    self._send(400, {"error": {"message": "'response_format.type' must be 'json_schema' or "
                                                          "'text'" if fmt == "json_object" else
                                                          "json_schema is not supported"}})
                    return
                if mode == "prose":
                    self._send(200, _answer("Here are some great moments from the stream, no JSON today."))
                    return
                if mode == "wrong_shape":
                    self._send(200, _answer('{"foo": 1}'))
                    return
                self._send(200, _answer(json.dumps(CLIP_JSON), usage=(length // 4, 60)))

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> StandIn:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _answer(content, tool_calls=None, usage=None, finish="") -> dict:
    message: dict = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    out = {"id": "x", "object": "chat.completion",
           "choices": [{"index": 0, "message": message,
                        "finish_reason": finish or ("tool_calls" if tool_calls else "stop")}]}
    if usage:
        out["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[1], "total_tokens": sum(usage)}
    return out


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8935
    mode = sys.argv[2] if len(sys.argv) > 2 else "good"
    s = StandIn(mode, port)
    print(f"stand-in ({mode}) at {s.address}", flush=True)
    s.server.serve_forever()
