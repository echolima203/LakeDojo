"""One question to one of the models that ai_query can use."""

import logging
from dataclasses import dataclass

import anthropic
import httpx2

from . import claude, costs, other_models
from .claude import ShifuError
from .costs import Used
from .other_models import Failed, Service

log = logging.getLogger("lakedojo")

MAX_TOKENS = 8_000


@dataclass
class AiModel:
    id: int
    service: str
    model: str
    address: str | None
    key: str | None

    @property
    def sent_to(self) -> str:
        return sent_to(self.service, self.address)

    @property
    def price(self) -> float:
        """US dollars for reading one token. Zero when it is not known."""
        prices = costs.PRICES.get(self.model) if self.service == "claude" else None
        return float(prices[0]) / 1_000_000 if prices else 0.0


def sent_to(service: str, address: str | None) -> str:
    return "Anthropic" if service == "claude" else (address or "//").split("/")[2]


def ask(model: AiModel, prompt: str) -> tuple[str | None, list[Used]]:
    service = Service(model.address, model.model, model.key, False)
    body = {"model": model.model, "messages": [{"role": "user", "content": prompt}]}
    with service.open() as client:
        reply = client.post("chat/completions", json=body)
    other_models._raise_for(reply)
    try:
        found = reply.json()
        choice = found["choices"][0]
        thoughts = other_models.Thoughts()
        text = (thoughts.answer_in(choice["message"].get("content") or "") + thoughts.rest()).strip()
        used = [other_models._used(service, found.get("usage") or {})]
    except (ValueError, LookupError, TypeError, AttributeError):
        raise ShifuError(f"{service.host} answers, but not as expected.") from None
    if choice.get("finish_reason") == "content_filter" or choice["message"].get("refusal"):
        return None, used
    if not text and choice.get("finish_reason") == "length":
        raise ShifuError(other_models.TOO_LONG_THOUGHTS)
    return text, used


def ask_claude(model: AiModel, prompt: str) -> tuple[str | None, list[Used]]:
    client = anthropic.Anthropic(api_key=model.key, timeout=300, max_retries=0)
    extra = {}
    if model.model in claude.WITH_FALLBACK:
        extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    try:
        with client:
            message = client.beta.messages.create(
                model=model.model,
                max_tokens=MAX_TOKENS,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": "low"},
                **extra,
            )
    except anthropic.APIStatusError as error:
        wait = error.response.headers.get("retry-after", "")
        status = 429 if isinstance(error, anthropic.RateLimitError) else error.status_code
        raise Failed(status, str(error), float(wait) if wait.isdecimal() else None) from error
    except anthropic.APIError as error:
        raise ShifuError(claude._explain(error)) from error
    used = claude._used(message)
    if message.stop_reason == "refusal":
        return None, used
    text = "".join(block.text for block in message.content if block.type == "text").strip()
    if not text and message.stop_reason == "max_tokens":
        raise ShifuError(other_models.TOO_LONG_THOUGHTS)
    return text, used


def explain(model: AiModel, error: Exception) -> str:
    log.warning("%s failed: %s", model.sent_to, error)
    status, text = getattr(error, "status", 0), str(error).lower()
    if any(words in text for words in ("context length", "context_length", "too long", "maximum context")):
        return "One question is too long for this model."
    if status in (401, 403):
        return f"{model.sent_to} does not accept the key. An admin can change it on the page “AI models”."
    if "credit balance" in text or status == 402:
        return f"The account at {model.sent_to} has no credit left."
    if status == 429:
        return (
            f"{model.sent_to} allows no more questions right now. The answers so far are kept for an hour, "
            "so you can run this again later to go on."
        )
    if model.service == "claude":
        if status >= 500:
            return "Claude is not available right now. Run this again in a minute to go on."
        return "The Claude API refused this request. The server's log has the details."
    service = Service(model.address, model.model, None, False)
    return other_models._explain(service, error)


def check(model: AiModel) -> None:
    """One small question, to see that the model answers."""
    try:
        ask(model, "Answer with the word hello.")
    except Failed as error:
        said = f' It says: "{str(error)[:300]}"' if str(error) else ""
        raise ShifuError(explain(model, error) + said) from None
    except httpx2.HTTPError as error:
        raise ShifuError(explain(model, error)) from None
