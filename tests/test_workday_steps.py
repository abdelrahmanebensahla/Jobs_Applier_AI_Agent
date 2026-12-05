"""Workday's application steps filled by code (drivers.py's Workday driver), on a copy of the steps recorded on a live
application: every step filled from the answers and the CV, the model asked once for the questions they do not settle,
"Save and Continue" clicked by code, the application sent and confirmed with no agent turn and no verifying model."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from aihawk import apply as apply_module
from aihawk.apply import run_on_page
from aihawk.database import Job
from aihawk.drivers import DRIVERS
from aihawk.quickfill import _fill_one, date_parts, read_fields
from test_quick_fill import ANSWERS, CV, REPLIES, Chromium, Model, form_calls, no_wait_after_a_send, on_form  # noqa: F401

WORKDAY = DRIVERS["workday"]
JOB = Job(
    "w",
    "Acme",
    "Software Engineer",
    "New York",
    "https://acme.wd1.myworkdayjobs.com/en-US/Careers/job/New-York/Software-Engineer_R1",
    "https://acme.wd1.myworkdayjobs.com/en-US/Careers/job/New-York/Software-Engineer_R1/apply/applyManually",
    "",
)
QUESTIONS = {"non-compete": "No", "relocating": "Open to relocation"}


@pytest.fixture
def cv_file(tmp_path: Path) -> Path:
    path = tmp_path / "ada-resume.pdf"
    path.write_bytes(b"%PDF-1.4 a CV")
    return path


@pytest.fixture
def replies() -> Any:
    REPLIES.update(QUESTIONS)
    yield
    for word in QUESTIONS:
        del REPLIES[word]


@pytest.fixture(autouse=True)
def quick_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apply_module, "STEP_SETTLE_S", 0.1)
    monkeypatch.setattr(apply_module, "STEP_POLL_S", 0.05)


def test_the_first_step_reads_each_question_once_with_its_kind_and_what_it_holds() -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        return await read_fields(browser, WORKDAY.extra)

    fields = asyncio.run(on_form("workday_live", work))
    by_label = {item["label"]: item for item in fields}
    source = by_label["How Did You Hear About Us?"]
    # A listbox button: opened once to read its options, its "Select One" no answer.
    assert source["kind"] == "choice" and source["menu"] and source["required"] and source["now"] == ""
    assert source["options"] == ["Careers Site", "Job Board", "Referral"]
    assert by_label["Country"]["now"] == "United States of America"
    assert not by_label["State"]["required"]
    # A search list holds what its pill shows, and the pill is no option of any other list.
    code = by_label["Country Phone Code"]
    assert code["search"] and code["now"] == "United States of America (+1)"
    assert "United States of America (+1)" not in by_label["Phone Device Type"]["options"]
    assert by_label["Phone Number"]["national"] and by_label["First Name"]["required"]
    # Each question once: no raw input of a search list, no file input of a later step.
    assert [item["label"] for item in fields].count("Country Phone Code") == 1
    assert not any(item["kind"] == "file" for item in fields)


def test_the_last_steps_read_dates_box_groups_and_the_cv_upload() -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        found = {}
        for step in ("My Experience", "Self Identify"):
            await page.evaluate(f"document.querySelectorAll('main[data-step]').forEach(m => m.hidden = m.dataset.step !== {json.dumps(step)})")
            found[step] = {item["label"]: item for item in await read_fields(browser, WORKDAY.extra)}
        return found

    found = asyncio.run(on_form("workday_live", work))
    assert found["My Experience"]["Resume/CV"]["kind"] == "file" and found["My Experience"]["Resume/CV"]["opener"]
    identify = found["Self Identify"]
    signed = identify["Date"]
    assert signed["kind"] == "date" and signed["format"] == "MM/DD/YYYY" and signed["required"] and signed["now"] == ""
    assert set(signed["parts"]) == {"month", "day", "year"}
    disability = identify["Disability status: Please check one of the boxes below:"]
    assert disability["kind"] == "checkboxes" and len(disability["options"]) == 3
    assert not any(label in identify for label in ("Month", "Day", "Year", "I do not want to answer"))


def test_a_workday_application_is_filled_step_by_step_sent_and_confirmed_with_no_agent(cv_file: Path, tmp_path: Path, replies: Any) -> None:
    model = Model()

    async def work(browser: Chromium, page: Any) -> Any:
        outcome = await run_on_page(browser, [], model, "m", JOB, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        state = await page.evaluate("({sent: document.body.dataset.sent || '', missing: document.body.dataset.missing || '', application: JSON.parse(document.body.dataset.application || '{}')})")
        return outcome, state

    outcome, state = asyncio.run(on_form("workday_live", work))
    assert state["sent"] == "1" and state["missing"] == ""
    sent = state["application"]
    today = date.today()
    assert {name: sent[name] for name in ("source--source", "name--legalName--firstName", "name--legalName--lastName", "phoneNumber--phoneType", "phoneNumber--phoneNumber")} == {
        "source--source": "Careers Site",
        "name--legalName--firstName": "Ada",
        "name--legalName--lastName": "Rossi",
        "phoneNumber--phoneType": "Mobile",
        "phoneNumber--phoneNumber": "201 555 0142",
    }
    # What the page held already is left as it was; optional questions no rule answers are left empty.
    assert sent["country--country"] == "United States of America" and sent["phoneNumber--countryPhoneCode"] == "United States of America (+1)"
    assert sent["address--addressLine1"] == "" and sent["address--countryRegion"] == "" and sent["education-33--fieldOfStudy"] == ""
    assert sent["resumeAttachments--attachments"] == "ada-resume.pdf"
    assert sent["socialNetworkAccounts--linkedInAccount"] == "linkedin.com/in/ada-rossi"
    assert [sent[f"primaryQuestionnaire--q{n}"] for n in range(1, 5)] == ["No", "Yes", "No", "Open to relocation"]
    assert sent["personalInfoUS--gender"] == sent["personalInfoUS--ethnicity"] == sent["personalInfoUS--veteranStatus"] == "I do not wish to self-identify"
    assert sent["termsAndConditions--acceptTermsAndAgreements"] == "yes"
    assert sent["selfIdentifiedDisabilityData--name"] == "Ada Rossi"
    assert sent["selfIdentifiedDisabilityData--dateSignedOn"] == today.strftime("%m/%d/%Y")
    assert sent["selfIdentifiedDisabilityData--disabilityStatus"] == "I do not want to answer"
    # One model call, for the two questions no rule settles; no agent, and the send confirmed by what the page shows.
    asked = form_calls(model)
    assert len(asked) == 1
    labels = {json.loads(line)["label"] for line in asked[0]["messages"][1]["content"].split("one a line:\n", 1)[1].splitlines()}
    assert labels == {
        "Are you subject to a non-compete agreement with your current or previous employer?",
        "Would you be open to relocating to one of our job locations, or are you exclusively interested in remote work?",
    }
    assert model.agent_turns() == 0
    assert outcome.status == "submitted" and "Application Submitted" in outcome.summary


def test_a_search_list_is_searched_on_enter_and_its_result_picked(cv_file: Path) -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        await page.evaluate("document.querySelectorAll('main[data-step]').forEach(m => m.hidden = m.dataset.step !== 'My Experience')")
        field = next(item for item in await read_fields(browser, WORKDAY.extra) if item["label"] == "Field of Study")
        done = await _fill_one(browser, field, "Computer Science", cv_file, 0)
        pill = await page.inner_text("[data-fkit-id='education-33--fieldOfStudy'] [data-automation-id=selectedItem]")
        return done, pill

    done, pill = asyncio.run(on_form("workday_live", work))
    # No result has the words as typed: the first the search gives is taken.
    assert done[0] == "Computer Science" and pill == "Computer and Information Science"


def test_a_step_workday_refuses_goes_to_the_agent_once_it_has_waited_for_it(cv_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_quick_fill import tool_call

    monkeypatch.setattr(apply_module, "STEP_WAIT_S", 0.3)
    model = Model([tool_call("finish_form", "c1", status="blocked", summary="stuck", submit_selector="", blocked_by="missing_info", made_account=False)])

    async def work(browser: Chromium, page: Any) -> Any:
        # The step does not move, as Workday's does not while a question it wants is empty.
        await page.evaluate("(b => b.replaceWith(b.cloneNode(true)))(document.querySelector('[data-automation-id=pageFooterNextButton]'))")
        await run_on_page(browser, [], model, "m", JOB, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        return [arguments.get("selector") for name, arguments in browser.calls if name == "browser_click"]

    clicks = asyncio.run(on_form("workday_live", work))
    assert clicks.count('[data-automation-id="pageFooterNextButton"]') == 1
    assert model.agent_turns() == 1


def test_dates_are_read_in_the_ways_they_are_written() -> None:
    assert date_parts("12/04/2026") == {"month": "12", "day": "04", "year": "2026"}
    assert date_parts("5/2025") == {"month": "05", "year": "2025"}
    assert date_parts("2025-05") == {"month": "05", "year": "2025"}
    assert date_parts("2026-12-04") == {"month": "12", "day": "04", "year": "2026"}
    assert date_parts("13/2025") == {} and date_parts("soon") == {}


def test_workday_confirms_by_candidate_home_or_its_dialog() -> None:
    assert WORKDAY.confirmed("https://acme.wd1.myworkdayjobs.com/en-US/Careers/jobTasks/completed/application", "", True)
    assert WORKDAY.confirmed("https://acme.wd1.myworkdayjobs.com/x", "Welcome Application Submitted Return to Home", False)
    # The Review step still shows its Submit button: nothing is confirmed while it does.
    assert not WORKDAY.confirmed("https://acme.wd1.myworkdayjobs.com/x/apply/applyManually", "Application Submitted", True)
