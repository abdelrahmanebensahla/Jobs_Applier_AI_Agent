"""Vendor drivers (drivers.py) on a copy of a live Ashby form: filled, checked and confirmed with no agent turn and no
verifying model, the model asked once and only about the questions no rule or earlier answer settles."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from aihawk.apply import _invalid_fields, run_on_page
from aihawk.database import Job
from aihawk.drivers import DRIVERS, driver_for
from aihawk.quickfill import read_fields
from test_quick_fill import ANSWERS, CV, REPLIES, Chromium, Model, form_calls, no_wait_after_a_send, on_form  # noqa: F401

LIVE = {
    "intend to work from": "Jersey City, NJ",
    "how many cases": "About 10 a day",
    "accurately reflect": "Yes! My responses reflect my voice and experience.",
}


@pytest.fixture
def cv_file(tmp_path: Path) -> Path:
    path = tmp_path / "ada-resume.pdf"
    path.write_bytes(b"%PDF-1.4 a CV")
    return path


@pytest.fixture
def replies() -> Any:
    REPLIES.update(LIVE)
    yield
    for word in LIVE:
        del REPLIES[word]


def verify_calls(model: Model) -> list[dict[str, Any]]:
    return [request for request in model.requests if request.get("response_format") and "one a line:" not in request["messages"][1]["content"]]


def test_ashby_fields_read_with_titles_required_marks_and_groups() -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        return await read_fields(browser, DRIVERS["ashby"].extra)

    fields = asyncio.run(on_form("ashby_live", work))
    by_label = {item["label"]: item for item in fields}
    # The city box has no id: its label is the entry's title, not its placeholder, and the title's class makes it required.
    assert by_label["What country do you intend to work from?"]["kind"] == "choice"
    assert by_label["What country do you intend to work from?"]["required"]
    sponsor = by_label["Will you now or in the future require sponsorship for employment visa status to work in this location?"]
    assert sponsor["kind"] == "radio" and sponsor["required"] and [o["label"] for o in sponsor["options"]] == ["Yes", "No"]
    assert by_label["Do your answers accurately reflect your individual perspective and experience?"]["required"]
    ethnicity = by_label["Which ethnicity(ies) do you identify with? Please select all that apply."]
    assert ethnicity["kind"] == "checkboxes" and not ethnicity["required"] and len(ethnicity["options"]) == 3
    # The lone boxes the group is made of, and the upload that autofills the form, are not fields.
    assert "White" not in by_label and "Autofill from resume" not in by_label
    assert [item["label"] for item in fields if item["kind"] == "file"] == ["Resume"]


def test_an_ashby_form_is_filled_sent_and_confirmed_with_no_agent(cv_file: Path, tmp_path: Path, replies: Any) -> None:
    model = Model()

    async def work(browser: Chromium, page: Any) -> Any:
        job = Job("a", "Acme", "Support Specialist", "NYC", "https://jobs.ashbyhq.com/acme/1", "https://jobs.ashbyhq.com/acme/1/application", "")
        outcome = await run_on_page(browser, [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        state = await page.evaluate(
            "({sent: document.body.dataset.sent || '', missing: document.body.dataset.missing || '', autofill: document.body.dataset.autofill || ''})"
        )
        return outcome, state

    outcome, state = asyncio.run(on_form("ashby_live", work))
    assert state == {"sent": "1", "missing": "", "autofill": "0"}
    assert outcome.status == "submitted" and "read by code" in outcome.summary
    assert model.agent_turns() == 0 and verify_calls(model) == []
    # One call, for the three questions no rule settles; name, email, CV, LinkedIn and sponsorship came by rule.
    asked = form_calls(model)
    assert len(asked) == 1
    labels = {json.loads(line)["label"] for line in asked[0]["messages"][1]["content"].split("one a line:\n", 1)[1].splitlines()}
    assert labels == {
        "What country do you intend to work from?",
        "In your current or most recent role, how many cases do you solve on a daily or weekly basis?",
        "Do your answers accurately reflect your individual perspective and experience?",
    }


def test_a_dry_run_leaves_every_answer_on_the_form(cv_file: Path, tmp_path: Path, replies: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIHAWK_DRY_RUN", "1")

    async def work(browser: Chromium, page: Any) -> Any:
        job = Job("a", "Acme", "Support Specialist", "NYC", "https://jobs.ashbyhq.com/acme/1", "https://jobs.ashbyhq.com/acme/1/application", "")
        outcome = await run_on_page(browser, [], Model(), "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        state = await page.evaluate("""() => ({
            name: document.querySelector('#_systemfield_name').value, email: document.querySelector('#_systemfield_email').value,
            linkedin: document.querySelector('#linkedin-q').value, resume: document.querySelector('#_systemfield_resume').files.length,
            autofill: document.querySelector('#autofill-input').files.length,
            sponsorship: document.querySelector('.ashby-application-form-input-yesno [aria-pressed=true]').innerText,
            city: document.querySelector('[role=combobox]').value, cases: document.querySelector('#cases-q').value,
            voice: document.querySelector('input[name=voice-q]:checked').id,
            ethnicity: Array.from(document.querySelectorAll('fieldset input[type=checkbox]:checked')).map(el => el.name),
            sent: document.body.dataset.sent || ''})""")
        return outcome, state

    outcome, state = asyncio.run(on_form("ashby_live", work))
    assert state == {
        "name": "Ada Rossi",
        "email": "ada@example.org",
        "linkedin": "linkedin.com/in/ada-rossi",
        "resume": 1,
        "autofill": 0,
        # Ada needs no sponsorship: the stored answer, by rule. The city is the option the lookup offered, clicked.
        "sponsorship": "No",
        "city": "Jersey City, New Jersey, United States",
        "cases": "About 10 a day",
        "voice": "voice-q-labeled-radio-0",
        "ethnicity": state["ethnicity"],
        "sent": "",
    }
    assert set(state["ethnicity"]) <= {"I prefer not to answer"}
    assert outcome.reason == "dry_run" or "Dry run" in outcome.summary


def test_a_required_question_left_empty_goes_to_the_agent_named(cv_file: Path, tmp_path: Path) -> None:
    from test_quick_fill import tool_call

    # No reply for the three open questions: they stay empty, and the agent is told which.
    model = Model([tool_call("finish_form", "c1", status="blocked", summary="left", submit_selector="", blocked_by="missing_info", made_account=False)])

    async def work(browser: Chromium, page: Any) -> Any:
        job = Job("a", "Acme", "Support Specialist", "NYC", "https://jobs.ashbyhq.com/acme/1", "https://jobs.ashbyhq.com/acme/1/application", "")
        return await run_on_page(browser, [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]

    outcome = asyncio.run(on_form("ashby_live", work))
    handed = next(request for request in model.requests if request.get("tools"))["messages"][1]["content"]
    assert "- In your current or most recent role, how many cases" in handed.split("Still to do:", 1)[1]
    assert outcome.status == "blocked"


def test_confirmation_by_code_needs_the_form_gone_or_the_address() -> None:
    ashby = DRIVERS["ashby"]
    words = "Your application was successfully submitted. We'll contact you if there are next steps."
    assert ashby.confirmed("https://jobs.ashbyhq.com/acme/1/application", words, form_shown=False)
    # The same words with the send control still shown prove nothing: the model reads that page.
    assert not ashby.confirmed("https://jobs.ashbyhq.com/acme/1/application", words, form_shown=True)
    assert not ashby.confirmed("https://jobs.ashbyhq.com/acme/1/application", "Please fill in the required fields", form_shown=False)
    assert driver_for("workday") is None


GREENHOUSE = {"previously worked at": "No", "location (city)": "Jersey City, NJ"}


@pytest.fixture
def greenhouse_replies() -> Any:
    REPLIES.update(GREENHOUSE)
    yield
    for word in GREENHOUSE:
        del REPLIES[word]


def test_greenhouse_reads_the_cv_by_its_group_and_not_react_selects_hidden_inputs() -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        return await read_fields(browser, DRIVERS["greenhouse"].extra)

    fields = asyncio.run(on_form("greenhouse_live", work))
    # Each dropdown's see-through required input read as a required field with no label: none is left.
    assert all(item["label"] for item in fields)
    files = {item["label"]: item["required"] for item in fields if item["kind"] == "file"}
    assert files == {"Resume/CV": True, "Cover Letter": False}


def test_a_greenhouse_form_is_filled_sent_and_confirmed_with_no_agent(cv_file: Path, tmp_path: Path, greenhouse_replies: Any) -> None:
    model = Model()

    async def work(browser: Chromium, page: Any) -> Any:
        job = Job("g", "Acme", "Support Manager", "NYC", "https://job-boards.greenhouse.io/acme/jobs/1", "https://job-boards.greenhouse.io/acme/jobs/1", "")
        outcome = await run_on_page(browser, [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        state = await page.evaluate(
            "({sent: document.body.dataset.sent || '', missing: document.body.dataset.missing || '', picked: document.body.dataset.picked || '', cover: document.body.dataset.cover || ''})"
        )
        return outcome, state

    outcome, state = asyncio.run(on_form("greenhouse_live", work))
    assert state["sent"] == "1" and state["missing"] == "" and state["cover"] == "0"
    # The city the lookup offered, sponsorship "No" from the stored answer, the model's "No", and the declining gender option.
    assert json.loads(state["picked"]) == ["Jersey City, New Jersey, United States", "No", "No", "Decline To Self Identify"]
    assert outcome.status == "submitted" and "read by code" in outcome.summary
    assert model.agent_turns() == 0 and verify_calls(model) == [] and len(form_calls(model)) == 1


def test_greenhouse_confirms_by_its_address() -> None:
    greenhouse = DRIVERS["greenhouse"]
    assert greenhouse.confirmed("https://job-boards.greenhouse.io/acme/jobs/1/confirmation", "", form_shown=True)
    assert not greenhouse.confirmed("https://job-boards.greenhouse.io/acme/jobs/1", "Thank you for applying", form_shown=True)
    # The words a live board showed once sent, with the form gone.
    assert greenhouse.confirmed("https://job-boards.greenhouse.io/acme/jobs/1", "Thank you for your application!", form_shown=False)


def test_greenhouse_names_the_required_questions_with_no_answer(cv_file: Path) -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        before = await page.evaluate(DRIVERS["greenhouse"].unfilled)
        await page.fill("#first_name", "Ada")
        # Typed into the city box but no place picked: still no answer, which is what the live page refused.
        await page.fill("#candidate-location", "Jersey City, NJ")
        await page.set_input_files("#resume", str(cv_file))
        return before, await page.evaluate(DRIVERS["greenhouse"].unfilled)

    before, after = asyncio.run(on_form("greenhouse_live", work))
    assert before == [
        "First Name", "Last Name", "Email", "Location (City)", "Resume/CV",
        "Will you now or in the future require sponsorship for a visa to remain in your current location?",
        "Have you previously worked at or consulted for Acme?",
    ]
    assert "First Name" not in after and "Resume/CV" not in after and "Location (City)" in after


def test_a_refused_greenhouse_send_names_the_fields_the_page_marked() -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        await page.click("button[type=submit]")
        return await _invalid_fields(browser)  # type: ignore[arg-type]

    invalid = asyncio.run(on_form("greenhouse_live", work)).split("; ")
    # The browser holds the send back at each dropdown's see-through required input, named after the dropdown beside it.
    assert [field.split(" (Please")[0] for field in invalid] == [
        "Location (City)",
        "Will you now or in the future require sponsorship for a visa",
        "Have you previously worked at or consulted for Acme?",
    ]


LEVER = {"years of support": "3-5", "language skill": "English (ENG)"}


@pytest.fixture
def lever_replies() -> Any:
    REPLIES.update(LEVER)
    yield
    for word in LEVER:
        del REPLIES[word]


def test_lever_custom_questions_read_with_their_titles() -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        return await read_fields(browser, DRIVERS["lever"].extra)

    fields = asyncio.run(on_form("lever_live", work))
    labels = {item["label"]: item for item in fields}
    # Read without the driver, these were "cards[1c71][field0]" and the like: no rule matched them and the model saw no question.
    assert not any(label.startswith("cards[") for label in labels)
    assert labels["Will you now or in the future require sponsorship for employment visa status?"]["kind"] == "radio"
    assert labels["How many years of support experience do you have?"]["required"]
    assert labels["Language Skill(s) (Check all that apply)"]["kind"] == "checkboxes"


def test_a_lever_form_is_filled_sent_and_confirmed_with_no_agent(cv_file: Path, tmp_path: Path, lever_replies: Any) -> None:
    model = Model()

    async def work(browser: Chromium, page: Any) -> Any:
        job = Job("l", "Acme", "Support Engineer", "NYC", "https://jobs.lever.co/acme/1", "https://jobs.lever.co/acme/1/apply", "")
        outcome = await run_on_page(browser, [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        state = await page.evaluate(
            "({sent: document.body.dataset.sent || '', missing: document.body.dataset.missing || '', answers: document.body.dataset.answers || '{}'})"
        )
        return outcome, state

    outcome, state = asyncio.run(on_form("lever_live", work))
    assert state["sent"] == "1" and state["missing"] == ""
    # Work authorization and sponsorship from the stored answers, by rule; the model is asked only the other two.
    assert json.loads(state["answers"]) == {"authorized": "Yes", "sponsorship": "No", "years": "3-5", "languages": ["English (ENG)"]}
    asked = form_calls(model)
    assert len(asked) == 1
    labels = {json.loads(line)["label"] for line in asked[0]["messages"][1]["content"].split("one a line:\n", 1)[1].splitlines()}
    assert labels == {"How many years of support experience do you have?", "Language Skill(s) (Check all that apply)"}
    assert outcome.status == "submitted" and "read by code" in outcome.summary
    assert model.agent_turns() == 0 and verify_calls(model) == []


def test_smartrecruiters_fields_are_read_through_their_shadow_roots() -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        return await read_fields(browser, DRIVERS["smartrecruiters"].extra)

    fields = asyncio.run(on_form("smartrecruiters_live", work))
    by_label = {item["label"]: item for item in fields}
    assert by_label["First name"]["selector"] == "spl-input#first-name-input >> input" and by_label["First name"]["required"]
    assert by_label["Phone number"]["national"] and by_label["Resume"]["kind"] == "file"
    # The city box and the dropzone that autofills from a resume are left alone; the next step's question is not shown yet.
    assert "City" not in by_label and "Apply with your resume" not in by_label and "Do you have a valid driver's licence?" not in by_label


def test_a_smartrecruiters_form_is_filled_step_by_step_and_the_agent_only_sees_the_last(cv_file: Path, tmp_path: Path) -> None:
    from test_quick_fill import tool_call

    model = Model(
        [tool_call("browser_type", "c1", selector="spl-input#question_9f1 >> input", text="Yes")],
        [
            tool_call(
                "finish_form", "c2", status="ready", summary="done", submit_selector="[data-test=footer-submit] >> button", blocked_by="", made_account=False
            )
        ],
    )

    async def work(browser: Chromium, page: Any) -> Any:
        job = Job(
            "s",
            "Acme",
            "Support Engineer",
            "NYC",
            "https://jobs.smartrecruiters.com/Acme/1",
            "https://jobs.smartrecruiters.com/oneclick-ui/company/Acme/publication/1",
            "",
        )
        outcome = await run_on_page(browser, [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        return outcome, await page.evaluate("({step1: JSON.parse(document.body.dataset.step1 || '{}'), sent: document.body.dataset.sent || ''})")

    outcome, state = asyncio.run(on_form("smartrecruiters_live", work))
    assert state["step1"] == {
        "first": "Ada",
        "email": "ada@example.org",
        "confirm": "ada@example.org",
        "phone": "201 555 0142",
        "linkedin": "linkedin.com/in/ada-rossi",
        "resume": 1,
        "autofill": 0,
        "missing": [],
    }
    assert state["sent"] == "1" and outcome.status in ("submitted", "unconfirmed")
    # The first step by rule and code, "Next" clicked by code; the agent took two turns on the last step, told what was done.
    handed = next(request for request in model.requests if request.get("tools"))["messages"][1]["content"]
    assert "- First name: Ada" in handed and "Do you have a valid driver" in handed.split("Still to do:", 1)[1]
    assert model.agent_turns() == 2


def test_a_step_that_does_not_move_goes_to_the_agent_without_clicking_again(cv_file: Path, tmp_path: Path) -> None:
    from test_quick_fill import tool_call

    model = Model([tool_call("finish_form", "c1", status="blocked", summary="stuck", submit_selector="", blocked_by="missing_info", made_account=False)])

    async def work(browser: Chromium, page: Any) -> Any:
        # The page refuses to move on, as SmartRecruiters does when it wants a work experience entry.
        await page.evaluate("(b => b.replaceWith(b.cloneNode(true)))(document.querySelector('[data-test=footer-next]'))")
        job = Job(
            "s",
            "Acme",
            "Support Engineer",
            "NYC",
            "https://jobs.smartrecruiters.com/Acme/1",
            "https://jobs.smartrecruiters.com/oneclick-ui/company/Acme/publication/1",
            "",
        )
        await run_on_page(browser, [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        return [arguments.get("selector") for name, arguments in browser.calls if name == "browser_click"]

    clicks = asyncio.run(on_form("smartrecruiters_live", work))
    assert clicks.count('spl-button[data-test="footer-next"] >> button') == 1
    assert model.agent_turns() == 1
