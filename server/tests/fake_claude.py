import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "sk-ant-test-1234"


def say(text):
    return {"type": "text", "text": text}


def call(tool, **given):
    return {"type": "tool_use", "id": f"call_{time.monotonic_ns()}", "name": tool, "input": given}


class FakeClaude:
    """Speaks the part of the Claude API that Shifu uses, and answers from a script."""

    def __init__(self, host="127.0.0.1", port=0):
        self.script = []
        """One list of blocks per request. An int fails with that status, "refusal" refuses."""
        self.requests = []
        self.usage = {}
        """More of what the API says about the tokens, at the end of each answer."""
        self.pause = 0
        """Seconds between the words of an answer."""
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if KEY not in (self.headers["x-api-key"], (self.headers["authorization"] or "")[7:]):
                    return self.reply(401, {"type": "error", "error": {"type": "authentication_error"}})
                model = self.path.split("?")[0].rsplit("/", 1)[1]
                self.reply(200, {"type": "model", "id": model, "display_name": model})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                outer.requests.append(body)
                step = outer.script.pop(0)
                if isinstance(step, int):
                    error = {"type": "invalid_request_error", "message": "no"}
                    return self.reply(step, {"type": "error", "error": error})
                if not body.get("stream"):
                    refused = step == "refusal"
                    message = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"]}
                    message |= {"content": [] if refused else step, "stop_sequence": None}
                    message |= {"stop_reason": "refusal" if refused else "end_turn"}
                    return self.reply(200, message | {"usage": {"input_tokens": 100, "output_tokens": 20}})
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                try:
                    for event in outer.events(step, body["model"]):
                        self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        self._server = ThreadingHTTPServer((host, port), Handler)
        self.address = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()

    def events(self, blocks, model):
        reason = "refusal" if blocks == "refusal" else "end_turn"
        blocks = [] if blocks == "refusal" else blocks
        usage = {"input_tokens": 100, "output_tokens": 1}
        message = {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": []}
        yield {
            "type": "message_start",
            "message": {**message, "stop_reason": None, "stop_sequence": None, "usage": usage},
        }
        for i, block in enumerate(blocks):
            start = {"text": {"text": ""}, "tool_use": {"input": {}}}.get(block["type"], {})
            yield {"type": "content_block_start", "index": i, "content_block": {**block, **start}}
            if block["type"] == "text":
                for word in block["text"].split(" "):
                    time.sleep(self.pause)
                    delta = {"type": "text_delta", "text": word + " "}
                    yield {"type": "content_block_delta", "index": i, "delta": delta}
            if block["type"] == "tool_use":
                reason = "tool_use"
                delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
                yield {"type": "content_block_delta", "index": i, "delta": delta}
            yield {"type": "content_block_stop", "index": i}
        yield {
            "type": "message_delta",
            "delta": {"stop_reason": reason, "stop_sequence": None},
            "usage": {"output_tokens": 20, **self.usage},
        }
        yield {"type": "message_stop"}
