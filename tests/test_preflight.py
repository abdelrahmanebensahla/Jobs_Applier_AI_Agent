"""Before a browser opens: a job board's link goes to the company's form, a posting gone from the board is closed, and a site
that wants its own sign-in is left for the person."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from aihawk import session as session_module
from aihawk.apply import Outcome, why_not_sent
from aihawk.config import ConfigError, load_config
from aihawk.database import Job
from aihawk.preflight import CLOSED, NEEDS_YOU, NO_FORM, Route, route, walled
from aihawk.session import Session

BUILTIN = "https://builtin.com/job/software-engineer/11967111"


def answering(answers: dict[str, httpx.Response]) -> tuple[httpx.AsyncClient, list[str]]:
    """A client whose requests are answered from `answers`, by address; any other address answers 200."""
    asked: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return answers.get(str(request.url), httpx.Response(200, text="<html>a page</html>"))

    return httpx.AsyncClient(transport=httpx.MockTransport(handle)), asked


def ask(url: str, answers: dict[str, httpx.Response], walled_sites: str | dict[str, str] = NEEDS_YOU) -> tuple[Route, list[str]]:
    async def go() -> tuple[Route, list[str]]:
        client, asked = answering(answers)
        async with client:
            return await route(url, walled_sites, client), asked

    return asyncio.run(go())


def redirect(to: str) -> httpx.Response:
    return httpx.Response(302, headers={"location": to})


def test_built_in_goes_straight_to_the_companys_form_through_its_tracking_link() -> None:
    found, asked = ask(BUILTIN, {
        f"{BUILTIN}?handler=ApplyRedirect": redirect("https://track.example/c?u=1"),
        "https://track.example/c?u=1": redirect("https://jobs.ashbyhq.com/kira/d92f/application"),
    })
    assert found == Route("https://jobs.ashbyhq.com/kira/d92f/application")
    assert asked[0] == f"{BUILTIN}?handler=ApplyRedirect"


def test_a_built_in_posting_whose_button_comes_back_to_it_has_no_online_form() -> None:
    found, _ = ask(BUILTIN + "?utm=x", {f"{BUILTIN}?handler=ApplyRedirect": redirect("/job/software-engineer/11967111")})
    assert found.stop == NO_FORM
    assert why_not_sent(found.stop) == "no online form: the posting says how to apply"


def test_a_built_in_button_that_wants_a_sign_in_is_left_for_the_person() -> None:
    found, _ = ask(BUILTIN, {f"{BUILTIN}?handler=ApplyRedirect": redirect("https://builtin.com/auth/login?return=x")})
    assert found.stop == NEEDS_YOU


@pytest.mark.parametrize("status", [404, 410])
def test_a_posting_gone_from_a_board_is_closed(status: int) -> None:
    assert ask(BUILTIN, {f"{BUILTIN}?handler=ApplyRedirect": httpx.Response(status)})[0].stop == CLOSED
    jungle = "https://www.welcometothejungle.com/en/companies/x/jobs/y"
    assert ask(jungle, {jungle: httpx.Response(status)})[0].stop == CLOSED


def test_a_board_that_says_nothing_clear_leaves_the_posting_as_it_was() -> None:
    assert ask(BUILTIN, {f"{BUILTIN}?handler=ApplyRedirect": httpx.Response(503)})[0] == Route(BUILTIN)

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    async def go() -> Route:
        async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as client:
            return await route(BUILTIN, NEEDS_YOU, client)

    assert asyncio.run(go()) == Route(BUILTIN)


@pytest.mark.parametrize(("url", "name"), [
    ("https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/NYC/Engineer_R123", "Workday"),
    ("https://iaaviz.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/7675", "Oracle"),
    ("https://account.ycombinator.com/authenticate?continue=https%3A%2F%2Fwww.workatastartup.com%2Fapplication", "Y Combinator"),
    ("https://www.workatastartup.com/jobs/73383", "Work at a Startup"),
    ("https://wellfound.com/jobs/5137127-software-engineer", "Wellfound"),
    ("https://www.linkedin.com/jobs/view/1", "LinkedIn"),
])
def test_sites_that_want_their_own_sign_in_are_left_for_the_person_without_a_request(url: str, name: str) -> None:
    assert walled(url) == name
    found, asked = ask(url, {})
    assert found.stop == NEEDS_YOU and name in found.words and asked == []
    # Tried like any other when the person says so.
    assert ask(url, {}, "try")[0] == Route(url)


def test_a_board_link_that_leads_to_a_walled_site_is_left_for_the_person() -> None:
    found, _ = ask(BUILTIN, {f"{BUILTIN}?handler=ApplyRedirect": redirect("https://acme.wd1.myworkdayjobs.com/x/job/y")})
    assert found.stop == NEEDS_YOU and found.url == "https://acme.wd1.myworkdayjobs.com/x/job/y"


@pytest.mark.parametrize("url", ["https://jobs.lever.co/acme/1", "https://job-boards.greenhouse.io/faropoint/jobs/5309821007", "https://careers.acme.example/1"])
def test_any_other_posting_goes_on_with_no_request(url: str) -> None:
    assert ask(url, {}) == (Route(url), [])


def test_walled_sites_tries_workday_and_leaves_the_rest_for_the_person_unless_set(tmp_path: Path) -> None:
    assert load_config(tmp_path).walled_sites == {"*": "needs_you", "workday": "try"}
    (tmp_path / "aihawk.yaml").write_text("walled_sites: try\n", encoding="utf-8")
    assert load_config(tmp_path).walled_sites == {"*": "try"}
    (tmp_path / "aihawk.yaml").write_text("walled_sites: needs_you\n", encoding="utf-8")
    assert load_config(tmp_path).walled_sites == {"*": "needs_you"}
    # One site named: the others keep the default.
    (tmp_path / "aihawk.yaml").write_text("walled_sites:\n  oracle: try\n", encoding="utf-8")
    assert load_config(tmp_path).walled_sites == {"*": "needs_you", "workday": "try", "oracle": "try"}
    for wrong in ("walled_sites: maybe\n", "walled_sites:\n  monster: try\n", "walled_sites:\n  workday: sure\n", "walled_sites: [try]\n"):
        (tmp_path / "aihawk.yaml").write_text(wrong, encoding="utf-8")
        with pytest.raises(ConfigError, match="walled_sites"):
            load_config(tmp_path)


@pytest.mark.parametrize(("url", "stop"), [
    ("https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/NYC/Engineer_R123", ""),
    ("https://iaaviz.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/7675", NEEDS_YOU),
    ("https://www.linkedin.com/jobs/view/1", NEEDS_YOU),
])
def test_each_walled_site_follows_its_own_setting(url: str, stop: str) -> None:
    default = {"*": "needs_you", "workday": "try"}
    assert ask(url, {}, default)[0].stop == stop
    assert ask(url, {}, {"*": "try", "workday": "needs_you"})[0].stop == ("" if stop else NEEDS_YOU)


def test_an_application_to_a_walled_site_opens_no_browser_and_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "cv.md").write_text("# Ada\n", encoding="utf-8")
    opened: list[Any] = []

    async def apply_to_job(*arguments: Any) -> Outcome:
        opened.append(arguments)
        return Outcome("submitted", "ok")

    monkeypatch.setattr(session_module, "apply_to_job", apply_to_job)
    session = Session(tmp_path)
    session._client = SimpleNamespace()  # type: ignore[assignment]
    url = "https://iaaviz.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/7675"
    session.store.add(Job(url, "Acme", "Engineer", "Rome", url, url, "Build"))
    item = session.store.get(url)
    assert item is not None
    outcome = asyncio.run(session.apply(item, lambda line: None))
    assert opened == []
    assert (outcome.status, outcome.reason) == ("blocked", NEEDS_YOU)
    (kept,) = session.store.sent()
    assert kept.reason == NEEDS_YOU and kept.status == "blocked"
