"""The model layer: any provider through LiteLLM, called from this computer straight to the provider with the person's key.

The rest of AIHawk speaks OpenAI's chat format (messages, tools, images, JSON-schema answers); LiteLLM turns it into each
provider's own (Anthropic, Gemini, Mistral, Ollama, ...). No router or reseller sits between AIHawk and the provider.
LiteLLM's errors are OpenAI's error classes, so a failed call is told the same way whichever provider made it.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Any

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    RateLimitError,
)

from aihawk.config import KEYLESS, Config, ConfigError, billing_page, key_page, key_variable, provider_name, provider_of
from aihawk.runlog import RUN

# A model that hangs would hold a request for ten minutes with the SDKs' own default.
TIMEOUT = 180.0
# LiteLLM asks again by itself after a 429 or a 5xx, honouring Retry-After.
RETRIES = 3

Complete = Callable[..., Awaitable[Any]]


def _litellm_complete() -> Complete:
    # Imported when first needed: LiteLLM takes a second or two to import, and a start with no key needs none of it.
    import litellm

    litellm.suppress_debug_info = True
    litellm.telemetry = False
    return litellm.acompletion


class Gateway:
    """The one way AIHawk calls a model. `complete` is LiteLLM's by default; a test gives its own."""

    def __init__(
        self, config: Config, complete: Complete | None = None, retries: int = RETRIES, timeout: float = TIMEOUT, key: str = ""
    ) -> None:
        self.config = config
        # A key not yet kept, to try it: it stands in for the kept one on every call.
        self.key = key
        self._complete = complete
        self.retries = retries
        self.timeout = timeout

    def options(self, model: str) -> dict[str, Any]:
        """The key and the address for this model's provider, when AIHawk has them; LiteLLM reads the provider's own variable otherwise."""
        provider = provider_of(model)
        options: dict[str, Any] = {}
        if provider not in KEYLESS and (key := self.key or self.config.api_key(provider)):
            options["api_key"] = key
        if base := self.config.api_base.get(provider):
            options["api_base"] = base
        return options

    async def complete(self, **request: Any) -> Any:
        """One chat completion in OpenAI's format, answered in OpenAI's shape whatever the provider."""
        if self._complete is None:
            self._complete = _litellm_complete()
        return await self._complete(
            **request, **self.options(request["model"]), timeout=self.timeout, num_retries=self.retries, drop_params=True
        )


class Mark:
    """The cost and the tokens of the calls made after Spend.mark, by this task and the tasks it starts: an application in one
    window counts its own calls, never those of the windows beside it."""

    def __init__(self) -> None:
        self.cost = 0.0
        self.tokens: dict[str, tuple[int, int]] = {}
        # Of the tokens in, how many were read from the provider's cache, every model together.
        self.cached = 0

    def add(self, model: str, prompt: int, completion: int, cost: float | None, cached: int = 0) -> None:
        taken, given = self.tokens.get(model, (0, 0))
        self.tokens[model] = (taken + prompt, given + completion)
        self.cost += cost or 0.0
        self.cached += cached


# The marks open in this task, each counting every call made in it.
MARKS: ContextVar[tuple[Mark, ...]] = ContextVar("aihawk_marks", default=())


# What the model calls being made are for, and the job they are for: a stage of STAGES and a job's id, or "".
STAGE: ContextVar[tuple[str, str]] = ContextVar("aihawk_stage", default=("other", ""))
STAGES = {"resume": "Reading your CV and planning the search", "scoring": "Scoring jobs", "tailoring": "Tailoring resumes",
          "application": "Filling forms", "outreach": "Drafting recruiter notes", "other": "Other"}


@contextmanager
def staged(stage: str, job_id: str = "") -> Iterator[None]:
    """The model calls made inside are counted under `stage`, and `job_id` when they are for one job."""
    token = STAGE.set((stage, job_id))
    try:
        yield
    finally:
        STAGE.reset(token)


# One call's use, as the ledger keeps it: stage, job id, model, tokens in, of them read from the provider's cache, tokens out,
# and cost in dollars (None when LiteLLM has no price for the model).
Used = tuple[str, str, str, int, int, int, float | None]


class Spend:
    """What the model calls cost, in dollars: each call's tokens at LiteLLM's price for its model, added up. The tokens each
    model took in and gave out are counted too, every call, priced or not. A model LiteLLM does not price, such as one on this
    computer, is counted as a call of unknown cost."""

    def __init__(self) -> None:
        self.total = 0.0
        self.unpriced = 0
        # The tokens each model took in and gave out.
        self.tokens: dict[str, tuple[int, int]] = {}
        # Where each call's use is kept for good, the store's usage table, once a session gives one.
        self.sink: Callable[[Used], None] | None = None

    @staticmethod
    def price(model: str, prompt: int, completion: int, cached: int = 0) -> float | None:
        """What these tokens cost on this model, or None when LiteLLM has no price for it."""
        try:
            import litellm

            entry = litellm.model_cost.get(model) or litellm.model_cost.get(model.split("/", 1)[-1])
            if not entry or "input_cost_per_token" not in entry:
                return None
            fresh = float(entry["input_cost_per_token"])
            cached_price = float(entry.get("cache_read_input_token_cost") or fresh)
            return (prompt - cached) * fresh + cached * cached_price + completion * float(entry.get("output_cost_per_token") or 0.0)
        except Exception:  # noqa: BLE001  A price is a convenience: nothing waits on it.
            return None

    def note(self, model: str, usage: Any) -> float:
        """One call's cost, from its usage, added to the total. Zero, and one more unpriced call, when the price is unknown."""
        if usage is None:
            return 0.0
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion = int(getattr(usage, "completion_tokens", 0) or 0)
        taken, given = self.tokens.get(model, (0, 0))
        self.tokens[model] = (taken + prompt, given + completion)
        details = getattr(usage, "prompt_tokens_details", None)
        cached = int(getattr(details, "cached_tokens", 0) or 0)
        cost = self.price(model, prompt, completion, cached)
        for mark in MARKS.get():
            mark.add(model, prompt, completion, cost, cached)
        if self.sink is not None:
            stage, job_id = STAGE.get()
            with suppress(Exception):  # A ledger that cannot be written never stops the work it counts.
                self.sink((stage, job_id, model, prompt, cached, completion, cost))
        if cost is None:
            self.unpriced += 1
            return 0.0
        self.total += cost
        return cost

    def mark(self) -> Mark:
        """A count of the calls this task makes from now on, to ask later what they came to."""
        mark = Mark()
        MARKS.set((*MARKS.get(), mark))
        return mark

    def since(self, mark: Mark) -> tuple[float, dict[str, tuple[int, int]]]:
        """What this task's calls after `mark` cost, and the tokens each model took in and gave out in them; a model that took
        none is left out. The mark stops counting."""
        MARKS.set(tuple(open_mark for open_mark in MARKS.get() if open_mark is not mark))
        return mark.cost, {model: used for model, used in mark.tokens.items() if used != (0, 0)}


async def chat(client: Gateway, **request: Any) -> Any:
    """One chat completion through the gateway, kept in the log of the application it is for (aihawk.runlog)."""
    run = RUN.get()
    if run is None:
        return await client.complete(**request)
    started = time.monotonic()
    try:
        response = await client.complete(**request)
    except Exception as error:
        run.model_failed(request, error, time.monotonic() - started)
        raise
    run.model(request, response, time.monotonic() - started)
    return response


SPEND = Spend()


def money(cost: float) -> str:
    """A cost as a person says it: under a cent, 4 cents, 1.20 $."""
    if cost < 0.005:
        return "under a cent"
    if cost < 1:
        return f"{cost * 100:.0f} cents"
    return f"{cost:.2f} $"


def refused(error: BaseException) -> bool:
    """Whether the provider refused the key: the one failure that the person must fix before anything can work."""
    return isinstance(error, AuthenticationError)


def not_answering(error: BaseException) -> bool:
    """Whether the service failed to answer, not that it answered no: no connection, too slow, too busy, or broken on its side.
    The same request can work a moment later, so the postings in it are asked about again, not set aside. A 429 that says the
    account's quota is used up is not this: waiting does not mend it."""
    if isinstance(error, RateLimitError):
        return cause(error) != "no_credit"
    if isinstance(error, APIConnectionError):
        return True
    return isinstance(error, APIStatusError) and (error.status_code == 408 or error.status_code >= 500)


def account_problem(error: BaseException) -> bool:
    """Whether the provider refused for what is about the account and not about one posting: no credit left, no right to ask,
    or a model it does not have. Asking again changes nothing, and nothing is set aside for it."""
    return cause(error) != ""


def no_credit(error: BaseException) -> bool:
    """Whether the account has no credit or quota left."""
    return cause(error) == "no_credit"


# A key can be in a message the service sends back; it never reaches the screen.
KEY_SHAPE = re.compile(r"(?:sk|AIza|gsk|xai)[-_A-Za-z0-9]{6,}")
# What LiteLLM adds to an error's text about its retries, which says nothing to the person.
RETRIED = re.compile(r"\s*LiteLLM Retried: \d+ times?\.?", re.IGNORECASE)
# How much of an unexplained refusal a person is shown.
REFUSAL_WORDS = 120
# A code the service sends is sent on only when it looks like one.
CODE_SHAPE = re.compile(r"[A-Za-z0-9_.\-]{1,60}")
# What providers say when the account has no money or quota left: OpenAI's 429 insufficient_quota, Anthropic's 400 "credit
# balance is too low", and plain 402s.
NO_CREDIT_WORDS = re.compile(r"insufficient_quota|credit balance|exceeded your current quota|billing|payment required|insufficient (?:funds|balance)", re.IGNORECASE)


def reply(error: BaseException) -> tuple[str, str]:
    """The code and the message the service gave with a refusal, read from the error's body with care: the body may be the error
    itself or wrapped in an "error" key, or missing, and the message then is the error's own text."""
    body = getattr(error, "body", None)
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body = body["error"]
    given = body if isinstance(body, dict) else {}
    code = given.get("code") or given.get("type")
    message = given.get("message")
    own = str(getattr(error, "message", "") or error)
    return (str(code) if code is not None else ""), (message if isinstance(message, str) else own)


# What `cause` names: every reason that is about the account or the key, so the same for the next request too.
ACCOUNT_CAUSES = frozenset({"no_credit", "no_access", "no_model"})


def cause(error: BaseException) -> str:
    """Why the provider refused for the account, as a short name; empty when the error is not about the account."""
    if not isinstance(error, APIStatusError):
        return ""
    code, message = reply(error)
    if error.status_code == 402 or NO_CREDIT_WORDS.search(f"{code} {message}"):
        return "no_credit"
    if error.status_code == 403 or isinstance(error, AuthenticationError) and error.status_code == 403:
        return "no_access"
    if isinstance(error, NotFoundError) or error.status_code == 404:
        return "no_model"
    return ""


def error_name(error: BaseException) -> str:
    """An error as it is logged: its class, then the status and the service's code when it has them."""
    name = type(error).__name__
    if not isinstance(error, APIStatusError):
        return name
    code, _ = reply(error)
    return " ".join([name, str(error.status_code), *([code] if CODE_SHAPE.fullmatch(code) else [])])


def refusal_in_words(error: BaseException) -> str:
    """The provider's own message for a refusal, without keys and without LiteLLM's note of its retries, cut to a few words."""
    _, message = reply(error)
    message = RETRIED.sub("", KEY_SHAPE.sub("sk-…", message)).strip()
    if message.startswith("Error code:"):
        return ""
    return message if len(message) <= REFUSAL_WORDS else message[: REFUSAL_WORDS - 1].rstrip() + "…"


def known(error: BaseException) -> bool:
    """Whether `explain` has words for this kind of error. One it has none for is unexpected, and goes to the error log."""
    return isinstance(error, APIConnectionError | RateLimitError | InternalServerError | BadRequestError | AuthenticationError) or account_problem(error)


def explain(error: Exception, step: str = "press → to go on.") -> str:
    """What a failed model call says in plain words and what to do about it; `step` is what to press once the account is mended,
    for the place the call failed in. The error's own text stays out but for a refusal nothing else explains, with keys masked."""
    provider = str(getattr(error, "llm_provider", "") or "")
    name = provider_name(provider) if provider else ""
    who = name or "Your AI provider"
    page = key_page(provider)
    where = f" at {page}" if page else ""
    why = cause(error)
    if isinstance(error, AuthenticationError) and why != "no_access":
        variable = f" ({key_variable(provider)})" if provider else ""
        return f"{who} refused the API key{variable}. Check it{where}, then {step}"
    if why == "no_credit":
        top_up = billing_page(provider) or page
        return f"Your {name or 'AI provider'} account has no credit or quota left. Add some{f' at {top_up}' if top_up else ''}, then {step}"
    if why == "no_access":
        said = refusal_in_words(error)
        return f"{who} refused this key for the request{': ' + said.rstrip('.') if said else ''}. Then {step}"
    if why == "no_model":
        return f"{who} does not know this model. Check the model names in aihawk.yaml, then {step}"
    if isinstance(error, APITimeoutError):
        return "The AI service did not answer in time. Try again in a moment."
    if isinstance(error, APIConnectionError):
        return "Cannot reach the AI service. Check your internet connection, or that your local model server is running."
    if isinstance(error, RateLimitError):
        return "The AI service is busy. Wait a minute."
    if isinstance(error, InternalServerError):
        return "The AI service has a problem on its side. Try again in a few minutes."
    if isinstance(error, BadRequestError):
        said = refusal_in_words(error)
        return f"The AI service did not accept the request{': ' + said.rstrip('.') if said else ''}."
    return "Something went wrong. Try again in a moment."


def make_client(config: Config) -> Gateway:
    if provider := config.missing_key():
        raise ConfigError(f"no API key for {provider}: set {key_variable(provider)}" + (f" (create one at {key_page(provider)})" if key_page(provider) else ""))
    return Gateway(config)


def sees_pictures(model: str, setting: bool | None = None) -> bool:
    """Whether `model` is shown pictures of the page: as the setting says, else as LiteLLM knows the model. A model LiteLLM does
    not know, such as most local ones, reads text only: a text-only run works on any model, a picture sent to one that reads none
    does not."""
    if setting is not None:
        return setting
    try:
        import litellm

        return bool(litellm.supports_vision(model))
    except Exception:  # noqa: BLE001  An unknown model is a text-only one.
        return False


# The models whose endpoint refused a JSON schema for the answer (DeepSeek takes only a JSON object): asked for JSON with the schema
# in the instructions from then on, so that each refusal is paid once.
PLAIN_JSON: set[str] = set()
_SCHEMA_REFUSED = re.compile(r"response_format|json_schema|json schema|structured output", re.IGNORECASE)


def _json_instead(error: Exception) -> bool:
    """Whether the endpoint refused the request for the JSON schema it asked the answer to follow."""
    return isinstance(error, BadRequestError) and bool(_SCHEMA_REFUSED.search(f"{error} {refusal_in_words(error)}"))


async def structured(client: Gateway, model: str, system: str, user: str, name: str, schema: dict[str, Any]) -> dict[str, Any]:
    """One answer that follows `schema`. A reply that is not that JSON raises: nothing is guessed from it. A model that wraps the
    JSON in a code fence, as some local ones do, is read without it."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    response = None
    if model not in PLAIN_JSON:
        try:
            response = await chat(
                client, model=model, messages=messages, response_format={"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}}
            )
        except BadRequestError as error:
            if not _json_instead(error):
                raise
            PLAIN_JSON.add(model)
    if response is None:
        told = f"{system}\n\nAnswer with one JSON object, and nothing else, that follows this JSON schema:\n{json.dumps(schema)}"
        response = await chat(client, model=model, messages=[{"role": "system", "content": told}, messages[1]], response_format={"type": "json_object"})
    SPEND.note(model, getattr(response, "usage", None))
    content = response.choices[0].message.content
    if not content:
        raise ValueError(f"the model gave no {name}")
    content = content.strip()
    if content.startswith("```"):
        content = content.strip("`").removeprefix("json").strip()
    return json.loads(content)
