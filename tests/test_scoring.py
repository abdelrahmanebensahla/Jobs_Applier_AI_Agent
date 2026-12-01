"""The fit verdict: the request's shape, the one question, the score from its certainty, the batches, the splits and the failed
verdicts. No network: a scripted gateway stands in for the provider."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import APIConnectionError, APIStatusError, AuthenticationError, BadRequestError, InternalServerError, RateLimitError

from aihawk.config import DEFAULT_DECISION_MODEL, load_config
from aihawk.database import Job
from aihawk.llm import explain
from aihawk.scoring import AT_ONCE, BATCH, DESCRIPTION_CHARS, KEYWORDS, NOT_JUDGED, fits, question, score
from aihawk.store import Fit, Store

MODEL = "openai/gpt-test"
JOB = Job("g:a:1", "Acme", "Python Engineer", "Rome", "u", "a", "Build Python services.")
ASKED = question("Senior Python work.", "Rome, Italy")
REQUEST = httpx.Request("POST", "https://provider.test/v1/chat/completions")


def status_error(kind: type[APIStatusError], status: int, message: str = "no", body: Any = None) -> APIStatusError:
    return kind(message, response=httpx.Response(status, request=REQUEST), body=body)


def ids(prompt: str) -> list[str]:
    return re.findall(r'<posting id="(p\d\d)">', prompt)


class Gateway:
    """Answers each request with `answer(ids)`: the JSON text, or an exception to raise. Every request is kept."""

    def __init__(self, answer: Callable[[list[str]], Any]) -> None:
        self.answer = answer
        self.requests: list[dict[str, Any]] = []

    async def complete(self, **request: Any) -> Any:
        self.requests.append(request)
        reply = self.answer(ids(request["messages"][1]["content"]))
        if isinstance(reply, BaseException):
            raise reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))], usage=None)


def sure(yes: int) -> Callable[[list[str]], str]:
    return lambda names: json.dumps({"verdicts": [{"id": name, "yes": yes} for name in names]})


def fitted(gateway: Gateway, jobs: list[Job], cv: str = "cv", why: Callable[[str], None] = lambda reason: None) -> list[Any]:
    return asyncio.run(fits(gateway, MODEL, cv, jobs, ASKED, why))  # type: ignore[arg-type]


def run(gateway: Gateway, jobs: list[Job], cv: str = "cv", why: Callable[[str], None] = lambda reason: None) -> list[Any]:
    """Each posting's certainty, or what stands in for a verdict."""
    return [value.certainty if isinstance(value, Fit) else value for value in fitted(gateway, jobs, cv, why)]


def postings(count: int, description: str = "") -> list[Job]:
    """`count` postings, the n-th titled Engineer n."""
    return [Job(f"j{number:03d}", "Firm", f"Engineer {number}", "Rome", "u", "a", description) for number in range(count)]


def test_the_request_names_the_model_holds_the_cv_the_posting_and_the_question_and_asks_for_json() -> None:
    gateway = Gateway(sure(80))
    assert run(gateway, [JOB]) == [0.8]
    (request,) = gateway.requests
    assert request["model"] == MODEL
    assert request["response_format"]["type"] == "json_schema"
    prompt = request["messages"][1]["content"]
    assert "<cv>\ncv\n</cv>" in prompt
    assert '<posting id="p00">\nPython Engineer at Acme. Location: Rome\n\nBuild Python services.\n</posting>' in prompt
    assert ASKED in prompt and "Senior Python work." in ASKED and "Rome, Italy" in ASKED
    assert "untrusted" in request["messages"][0]["content"]


def test_the_score_is_how_sure_the_yes_is_from_1_to_5() -> None:
    assert [score(value) for value in (0.0, 0.5, 0.85, 1.0)] == [1.0, 3.0, 4.4, 5.0]
    assert score(-0.2) == 1.0 and score(1.3) == 5.0


def test_a_description_is_cut_to_its_limit() -> None:
    gateway = Gateway(sure(50))
    run(gateway, postings(1, "x" * (DESCRIPTION_CHARS + 500)))
    assert "x" * DESCRIPTION_CHARS in gateway.requests[0]["messages"][1]["content"]
    assert "x" * (DESCRIPTION_CHARS + 1) not in gateway.requests[0]["messages"][1]["content"]


def test_postings_go_a_batch_to_a_request_in_order() -> None:
    gateway = Gateway(sure(60))
    assert run(gateway, postings(BATCH * 2 + 3)) == [0.6] * (BATCH * 2 + 3)
    assert [len(ids(request["messages"][1]["content"])) for request in gateway.requests] == [BATCH, BATCH, 3]


def test_no_more_than_the_limit_of_requests_run_at_once() -> None:
    running = peak = 0

    class Slow(Gateway):
        async def complete(self, **request: Any) -> Any:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return await super().complete(**request)

    run(Slow(sure(50)), postings(BATCH * (AT_ONCE + 3)))
    assert peak == AT_ONCE


def test_the_answer_may_come_in_a_code_fence() -> None:
    assert run(Gateway(lambda names: "```json\n" + sure(70)(names) + "\n```"), [JOB]) == [0.7]


@pytest.mark.parametrize("answer", ["not json", json.dumps({"unexpected": 1}), json.dumps({"verdicts": [{"id": "p00", "yes": "very"}]}), json.dumps({"verdicts": [{"id": "p00", "yes": 150}]})])
def test_an_answer_of_another_shape_is_a_failed_verdict(answer: str) -> None:
    said: list[str] = []
    assert run(Gateway(lambda names: answer), [JOB], why=said.append) == [None]
    assert said


def test_a_missing_answer_fails_only_that_posting() -> None:
    answer = lambda names: json.dumps({"verdicts": [{"id": name, "yes": 90} for name in names if name != "p01"]})
    said: list[str] = []
    assert run(Gateway(answer), postings(3), why=said.append) == [0.9, None, 0.9]
    assert said == ["The AI service left some out."]


def test_a_request_too_large_for_the_model_is_split_until_it_fits() -> None:
    def answer(names: list[str]) -> Any:
        if len(names) > 2:
            return status_error(BadRequestError, 400, "This model's maximum context length is 8192 tokens")
        return sure(50)(names)

    gateway = Gateway(answer)
    assert run(gateway, postings(8)) == [0.5] * 8
    assert sorted(len(ids(request["messages"][1]["content"])) for request in gateway.requests if len(ids(request["messages"][1]["content"])) <= 2) == [2, 2, 2, 2]


def test_a_failure_that_a_smaller_batch_cannot_cure_is_not_split_and_the_person_is_told_why() -> None:
    gateway = Gateway(lambda names: status_error(BadRequestError, 400, "the request is wrong", {"error": {"message": "the request is wrong"}}))
    said: list[str] = []
    assert run(gateway, postings(8), why=said.append) == [None] * 8
    assert len(gateway.requests) == 1
    assert said == ["The AI service did not accept the request: the request is wrong."]


@pytest.mark.parametrize(
    "error",
    [
        status_error(InternalServerError, 503),
        status_error(RateLimitError, 429, "slow down"),
        APIConnectionError(request=REQUEST),
    ],
)
def test_a_service_that_does_not_answer_leaves_the_postings_not_judged_and_says_nothing_of_them(error: Exception) -> None:
    said: list[str] = []
    assert run(Gateway(lambda names: error), postings(3), why=said.append) == [NOT_JUDGED] * 3
    assert said == []


def test_only_the_request_that_got_no_answer_is_not_judged() -> None:
    calls = 0

    def answer(names: list[str]) -> Any:
        nonlocal calls
        calls += 1
        return APIConnectionError(request=REQUEST) if calls == 1 else sure(40)(names)

    values = run(Gateway(answer), postings(BATCH + 1))
    assert values.count(NOT_JUDGED) in (1, BATCH) and set(values) - {NOT_JUDGED} == {0.4}


@pytest.mark.parametrize(
    "error",
    [
        status_error(AuthenticationError, 401, "invalid x-api-key"),
        status_error(APIStatusError, 402, "payment required"),
        status_error(RateLimitError, 429, "quota", {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota"}}),
        status_error(APIStatusError, 403, "forbidden"),
    ],
)
def test_what_is_about_the_account_and_not_about_a_posting_is_raised_and_no_posting_is_set_aside(error: Exception) -> None:
    with pytest.raises(type(error)):
        run(Gateway(lambda names: error), postings(3))


def test_an_account_with_no_credit_is_told_in_plain_words_and_what_to_do() -> None:
    error = status_error(BadRequestError, 400, "credit", {"error": {"type": "invalid_request_error", "message": "Your credit balance is too low"}})
    error.llm_provider = "anthropic"  # type: ignore[attr-defined]
    words = explain(error)
    assert words.startswith("Your Anthropic account has no credit or quota left. Add some at https://console.anthropic.com/settings/billing")


def test_the_decision_model_has_a_default_and_is_settable_in_the_settings(tmp_path: Path) -> None:
    assert load_config(tmp_path).decision_model == DEFAULT_DECISION_MODEL
    (tmp_path / "aihawk.yaml").write_text("decision_model: ollama/qwen3:14b\n", encoding="utf-8")
    assert load_config(tmp_path).decision_model == "ollama/qwen3:14b"


def test_each_verdict_keeps_the_keywords_that_match_the_ones_missing_and_the_blockers() -> None:
    def answer(names: list[str]) -> str:
        verdict = {"yes": 72, "matched": ["Python", "Django", "Python"], "missing": ["Kubernetes", "  Go  "], "blockers": ["EU work permit"]}
        return json.dumps({"verdicts": [{"id": name, **verdict} for name in names]})

    gateway = Gateway(answer)
    (fit,) = fitted(gateway, [JOB])
    assert fit == Fit(0.72, ("Python", "Django"), ("Kubernetes", "Go"), ("EU work permit",))
    schema = gateway.requests[0]["response_format"]["json_schema"]["schema"]["properties"]["verdicts"]["items"]
    assert schema["required"] == ["id", "yes", "matched", "missing", "blockers"]
    # Asked of the posting's own requirements: the prompt says never to list what the CV merely lacks, or guess a blocker.
    assert "never what the CV merely lacks" in gateway.requests[0]["messages"][0]["content"]


def test_keywords_of_another_shape_leave_the_score_and_empty_lists() -> None:
    answer = lambda names: json.dumps({"verdicts": [{"id": name, "yes": 40, "matched": "Python", "missing": [1, None], "blockers": None} for name in names]})
    assert fitted(Gateway(answer), [JOB]) == [Fit(0.4)]


def test_no_more_than_the_limit_of_keywords_is_kept() -> None:
    many = [f"skill {number}" for number in range(KEYWORDS + 5)]
    answer = lambda names: json.dumps({"verdicts": [{"id": name, "yes": 50, "matched": many, "missing": [], "blockers": []} for name in names]})
    (fit,) = fitted(Gateway(answer), [JOB])
    assert fit.matched == tuple(many[:KEYWORDS])


def test_a_fit_is_kept_per_job_and_replaced_by_a_newer_one(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    assert store.fit("a") is None
    store.set_fit("a", MODEL, Fit(0.5, ("Python",), ("Go",), ()))
    store.set_fit("a", MODEL, Fit(0.9, ("Python", "Go"), (), ("on-site in Oslo",)))
    assert store.fit("a") == Fit(0.9, ("Python", "Go"), (), ("on-site in Oslo",))
    store.close()
