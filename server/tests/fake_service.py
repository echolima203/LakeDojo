import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .fake_claude import FakeClaude

PONG = [{"type": "tool_use", "id": "ping:0", "name": "ping", "input": {"text": "hello"}}]


class FakeService:
    """Speaks OpenAI's chat completions, and answers from a script of blocks as FakeClaude does."""

    def __init__(self, key="other-key"):
        self.key, self.script, self.requests = key, [], []
        self.pong = PONG
        """What it answers to the check when the settings are saved. An int fails with that status."""
        self.cut = False
        """Stops halfway, without saying that it is finished."""
        self.reason = None
        """Why it says that it stopped, if not the normal reason."""
        self.headers = {}
        """What it adds when it fails."""
        self.think = None
        """Answers a question of ai_query with a text. An int fails with that status."""
        self.asked = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if outer.key and self.headers["authorization"] != f"Bearer {outer.key}":
                    return self.reply(401, {"error": {"message": "wrong key"}})
                if self.path != "/v1/chat/completions":
                    return self.reply(404, {"error": {"message": "page not found"}})
                if "tools" not in body and outer.think:
                    prompt = body["messages"][0]["content"]
                    outer.asked.append(prompt)
                    said = outer.think(prompt)
                    if isinstance(said, int):
                        return self.reply(said, {"error": {"message": "slow down"}})
                    choice = {"message": {"role": "assistant", "content": said}, "finish_reason": "stop"}
                    usage = {"prompt_tokens": 10, "completion_tokens": 2}
                    return self.reply(200, {"choices": [choice], "usage": usage})
                stream = body.get("stream")
                if stream:
                    outer.requests.append(body)
                blocks = outer.script.pop(0) if stream else outer.pong
                if isinstance(blocks, int):
                    return self.reply(blocks, {"error": {"message": "this model does not support tools"}})
                if not stream:
                    calls = [outer.call(i, block) for i, block in enumerate(blocks) if "name" in block]
                    message = {"role": "assistant", "content": "", "tool_calls": calls}
                    return self.reply(200, {"choices": [{"message": message, "finish_reason": "stop"}]})
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                for event in outer.events(blocks):
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                if not outer.cut:
                    self.wfile.write(b"data: [DONE]\n\n")

            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                for name, value in outer.headers.items():
                    self.send_header(name, value)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self._server.server_port}/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    close = FakeClaude.close

    def call(self, index, block):
        given = block["input"]
        arguments = given if isinstance(given, str) else json.dumps(given)
        function = {"name": block["name"], "arguments": arguments}
        return {"index": index, "id": block["id"], "type": "function", "function": function}

    def events(self, blocks):
        def delta(**change):
            return {"choices": [{"index": 0, "delta": change, "finish_reason": None}]}

        calls = 0
        for block in blocks:
            if block["type"] == "thinking":
                for word in block["thinking"].split(" "):
                    yield {"choices": [{"index": 0, "delta": {"content": None, "reasoning_content": word}}]}
                continue
            if block["type"] == "text":
                for word in block["text"].split(" "):
                    yield delta(content=word + " ")
                continue
            call = self.call(calls, block)
            arguments = call["function"].pop("arguments")
            half = len(arguments) // 2
            yield delta(tool_calls=[call])
            for piece in (arguments[:half], arguments[half:]):
                yield delta(tool_calls=[{"index": calls, "function": {"arguments": piece}}])
            calls += 1
        if self.cut:
            return
        reason = self.reason or ("tool_calls" if calls else "stop")
        yield {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}
        cached = {"cached_tokens": 40}
        yield {
            "choices": [],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": cached},
        }
