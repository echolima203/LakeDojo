"""Shifu's conversation with another model than Claude, over the protocol of OpenAI's chat completions.

Many services speak it, and so do programs that run a model on your own computer, such as Ollama.
A chat is always remembered in the form that the Claude API uses, and translated here. So a chat
can go on after an admin chose another model.
"""

import hashlib
import json
import logging
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import httpx2

from .claude import MAX_STEPS, TOOLS, Exchange, NotReadable, ShifuError, shorter
from .costs import Used

log = logging.getLogger("lakedojo")

# A model on someone's own computer can need minutes to load, and to read a long question.
SLOW = httpx2.Timeout(20, read=600)
WAITS = (5, 20)
"""Seconds before trying again at a service that is busy, or that allows only so many requests a minute."""
MAX_WAIT = 60


@dataclass
class Service:
    address: str
    model: str
    key: str | None
    images: bool

    @property
    def host(self) -> str:
        return self.address.split("/")[2]

    def open(self) -> httpx2.Client:
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        return httpx2.Client(base_url=self.address.rstrip("/") + "/", headers=headers, timeout=SLOW)


class Failed(Exception):
    def __init__(self, status: int, message: str, wait: float | None = None) -> None:
        super().__init__(message)
        self.status, self.wait = status, wait
        """`wait`: the seconds after which the service wants to be asked again."""


class Thoughts:
    """Leaves out what a model thinks, when a service puts it in the answer between <think> tags.

    Most services send thoughts apart, in fields such as reasoning_content that nothing here reads.
    """

    START, END = "<think>", "</think>"

    def __init__(self) -> None:
        self.held, self.state = "", "start"

    def answer_in(self, piece: str) -> str:
        self.held += piece
        if self.state == "start":
            begin = self.held.lstrip()
            if begin.startswith(self.START):
                self.state = "thinking"
            elif self.START.startswith(begin):
                return ""  # It can still become the tag.
            else:
                self.state = "answer"
        if self.state == "thinking":
            if self.END not in self.held:
                return ""
            self.held, self.state = self.held.partition(self.END)[2], "gap"
        if self.state == "gap":
            self.held = self.held.lstrip()
            if self.held:
                self.state = "answer"
        return self.rest()

    def rest(self) -> str:
        """At the end: what was held back and is no thought."""
        if self.state == "thinking":
            return ""
        held, self.held = self.held, ""
        return held


def _as_function(tool: dict) -> dict:
    return {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool["description"],
            "parameters": tool["input_schema"],
        },
    }


TOO_LONG_THOUGHTS = (
    "The model used all the room for its answer to think. Ask for a smaller part, or choose a model "
    "that thinks less."
)


def check(service: Service) -> None:
    """Asks for one small thing, to see that the model answers and can use tools."""
    ping = {
        "name": "ping",
        "description": "Shows that you can use tools.",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    }
    body = {
        "model": service.model,
        "messages": [{"role": "user", "content": "Call the tool ping with the text hello. Do nothing else."}],
        "tools": [_as_function(ping)],
    }
    no_tools = "Shifu needs a model that can use tools, to look at your tables. This one doesn't."
    try:
        with service.open() as client:
            reply = client.post("chat/completions", json=body)
            _raise_for(reply)
            choice = reply.json()["choices"][0]
            found = choice["message"].get("tool_calls")
    except Failed as error:
        if error.status in (400, 422) and "tool" in str(error).lower():
            raise ShifuError(no_tools) from None
        detail = f' It says: "{str(error)[:300]}"' if str(error) else ""
        raise ShifuError(_explain(service, error) + detail) from None
    except httpx2.HTTPError as error:
        raise ShifuError(_explain(service, error)) from None
    except (ValueError, LookupError, TypeError, AttributeError, httpx2.InvalidURL):
        raise ShifuError(
            f"{service.host} answers, but not as expected. The address often ends with /v1."
        ) from None
    if not found and choice.get("finish_reason") == "length":
        raise ShifuError(TOO_LONG_THOUGHTS)
    if not found:
        raise ShifuError(no_tools)


def answer(
    service: Service,
    exchange: Exchange,
    use_tool: Callable[[str, dict], tuple[str, bool]],
    stopped: Callable[[], bool],
    taught: str = "",
    without: Callable[[], frozenset[str]] = frozenset,
) -> Iterator[str]:
    """The same as `answer` in claude.py, but `without` tools that have no use for this question. A skill
    that it reads can ask for one of them, so this is looked at before each step."""
    schemas = {tool["name"]: tool["input_schema"] for tool in TOOLS}
    with service.open() as client:
        for _ in range(MAX_STEPS):
            rules, fitting = shorter(without())
            system = {"role": "system", "content": "\n\n".join(text for text in (rules, taught) if text)}
            tools = [_as_function(tool) for tool in fitting]
            messages = [system, *translate(exchange.messages + exchange.new, service.images)]
            has_images = any(isinstance(message.get("content"), list) for message in messages)
            text, calls, reason, thoughts = "", [], None, Thoughts()
            try:
                body = {"model": service.model, "messages": messages, "tools": tools}
                for event in _patient_stream(client, body, stopped):
                    if stopped():
                        return
                    if used := event.get("usage"):
                        exchange.usage.append(_used(service, used))
                    for choice in event.get("choices") or []:
                        reason = choice.get("finish_reason") or reason
                        delta = choice.get("delta") or {}
                        if piece := thoughts.answer_in(delta.get("content") or ""):
                            text += piece
                            yield piece
                        if delta.get("refusal"):
                            reason = "content_filter"
                        for part in delta.get("tool_calls") or []:
                            _add_part(calls, part)
            except (Failed, httpx2.HTTPError) as error:
                log.warning("%s failed: %s", service.host, error)
                if has_images and isinstance(error, Failed) and error.status in (400, 413, 415, 422):
                    raise NotReadable("The model can't read one of the pictures in this chat.") from None
                raise ShifuError(_explain(service, error)) from None
            if stopped():
                return
            if piece := thoughts.rest():
                text += piece
                yield piece
            if reason == "content_filter":
                raise ShifuError("The model declined to answer this. Try asking it in another way.")
            if reason == "length":
                raise ShifuError(
                    "The answer became too long for this model. Ask for a smaller part."
                    if text or calls
                    else TOO_LONG_THOUGHTS
                )
            blocks = [{"type": "text", "text": text}] if text.strip() else []
            given = [_read(call, schemas) for call in calls]
            blocks += [block for block, _ in given]
            if not blocks:
                raise ShifuError("The model gave an empty answer. Try again, or ask it in another way.")
            exchange.new.append({"role": "assistant", "content": blocks})
            if not calls:
                return
            if text:
                yield "\n\n"
            results = []
            for block, problem in given:
                if stopped():
                    return
                content, worked = (problem, False) if problem else use_tool(block["name"], block["input"])
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block["id"],
                        "content": content,
                        "is_error": not worked,
                    }
                )
            exchange.new.append({"role": "user", "content": results})
    raise ShifuError("This took too many steps. Ask about a smaller part, or choose the tables yourself.")


def _patient_stream(client: httpx2.Client, body: dict, stopped: Callable[[], bool]) -> Iterator[dict]:
    for wait in (*WAITS, None):
        try:
            yield from _stream(client, body)
            return
        except Failed as error:
            # Both come before the first word of an answer.
            if error.status not in (202, 429) or wait is None or (error.wait or 0) > MAX_WAIT:
                raise
            until = time.monotonic() + max(wait, error.wait or 0)
        while time.monotonic() < until:
            if stopped():
                return
            time.sleep(0.2)


def _stream(client: httpx2.Client, body: dict) -> Iterator[dict]:
    body |= {"stream": True, "stream_options": {"include_usage": True}}
    finished = False
    with client.stream("POST", "chat/completions", json=body) as reply:
        if reply.status_code != 200:
            reply.read()
        _raise_for(reply)
        for line in reply.iter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            try:
                event = json.loads(data)
            except ValueError:
                raise Failed(502, "This is not JSON") from None
            if not isinstance(event, dict):
                raise Failed(502, "This is not an event")
            if event.get("error"):
                raise Failed(500, str(event["error"]))
            finished = finished or any(c.get("finish_reason") for c in event.get("choices") or [])
            yield event
    if not finished:
        raise Failed(502, "The answer was cut off")


def _raise_for(reply: httpx2.Response) -> None:
    if reply.status_code == 200:
        return
    try:
        error = reply.json()
        error = error.get("error", error)
        message = error.get("message", "") if isinstance(error, dict) else error
    except (ValueError, AttributeError):
        message = ""
    wait = reply.headers.get("retry-after", "")
    raise Failed(reply.status_code, str(message), float(wait) if wait.isdecimal() else None)


def _add_part(calls: list[dict], part: dict) -> None:
    """A call arrives in pieces. Services differ in how they say which call a piece belongs to."""
    index, name = part.get("index"), part.get("id")
    call = next((c for c in reversed(calls) if c["index"] == index), None)
    if call is None or (name and call["given_id"] and name != call["given_id"]):
        # Our own id, because not every service accepts the ids of another one.
        call = {"index": index, "given_id": name, "id": uuid.uuid4().hex[:9], "name": "", "arguments": ""}
        calls.append(call)
    function = part.get("function") or {}
    call["name"] = call["name"] or function.get("name") or ""
    call["arguments"] += function.get("arguments") or ""
    if part.get("extra_content"):
        # Google wants this back with the next request.
        call["extra_content"] = part["extra_content"]


def _read(call: dict, schemas: dict) -> tuple[dict, str | None]:
    """The call as Claude would have made it, and what is wrong with it."""
    block = {"type": "tool_use", "id": call["id"], "name": call["name"], "input": {}}
    if "extra_content" in call:
        block["extra_content"] = call["extra_content"]
    if call["name"] not in schemas:
        # The name has to be one that can be repeated in the next request.
        return block | {"name": "describe_tables"}, f"There is no tool called {call['name'][:100]}."
    try:
        given = json.loads(call["arguments"] or "{}")
    except ValueError:
        return block, "The arguments are not valid JSON. Try again."
    if problem := mismatch(given, schemas[call["name"]]):
        return block | {"input": given if isinstance(given, dict) else {}}, f"{problem} Try again."
    return block | {"input": given}, None


def mismatch(value, schema: dict, where: str = "the arguments") -> str | None:
    """Claude keeps to the schemas by itself. For other models this checks the part that we use."""
    types = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
    kind = schema["type"]
    if not isinstance(value, types[kind]) or (isinstance(value, bool) and kind != "boolean"):
        return f"{where} must be of type {kind}."
    if "enum" in schema and value not in schema["enum"]:
        return f"{where} must be one of {', '.join(schema['enum'])}."
    if kind == "array":
        problems = (mismatch(part, schema["items"], f"{where}[{i}]") for i, part in enumerate(value))
        return next((problem for problem in problems if problem), None)
    if kind == "object":
        for name, inner in schema["properties"].items():
            if name not in value and name not in schema["required"]:
                continue
            if name not in value:
                return f"{name} is missing in {where}."
            if problem := mismatch(value[name], inner, name):
                return problem
    return None


def translate(messages: list[dict], images: bool) -> list[dict]:
    """From the form of the Claude API to that of OpenAI."""
    result = []
    for message in messages:
        content = message["content"]
        if isinstance(content, str):
            result.append({"role": message["role"], "content": content})
            continue
        results = [part for part in content if part["type"] == "tool_result"]
        result += [
            {"role": "tool", "tool_call_id": _short(part["tool_use_id"]), "content": part["content"]}
            for part in results
        ]
        calls = [part for part in content if part["type"] == "tool_use"]
        parts = [
            translated
            for part in content
            if (translated := _translate_part(part, images))  # nothing for thoughts and calls
        ]
        if results and not parts:
            continue
        if all(part["type"] == "text" for part in parts):
            # Not every service takes a list when there is only text.
            parts = "\n\n".join(part["text"] for part in parts)
        made = {"role": message["role"], "content": parts or (None if calls else "")}
        if calls:
            made["tool_calls"] = [
                {
                    "id": _short(call["id"]),
                    "type": "function",
                    "function": {"name": call["name"], "arguments": json.dumps(call["input"])},
                }
                | ({"extra_content": call["extra_content"]} if "extra_content" in call else {})
                for call in calls
            ]
        result.append(made)
    return result


def _short(name: str) -> str:
    """Mistral only takes ids of nine letters and digits."""
    return hashlib.sha256(name.encode()).hexdigest()[:9]


def _translate_part(part: dict, images: bool) -> dict | None:
    if part["type"] == "text":
        return {"type": "text", "text": part["text"]}
    if part["type"] == "image":
        if not images:
            return {"type": "text", "text": "(There was a picture here. You can't see pictures.)"}
        source = part["source"]
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{source['media_type']};base64,{source['data']}"},
        }
    if part["type"] == "document":
        title = part["title"]
        if part["source"]["type"] == "text":
            return {"type": "text", "text": f'<file name="{title}">\n{part["source"]["data"]}\n</file>'}
        return {"type": "text", "text": f"(The PDF file {title} was here. You can't read PDF files.)"}
    return None


def _used(service: Service, usage: dict) -> Used:
    read, cached = usage.get("prompt_tokens") or 0, 0
    if details := usage.get("prompt_tokens_details"):
        cached = min(read, details.get("cached_tokens") or 0)
    return Used(service.model, read - cached, cached, 0, usage.get("completion_tokens") or 0, priced=False)


def _explain(service: Service, error: Exception) -> str:
    if not isinstance(error, Failed):
        if isinstance(error, httpx2.ReadTimeout):
            return f"{service.host} took too long to answer."
        return f"LakeDojo can't reach {service.host}. Check the address, and that the service is running."
    text = str(error).lower()
    if any(words in text for words in ("context length", "context_length", "too long", "maximum context")):
        return "This chat has become too long for this model. Start a new one."
    match error.status:
        case 401 | 403:
            return f"{service.host} does not accept the key. An admin can change it in Shifu's settings."
        case 404 | 405:
            return f"{service.host} doesn't know the model {service.model}, or the address is not complete."
        case 402:
            return f"The account at {service.host} has no credit left."
        case 429:
            return (
                f"{service.host} allows no more questions right now. Free accounts often have a limit "
                "for each minute and each day. Try again in a minute."
            )
        case 202:
            return f"{service.host} is busy. Try again in a minute."
        case code if code >= 500:
            return f"{service.host} is not available right now. Try again in a minute."
    return f"{service.host} refused this request. The server's log has the details."
