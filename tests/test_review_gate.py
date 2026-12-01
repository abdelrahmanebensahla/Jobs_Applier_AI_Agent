"""Nothing leaves before the person has read the filled form: Send clicks, Skip or no answer sends nothing, and a change goes
back to the model and is shown again."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from textual.app import App

from aihawk import apply as apply_module
from aihawk.apply import REVIEW_TIMED_OUT, SKIPPED_AT_REVIEW, Outcome, Review, Verdict, run_on_page, why_not_sent
from aihawk.config import ConfigError, load_config
from aihawk.database import Job
from aihawk.screens import ReviewForm, TextPrompt
from fakes import ScriptedBrowser, ScriptedModel, tool_call

JOB = Job("g:a:1", "Acme", "Engineer", "Rome", "https://u", "https://u/apply", "Build things")
SUBMIT = {"tag": "button", "type": "submit", "in_form": True, "text": "Submit application"}
VERIFIED = json.dumps({"outcome": "submitted", "evidence": "received"})
FIELDS = [["First name", "Ada"], ["Salary expectation", "100000"]]


def ready(summary: str = "filled") -> list[Any]:
    return [tool_call("finish_form", status="ready", summary=summary, submit_selector="#send")]


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apply_module, "SEND_POLL_S", 0)
    monkeypatch.setattr(apply_module, "REVIEW_MINUTE_S", 0.05)


class FilledForm(ScriptedBrowser):
    """A form whose fields read as FIELDS, and the salary as the last value typed into it."""

    def __init__(self) -> None:
        super().__init__({"#send": SUBMIT}, page={"url": "https://u/apply", "text": "the form"})
        self.fields = [list(pair) for pair in FIELDS]

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        arguments = arguments or {}
        if name == "browser_evaluate" and "offsetWidth" in arguments.get("expression", ""):
            self.calls.append((name, arguments))
            return _said(json.dumps(self.fields))
        if name == "browser_type":
            self.fields[1][1] = arguments.get("text", "")
        return await super().call_tool(name, arguments)


def _said(text: str) -> Any:
    return SimpleNamespace(isError=False, content=[SimpleNamespace(text=text)])


class Person:
    """Says each scripted verdict in turn, and keeps every form it was shown; None never answers."""

    def __init__(self, *verdicts: Verdict | None) -> None:
        self.verdicts = list(verdicts)
        self.shown: list[Review] = []

    async def __call__(self, review: Review) -> Verdict:
        self.shown.append(review)
        verdict = self.verdicts.pop(0)
        if verdict is None:
            await asyncio.Event().wait()
        assert verdict is not None
        return verdict


def run(model: ScriptedModel, browser: Any, person: Person | None, shot: Path, minutes: int = 15) -> Outcome:
    return asyncio.run(run_on_page(
        browser, [], model, "m", JOB, "cv", "answers", Path("cv.pdf"), shot, reviewer=person, review_minutes=minutes,  # type: ignore[arg-type]
    ))


def test_send_at_review_clicks_once_after_the_person_read_every_field(tmp_path: Path) -> None:
    browser, person = FilledForm(), Person(Verdict("send"))
    outcome = run(ScriptedModel(ready("All fields filled."), VERIFIED), browser, person, tmp_path / "shot.png")
    assert outcome.status == "submitted"
    assert browser.clicks() == ["#send"]
    (shown,) = person.shown
    assert shown.company == "Acme" and shown.title == "Engineer" and shown.url == "https://u/apply"
    assert shown.fields == (("First name", "Ada"), ("Salary expectation", "100000"))
    assert shown.summary == "All fields filled." and shown.changes == 0


def test_skip_at_review_sends_nothing_and_keeps_a_picture_of_the_form(tmp_path: Path) -> None:
    browser = FilledForm()
    outcome = run(ScriptedModel(ready()), browser, Person(Verdict("skip")), tmp_path / "shot.png")
    assert browser.clicks() == []
    assert (outcome.status, outcome.reason) == ("blocked", SKIPPED_AT_REVIEW)
    assert outcome.proof.screenshot and Path(outcome.proof.screenshot).exists()
    assert outcome.proof.at == ""
    assert why_not_sent(outcome.reason) == "you skipped it at review"


def test_no_answer_at_review_sends_nothing(tmp_path: Path) -> None:
    browser = FilledForm()
    outcome = run(ScriptedModel(ready()), browser, Person(None), tmp_path / "shot.png", minutes=1)
    assert browser.clicks() == []
    assert (outcome.status, outcome.reason) == ("blocked", REVIEW_TIMED_OUT)
    assert "No answer at review in 1 minutes" in outcome.summary


def test_a_change_goes_back_to_the_model_and_the_form_is_shown_again_before_any_click(tmp_path: Path) -> None:
    browser = FilledForm()
    person = Person(Verdict("change", "salary expectation: 120000"), Verdict("send"))
    model = ScriptedModel(ready(), [tool_call("browser_type", selector="#salary", text="120000")], ready("salary changed"), VERIFIED)
    outcome = run(model, browser, person, tmp_path / "shot.png")
    assert outcome.status == "submitted"
    assert browser.clicks() == ["#send"]
    first, second = person.shown
    assert dict(first.fields)["Salary expectation"] == "100000"
    assert dict(second.fields)["Salary expectation"] == "120000" and second.changes == 1
    # The model was told what the person asked for, with the form's brief.
    asked = model.requests[1]["messages"][1]["content"]
    assert "salary expectation: 120000" in asked and "The job: Engineer at Acme" in asked


def test_a_change_the_model_cannot_make_ends_the_form_unsent(tmp_path: Path) -> None:
    browser = FilledForm()
    blocked = [tool_call("finish_form", status="blocked", blocked_by="missing_info", summary="no such field", submit_selector="")]
    outcome = run(ScriptedModel(ready(), blocked), browser, Person(Verdict("change", "add my portfolio")), tmp_path / "shot.png")
    assert browser.clicks() == []
    assert (outcome.status, outcome.reason) == ("blocked", "missing_info")


@pytest.mark.parametrize("minutes", [0, 15])
def test_without_a_reviewer_or_with_review_off_the_form_is_sent_as_before(tmp_path: Path, minutes: int) -> None:
    person = Person(Verdict("skip"))
    browser = FilledForm()
    outcome = run(ScriptedModel(ready(), VERIFIED), browser, person if minutes == 0 else None, tmp_path / "shot.png", minutes)
    assert outcome.status == "submitted" and browser.clicks() == ["#send"]
    assert person.shown == []


def test_a_dry_run_is_reviewed_too_and_still_sends_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIHAWK_DRY_RUN", "1")
    browser, person = FilledForm(), Person(Verdict("send"))
    outcome = run(ScriptedModel(ready()), browser, person, tmp_path / "proofs" / "shot.png")
    assert len(person.shown) == 1 and browser.clicks() == []
    assert outcome.reason == "dry_run"


def test_review_minutes_is_15_unless_set(tmp_path: Path) -> None:
    assert load_config(tmp_path).review_minutes == 15
    (tmp_path / "aihawk.yaml").write_text("review_minutes: 0\n", encoding="utf-8")
    assert load_config(tmp_path).review_minutes == 0
    for wrong in ("-1", "1000", "soon", "true"):
        (tmp_path / "aihawk.yaml").write_text(f"review_minutes: {wrong}\n", encoding="utf-8")
        with pytest.raises(ConfigError, match="review_minutes"):
            load_config(tmp_path)


REVIEW = Review("Acme", "Engineer", "https://u/apply", (("First name", "Ada"), ("Password", "(set, not shown)")), "filled")


class Host(App[None]):
    def __init__(self) -> None:
        super().__init__()
        self.verdicts: list[Verdict | None] = []

    def on_mount(self) -> None:
        self.push_screen(ReviewForm(REVIEW, 15), self.verdicts.append)


@pytest.mark.parametrize(("keys", "verdict"), [
    (["enter"], Verdict("send")),
    (["s"], Verdict("skip")),
    (["escape"], Verdict("skip")),
    (["c", *"use 120k", "enter"], Verdict("change", "use 120k")),
])
def test_the_review_screen_answers_send_skip_or_a_change(keys: list[str], verdict: Verdict) -> None:
    async def go() -> list[Verdict | None]:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            for key in keys:
                await pilot.press(key)
                await pilot.pause()
        return app.verdicts

    assert asyncio.run(go()) == [verdict]


def test_esc_on_the_change_question_goes_back_to_the_form() -> None:
    async def go() -> tuple[list[Verdict | None], bool]:
        app = Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("c")
            await pilot.pause()
            assert isinstance(app.screen, TextPrompt)
            await pilot.press("escape")
            await pilot.pause()
            return app.verdicts, isinstance(app.screen, ReviewForm)

    assert asyncio.run(go()) == ([], True)
