"""Which LLM the assistant runs on, and how it stays within free-tier limits.

`AGENT_MODEL` picks the provider and model as "provider:model", or a comma-separated list: the
first model answers, the next ones take over when it fails (free models are often "overloaded"
at peak times, and each has its own quota):

| provider | key            | default model           | free tier (checked 2026-12)                          |
|----------|----------------|-------------------------|------------------------------------------------------|
| google   | GEMINI_API_KEY | gemini-3.1-flash-lite   | yes: 15 requests/min, 250k tokens/min, 500 requests/day |
|          |                | gemini-3.5-flash-lite   | yes (default fallback)                                 |
| mistral  | MISTRAL_API_KEY| mistral-small-latest    | no API use in free mode since 2026 (HTTP 402)        |

Free offers change (Mistral's API free tier disappeared), so the provider is configuration, not
code. Every model is wrapped to space its requests (`AGENT_MIN_INTERVAL_S` overrides the
provider's default) and to wait and retry when the provider answers "rate limited", "overloaded"
or "unavailable".
"""

import asyncio
import logging
import threading
import time
from collections.abc import Callable

from pydantic_ai.exceptions import ModelOverloadedError, ModelRateLimitError, ModelUnavailableError
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.wrapper import WrapperModel

from metro_malin.config import optional_env, require_env

logger = logging.getLogger(__name__)

DEFAULT_AGENT_MODEL = "google:gemini-3.1-flash-lite,google:gemini-3.5-flash-lite"
# provider -> (key variable, default model, seconds between requests)
PROVIDERS = {
    "google": ("GEMINI_API_KEY", "gemini-3.1-flash-lite", 4.2),  # 15 requests per minute
    "mistral": ("MISTRAL_API_KEY", "mistral-small-latest", 1.1),  # 1 request per second
}
RATE_LIMIT_RETRIES = 2
RATE_LIMIT_WAIT_S = 20.0
# Answers that mean "try again later": rate limited (429), overloaded or unavailable (503).
RETRYABLE = (ModelRateLimitError, ModelOverloadedError, ModelUnavailableError)


def retryable(exc: BaseException) -> bool:
    """A "try again later" answer, or a fallback group in which every model said so."""
    if isinstance(exc, BaseExceptionGroup):
        return all(retryable(inner) for inner in exc.exceptions)
    return isinstance(exc, RETRYABLE)


class RequestSpacer:
    """Waits so that two model requests are at least `interval` seconds apart.

    Each request reserves the next free slot under a thread lock, then sleeps outside it: API
    requests run in several threads, each with its own event loop, so an asyncio lock would not do.
    """

    def __init__(self, interval: float, clock: Callable[[], float] = time.monotonic):
        self.interval = interval
        self.clock = clock
        self._next = 0.0
        self._lock = threading.Lock()

    def reserve(self) -> float:
        """Seconds to wait before sending."""
        with self._lock:
            now = self.clock()
            slot = max(now, self._next)
            self._next = slot + self.interval
            return slot - now

    async def wait(self) -> None:
        delay = self.reserve()
        if delay > 0:
            await asyncio.sleep(delay)


class SpacedModel(WrapperModel):
    """A model whose requests are spaced out, and retried when the provider says "later"
    (rate limited, overloaded, temporarily unavailable: frequent on free tiers)."""

    def __init__(self, wrapped: Model, spacer: RequestSpacer, retry_wait_s: float = RATE_LIMIT_WAIT_S):
        super().__init__(wrapped)
        self.spacer = spacer
        self.retry_wait_s = retry_wait_s

    async def request(self, messages, model_settings, model_request_parameters):
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            await self.spacer.wait()
            try:
                return await super().request(messages, model_settings, model_request_parameters)
            except Exception as exc:
                if not retryable(exc) or attempt == RATE_LIMIT_RETRIES:
                    raise
                logger.warning("model busy, waiting", extra={"extra": {"error": type(exc).__name__,
                                                                       "seconds": self.retry_wait_s}})
                await asyncio.sleep(self.retry_wait_s)
        raise AssertionError("unreachable")


def agent_model(spec: str | None = None) -> SpacedModel:
    """The configured model(s): "provider:model[,provider:model...]", default `AGENT_MODEL`, then
    Gemini with a fallback. Requests are spaced for the strictest provider of the list."""
    specs = [part.strip() for part in (spec or optional_env("AGENT_MODEL") or DEFAULT_AGENT_MODEL).split(",")]
    built = [_single_model(part) for part in specs if part]
    model = built[0][0] if len(built) == 1 else FallbackModel(built[0][0], *(m for m, _ in built[1:]))
    override = optional_env("AGENT_MIN_INTERVAL_S")
    interval = float(override) if override else max(seconds for _, seconds in built)
    return SpacedModel(model, RequestSpacer(interval))


def _single_model(spec: str) -> tuple[Model, float]:
    provider, _, name = spec.partition(":")
    if provider not in PROVIDERS:
        raise ValueError(f"unknown model provider {provider!r}; expected one of {sorted(PROVIDERS)}")
    key_variable, default_name, interval = PROVIDERS[provider]
    api_key = require_env(key_variable)
    name = name or default_name
    if provider == "google":
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google import GoogleProvider

        model: Model = GoogleModel(name, provider=GoogleProvider(api_key=api_key))
    else:
        from pydantic_ai.models.mistral import MistralModel
        from pydantic_ai.providers.mistral import MistralProvider

        model = MistralModel(name, provider=MistralProvider(api_key=api_key))
    return model, interval
