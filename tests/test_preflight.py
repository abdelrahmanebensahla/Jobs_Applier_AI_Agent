"""Before a browser opens: a job board's link goes to the company's form, a posting gone from the board is closed, and a site
that wants its own sign-in is left for the person."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from aihawk import session as session_module
from aihawk.apply import Outcome, why_not_sent
from aihawk.config import ConfigError, load_config
from aihawk.database import Job
from aihawk.employer import apply_links, name_slugs
from aihawk.preflight import CLOSED, NEEDS_YOU, NO_FORM, Person, Route, route, walled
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


def test_walled_sites_tries_workday_oracle_and_eightfold_and_leaves_the_rest_for_the_person_unless_set(tmp_path: Path) -> None:
    assert load_config(tmp_path).walled_sites == {"*": "needs_you", "workday": "try", "oracle": "try", "eightfold": "try"}
    (tmp_path / "aihawk.yaml").write_text("walled_sites: try\n", encoding="utf-8")
    assert load_config(tmp_path).walled_sites == {"*": "try"}
    (tmp_path / "aihawk.yaml").write_text("walled_sites: needs_you\n", encoding="utf-8")
    assert load_config(tmp_path).walled_sites == {"*": "needs_you"}
    # One site named: the others keep the default.
    (tmp_path / "aihawk.yaml").write_text("walled_sites:\n  oracle: needs_you\n", encoding="utf-8")
    assert load_config(tmp_path).walled_sites == {"*": "needs_you", "workday": "try", "oracle": "needs_you", "eightfold": "try"}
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
    # A careers site on SuccessFactors is left for the person by default.
    url = "https://career5.successfactors.eu/careers?company=acme&career_job_req_id=7675"
    session.store.add(Job(url, "Acme", "Engineer", "Rome", url, url, "Build"))
    item = session.store.get(url)
    assert item is not None
    outcome = asyncio.run(session.apply(item, lambda line: None))
    assert opened == []
    assert (outcome.status, outcome.reason) == ("blocked", NEEDS_YOU)
    (kept,) = session.store.sent()
    assert kept.reason == NEEDS_YOU and kept.status == "blocked"


# The employer's own form, found before a browser opens (employer.py): a board's posting on the employer's own board, and a
# company's careers page read for where its Apply button goes.

DESCRIPTION = " ".join(f"word{number} building reliable systems" for number in range(40))
JOB = Job("j1", "Acme Robotics, Inc.", "Senior AI Engineer", "NYC", "", "", DESCRIPTION)
ACME_ASHBY = "https://jobs.ashbyhq.com/acmerobotics/4f1c"


def board_answers(**extra: httpx.Response) -> dict[str, httpx.Response]:
    """Acme's postings on its Ashby board, and nothing on any other board."""
    answers = {
        "https://api.ashbyhq.com/posting-api/job-board/acmerobotics": httpx.Response(200, json={"jobs": [
            {"title": "Staff AI Engineer", "jobUrl": "https://jobs.ashbyhq.com/acmerobotics/0000", "descriptionPlain": DESCRIPTION},
            {"title": "Senior AI Engineer", "jobUrl": ACME_ASHBY, "descriptionPlain": DESCRIPTION},
        ]}),
    }
    answers.update(extra)
    return answers


def asked_with(url: str, answers: dict[str, httpx.Response], walled_sites: Any = NEEDS_YOU, job: Job | None = JOB, person: Person | None = None,
               posted: list[httpx.Request] | None = None) -> tuple[Route, list[str]]:
    """route() with the job and the person, its requests answered from `answers`; anything else answers 404."""
    asked: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if request.method == "POST" and posted is not None:
            posted.append(request)
        return answers.get(str(request.url), httpx.Response(404))

    async def go() -> Route:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await route(url, walled_sites, client, job, person)

    return asyncio.run(go()), asked


def test_a_company_name_gives_the_names_its_board_is_kept_under() -> None:
    assert name_slugs("Acme Robotics, Inc.") == ["acmeroboticsinc", "acmerobotics", "acme-robotics-inc", "acme-robotics"]
    assert name_slugs("Scout AI (scoutco.ai)")[0] == "scoutai"
    assert "hims-and-hers" in name_slugs("hims & hers")


def test_a_jobicy_posting_goes_to_the_same_posting_on_the_employers_own_board() -> None:
    jobicy = "https://jobicy.com/jobs/154458-senior-ai-engineer"
    assert walled(jobicy) == "Jobicy"
    found, _ = asked_with(jobicy, board_answers())
    assert found == Route(ACME_ASHBY)
    # Not on any board the name gives: left for the person, with no browser and no model turn.
    found, _ = asked_with(jobicy, {})
    assert found.stop == NEEDS_YOU and "Jobicy" in found.words


def test_a_posting_of_the_same_title_with_another_description_is_not_taken() -> None:
    other = " ".join(f"thing{number} selling insurance policies" for number in range(40))
    answers = {"https://api.ashbyhq.com/posting-api/job-board/acmerobotics": httpx.Response(200, json={"jobs": [
        {"title": "Senior AI Engineer", "jobUrl": ACME_ASHBY, "descriptionPlain": other}]})}
    assert asked_with("https://jobicy.com/jobs/1-x", answers)[0].stop == NEEDS_YOU
    # A board that names the same company is enough, as Greenhouse's does; the job is linked on the board itself, not on the
    # company's page that embeds it.
    answers = {
        "https://boards-api.greenhouse.io/v1/boards/acmerobotics/jobs?content=true": httpx.Response(200, json={"jobs": [
            {"id": 77, "title": "Senior AI Engineer", "absolute_url": "https://acme.example/careers?gh_jid=77", "content": ""}]}),
        "https://boards-api.greenhouse.io/v1/boards/acmerobotics": httpx.Response(200, json={"name": "Acme Robotics, Inc."}),
    }
    assert asked_with("https://jobicy.com/jobs/1-x", answers)[0] == Route("https://job-boards.greenhouse.io/acmerobotics/jobs/77")


def test_wellfound_and_welcome_to_the_jungle_postings_go_to_the_employers_board_when_it_lists_them() -> None:
    assert asked_with("https://wellfound.com/jobs/5137127-senior-ai-engineer", board_answers())[0] == Route(ACME_ASHBY)
    # A board's posting gone from it but still on the employer's board is applied to there.
    jungle = "https://www.welcometothejungle.com/en/companies/x/jobs/y"
    assert asked_with(jungle, board_answers(**{jungle: httpx.Response(404)}))[0] == Route(ACME_ASHBY)
    assert asked_with(jungle, {jungle: httpx.Response(404)})[0].stop == CLOSED


BUILTIN_ASKS = f"{BUILTIN}?handler=ApplyRedirect"
NAMED = Person("Ada", "Lovelace", "ada@example.com")


def test_a_built_in_posting_that_wants_a_name_first_goes_to_the_employers_board() -> None:
    answers = board_answers(**{BUILTIN_ASKS: redirect("/job/software-engineer/11967111?applyRequired=true")})
    posted: list[httpx.Request] = []
    found, _ = asked_with(BUILTIN, answers, person=NAMED, posted=posted)
    assert found == Route(ACME_ASHBY)
    assert posted == []  # Built In was given nothing.


def test_built_in_is_given_the_name_and_email_when_the_employers_board_does_not_list_the_posting() -> None:
    state = {"saved": False}
    posted: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url == f"{BUILTIN}?handler=HandleSaveNewUser":
            posted.append(request)
            state["saved"] = True
            return httpx.Response(200, json={"status": "success"})
        if url == BUILTIN_ASKS:
            if state["saved"]:
                return redirect("https://acme.wd1.myworkdayjobs.com/Careers/job/NYC/AI-Engineer_R1")
            return redirect("/job/software-engineer/11967111?applyRequired=true")
        return httpx.Response(200 if "builtin.com" in url or "myworkdayjobs" in url else 404, text="<html></html>")

    async def go() -> Route:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await route(BUILTIN, {"*": "needs_you", "workday": "try"}, client, JOB, NAMED)

    found = asyncio.run(go())
    assert found == Route("https://acme.wd1.myworkdayjobs.com/Careers/job/NYC/AI-Engineer_R1")
    (sent,) = posted
    assert json.loads(sent.content) == {"firstName": "Ada", "lastName": "Lovelace", "email": "ada@example.com"}


def test_a_built_in_posting_that_wants_a_name_is_left_for_the_person_when_none_is_known_or_taken() -> None:
    answers = {BUILTIN_ASKS: redirect("/job/software-engineer/11967111?applyRequired=true")}
    found, asked = asked_with(BUILTIN, answers, person=None)
    assert found.stop == NEEDS_YOU and not any("HandleSaveNewUser" in url for url in asked)
    # Given and refused (or taken with no new answer): still the person's, never "no online form".
    found, _ = asked_with(BUILTIN, answers, person=NAMED)
    assert found.stop == NEEDS_YOU and "name and email" in found.words


PHENOM = """<html><script>phApp.ddo = {"jobDetail":{"data":{"job":{"title":"AI Engineer",
"applyUrl":"https:\\/\\/pwc.wd3.myworkdayjobs.com\\/US_Experienced_Careers\\/job\\/NY-New-York\\/AI-Engineer_777285WD-1?source=x"}}}}</script>
<a href="https://pwc.wd3.myworkdayjobs.com/US_Experienced_Careers">Returning Applicants</a></html>"""


def test_a_careers_page_says_where_its_apply_button_goes() -> None:
    page = "https://jobs-us.pwc.com/us/en/job/777285WD"
    assert apply_links(page, PHENOM) == ["https://pwc.wd3.myworkdayjobs.com/US_Experienced_Careers/job/NY-New-York/AI-Engineer_777285WD-1?source=x"]
    found, _ = asked_with(page, {page: httpx.Response(200, text=PHENOM, headers={"content-type": "text/html"})}, {"*": "needs_you", "workday": "try"})
    assert found == Route("https://pwc.wd3.myworkdayjobs.com/US_Experienced_Careers/job/NY-New-York/AI-Engineer_777285WD-1?source=x")


def test_a_greenhouse_board_embedded_in_a_company_page_is_applied_to_on_greenhouse() -> None:
    page = "https://www.bill.com/job?6265813004&gh_jid=6265813004"
    html = '<div id="grnhse_app"></div><script src="https://boards.greenhouse.io/embed/job_board/js?for=billcom"></script>'
    assert apply_links(page, html) == ["https://job-boards.greenhouse.io/billcom/jobs/6265813004"]
    html = '<script src="https://jobs.ashbyhq.com/acme/embed?version=2"></script>'
    assert apply_links("https://acme.example/careers?ashby_jid=9f2e", html) == ["https://jobs.ashbyhq.com/acme/9f2e"]
    html = '<iframe title="Apply" src="https://jobs.lever.co/acme/1a2b/apply?embed=true"></iframe>'
    assert apply_links("https://acme.example/careers/1", html) == ["https://jobs.lever.co/acme/1a2b/apply?embed=true"]


def test_a_careers_pages_own_apply_link_is_followed_to_the_form_it_redirects_to() -> None:
    page = "https://careers.boozallen.com/careers/JobDetail?jobId=132869"
    html = '<a class="button" href="https://careers.boozallen.com/careers/JobDetailApply?jobId=132869&amp;source=CWS-1"> Apply </a>'
    target = "https://bah.wd1.myworkdayjobs.com/BAH_Jobs/job/Arlington-VA/Agentic-AI-Engineer_R0253281"
    found, _ = asked_with(page, {
        page: httpx.Response(200, text=html),
        "https://careers.boozallen.com/careers/JobDetailApply?jobId=132869&source=CWS-1": redirect(target),
        target: httpx.Response(200, text="<html></html>"),
    }, {"*": "needs_you", "workday": "try"})
    assert found == Route(target)
    # A page that says nothing of where its button goes is opened as before.
    found, asked = asked_with("https://careers.acme.example/1", {"https://careers.acme.example/1": httpx.Response(200, text="<a href='/about'>About</a>")})
    assert found == Route("https://careers.acme.example/1") and asked == ["https://careers.acme.example/1"]


def test_a_successfactors_careers_page_is_left_for_the_person_unless_set() -> None:
    page = "https://careers.sunchemical.com/job/New-York-AI-Software-Engineer-NY-10001/1455556300/"
    html = ('<script src="https://performancemanager8.successfactors.com/verp/jquery.js"></script>'
            '<a class="btn apply" href="/talentcommunity/apply/1455556300/?locale=en_US">Apply now</a>')
    answers = {page: httpx.Response(200, text=html)}
    found, _ = asked_with(page, answers)
    assert found.stop == NEEDS_YOU and "SuccessFactors" in found.words
    assert asked_with(page, answers, {"*": "needs_you", "successfactors": "try"})[0] == Route(page)


def test_an_application_asks_the_boards_with_its_job_and_the_persons_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "cv.md").write_text("# Ada Lovelace\n\nEngineer\n", encoding="utf-8")
    seen: list[tuple[Any, ...]] = []

    async def routed(url: str, walled_sites: Any = NEEDS_YOU, client: Any = None, job: Any = None, person: Any = None) -> Route:
        seen.append((url, job, person))
        return Route(url, NEEDS_YOU, "left")

    monkeypatch.setattr(session_module, "route", routed)
    session = Session(tmp_path)
    session.store.set_answer("email", "ada@example.com")
    url = "https://jobicy.com/jobs/1-ai-engineer"
    session.store.add(Job(url, "Acme", "AI Engineer", "Rome", url, url, "Build"))
    item = session.store.get(url)
    assert item is not None
    asyncio.run(session.apply(item, lambda line: None))
    ((_, job, person),) = seen
    assert job.company == "Acme" and person == Person("Ada", "Lovelace", "ada@example.com")


@pytest.mark.parametrize("gone", [
    "https://careers.gofasti.com/?message=page-not-found",
    "https://careers.acme.example/404",
    "https://careers.acme.example/jobs/JobNotFound",
])
def test_a_careers_page_that_redirects_to_a_not_found_page_is_closed(gone: str) -> None:
    page = "https://careers.gofasti.com/job-application/6269309004?gh_jid=6269309004"
    found, _ = asked_with(page, {page: redirect(gone), gone: httpx.Response(200, text="<html>The page you are looking for</html>")})
    assert found.stop == CLOSED
    # A redirect to an ordinary page is no such sign.
    found, _ = asked_with(page, {page: redirect("https://careers.gofasti.com/"), "https://careers.gofasti.com/": httpx.Response(200, text="<html></html>")})
    assert found == Route(page)


def test_a_board_posting_that_redirects_to_a_missing_job_page_is_closed() -> None:
    himalayas = "https://himalayas.app/companies/nccdirect/jobs/ai-software-engineer-ii"
    gone = "https://himalayas.app/jobs?from=missing-job"
    found, _ = asked_with(himalayas, {himalayas: redirect(gone), gone: httpx.Response(200, text="<html></html>")}, job=None)
    assert found.stop == CLOSED


def test_an_eightfold_posting_goes_to_the_form_its_apply_button_names_or_is_left_for_the_person() -> None:
    page = "https://morganstanley.eightfold.ai/careers/job/549799478220"
    api = "https://morganstanley.eightfold.ai/api/apply/v2/jobs/549799478220"
    workday = "https://ms.wd5.myworkdayjobs.com/External/job/New-York/Senior-Java-Software-Engineer_PT-JR041827/apply?src=Eightfold"
    tries_workday = {"*": "needs_you", "workday": "try"}
    found, asked = asked_with(page, {api: httpx.Response(200, json={"id": 549799478220, "apply_redirect_url": workday})}, tries_workday)
    assert found == Route(workday) and asked[0] == api
    # Eightfold's own apply flow wants an account first (Microsoft's), and no try got through it: left for the person.
    page, api = "https://microsoft.eightfold.ai/careers/job/1970393556939574", "https://microsoft.eightfold.ai/api/apply/v2/jobs/1970393556939574"
    own = {api: httpx.Response(200, json={"id": 1970393556939574, "canonicalPositionUrl": "https://apply.careers.microsoft.com/careers/job/1970393556939574"})}
    found, _ = asked_with(page, own, tries_workday)
    assert found.stop == NEEDS_YOU and "Eightfold" in found.words and walled(page) == "Eightfold"
    assert asked_with(page, own, {"*": "needs_you", "eightfold": "try"})[0] == Route(page)
    # Gone: Eightfold answers 404 for its id.
    found, _ = asked_with(page, {api: httpx.Response(404, json={"message": "Job with ID 1970393556939574 not found"})}, tries_workday)
    assert found.stop == CLOSED


def test_eightfold_can_be_named_in_walled_sites(tmp_path: Path) -> None:
    (tmp_path / "aihawk.yaml").write_text("walled_sites: {eightfold: try}\n", encoding="utf-8")
    assert load_config(tmp_path).walled_sites["eightfold"] == "try"
