"""What forms that were not sent teach: traces, partial scripts, lessons per site, field recipes, and the reports (aihawk.improve)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from aihawk import apply as apply_module
from aihawk import improve, quickfill
from aihawk import replay as replay_module
from aihawk.apply import run_on_page
from aihawk.database import Job
from aihawk.replay import BOOK, Control, Entry, Page, Script
from aihawk.store import NOTE_DROPPED_AT, TRACES_KEPT, Store
from fakes import tool_call

SITE = "careers.example.org"
CV = "# Ada Rossi\nada@example.org, +1 201 555 0142, Jersey City, NJ.\nFive years of Python."
ANSWERS = "email: ada@example.org\nphone: +1 201 555 0142\nfirst_name: Ada\nlast_name: Rossi"


@pytest.fixture(autouse=True)
def quick_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apply_module, "SEND_POLL_S", 0)
    monkeypatch.setattr(apply_module, "SEND_WAIT_S", 2)
    monkeypatch.setattr(replay_module, "PAGE_SETTLE_S", 0)


def script(pages: int, partial: bool = True, site: str = SITE) -> Script:
    shown = [Page(("full name", "email"), (Entry("Full name", "text", "rule"),), Control("Next"))]
    shown += [Page((f"question {n}",), (Entry(f"Question {n}", "text", "agent", "yes"),), Control("Next")) for n in range(2, pages + 1)]
    return Script(site, tuple(shown), Control("" if partial else "Submit"))


# Partial scripts.
def test_a_partial_script_is_kept_at_once_and_replaced_only_by_one_that_goes_further(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    assert store.keep_partial(script(1)) == "kept"
    assert store.keep_partial(script(1)) == ""
    assert store.keep_partial(script(2)) == "improved"
    [kept] = store.scripts(SITE)
    assert kept.partial and len(kept.pages) == 2


def test_a_whole_script_wins_over_a_partial_one_and_clears_it(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    store.keep_partial(script(2))
    store.keep_script("job-1", script(1, partial=False))
    store.settle_scripts("job-1", sent=True)
    assert [s.partial for s in store.scripts(SITE)] == [False]
    # And a site with a whole script keeps no partial one of the same first page.
    assert store.keep_partial(script(3)) == ""


def test_a_partial_script_leaves_the_form_to_the_agent_where_it_ends() -> None:
    assert script(1).partial and not script(1, partial=False).partial


# Traces.
def test_a_trace_keeps_nothing_of_the_person() -> None:
    trace = improve.trace_of(
        "Stopped at the phone field for ada@example.org", "refused_by_form", "https://careers.example.org/apply?email=ada@example.org",
        [("Full name", "Email")], [{"label": "Phone", "kind": "text", "required": True, "now": "+1 201 555 0142"}],
        "Phone (Enter a valid number)", ["browser_type {\"text\": \"hunter2\"} -> typed"], {"email": "ada@example.org", "phone": "+1 201 555 0142"},
        secrets=("hunter2",),
    )
    text = json.dumps(trace)
    assert "ada@example.org" not in text and "201 555" not in text and "hunter2" not in text
    assert trace["fields"] == [{"label": "Phone", "kind": "text", "required": True, "filled": True}]
    assert improve.cause_of("refused_by_form", trace["invalid"]) == "refused_by_form: phone"
    assert improve.cause_of("stuck", "", [{"label": "Country", "required": True, "now": ""}]) == "stuck: country left empty"


def test_a_site_keeps_its_latest_traces_only(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    for n in range(TRACES_KEPT + 5):
        store.add_trace(f"job-{n}", SITE, "other", "blocked", "stuck", "stuck", 6, {"n": n})
    traces = store.traces(site=SITE)
    assert len(traces) == TRACES_KEPT and traces[0]["body"] == {"n": TRACES_KEPT + 4}


# Lessons.
def test_lessons_are_scored_and_dropped_when_they_keep_failing(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    assert store.add_notes(SITE, ["Pick the country from the list.", "Pick the country from the list."]) == 1
    [(note_id, _)] = store.notes(SITE)
    for n in range(NOTE_DROPPED_AT):
        store.used_notes(f"job-{n}", [note_id])
        dropped = store.settle_notes(f"job-{n}", sent=False, form_fault=True)
    assert dropped == 1 and store.notes(SITE) == []


def test_a_lesson_that_helped_is_kept_through_failures(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    store.add_notes(SITE, ["Next stays disabled until the terms box is ticked."])
    [(note_id, _)] = store.notes(SITE)
    for n in range(NOTE_DROPPED_AT + 1):
        store.used_notes(f"sent-{n}", [note_id])
        store.settle_notes(f"sent-{n}", sent=True)
    for n in range(NOTE_DROPPED_AT):
        store.used_notes(f"fail-{n}", [note_id])
        store.settle_notes(f"fail-{n}", sent=False, form_fault=True)
    assert len(store.notes(SITE)) == 1


def test_lessons_are_cleaned_and_anything_personal_is_left_out() -> None:
    class Client:
        async def complete(self, **request: Any) -> Any:
            content = json.dumps({"lessons": [
                "Pick the country from the list \u2014 typing it is ignored.", "Use ada@example.org as the email.", "Call +1 201 555 0142.",
            ]})
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))], usage=None)

    notes = asyncio.run(improve.lessons(Client(), "deepseek/deepseek-flash", SITE, {"reason": "stuck", "fields": [], "pages": []}))
    assert notes == ["Pick the country from the list, typing it is ignored."]


def test_a_lesson_call_that_fails_teaches_nothing() -> None:
    class Broken:
        async def complete(self, **request: Any) -> Any:
            raise RuntimeError("down")

    assert asyncio.run(improve.lessons(Broken(), "m", SITE, {})) == []


def test_lessons_reach_the_agent_as_guidance() -> None:
    assert "- Tick the terms box first." in improve.notes_guidance([(1, "Tick the terms box first.")])
    assert improve.notes_guidance([]) == ""


# Field recipes.
class Book:
    def __init__(self, known: str = "") -> None:
        self.known, self.went = known, []

    def recipe(self, sig: str, kind: str) -> str:
        return self.known

    def recipe_went(self, sig: str, kind: str, strategy: str, worked: bool) -> None:
        self.went.append((strategy, worked))


def test_a_dropdown_tries_the_other_ways_when_its_own_does_not_take_and_keeps_the_one_that_did(monkeypatch: pytest.MonkeyPatch) -> None:
    tried: list[str] = []

    async def way(name: str, session: Any, item: Any, value: str, pick: str = "") -> tuple[str, int]:
        tried.append(name)
        return value, 0

    holds = iter([False, True])

    async def shown(session: Any, item: Any, text: str) -> bool:
        return next(holds)

    monkeypatch.setattr(quickfill, "_choice_way", way)
    monkeypatch.setattr(quickfill, "_holds", shown)
    book = Book()
    token = quickfill.RECIPES.set(book)
    try:
        done = asyncio.run(quickfill._fill_choice(None, {"kind": "choice", "sig": "input|combobox|list||||", "selector": "#c"}, "Canada"))
    finally:
        quickfill.RECIPES.reset(token)
    assert done == ("Canada", 0)
    # Never Enter in a box that was not read as searching on it: it sends the form.
    assert tried == ["type_pick", "menu"]
    assert book.went == [("type_pick", False), ("menu", True)]


def test_the_way_learned_on_a_markup_goes_first(monkeypatch: pytest.MonkeyPatch) -> None:
    tried: list[str] = []

    async def way(name: str, session: Any, item: Any, value: str, pick: str = "") -> tuple[str, int]:
        tried.append(name)
        return value, 0

    async def shown(session: Any, item: Any, text: str) -> bool:
        return True

    monkeypatch.setattr(quickfill, "_choice_way", way)
    monkeypatch.setattr(quickfill, "_holds", shown)
    token = quickfill.RECIPES.set(Book("menu"))
    try:
        asyncio.run(quickfill._fill_choice(None, {"kind": "choice", "sig": "button|||listbox|||", "selector": "#c"}, "Canada"))
    finally:
        quickfill.RECIPES.reset(token)
    assert tried == ["menu"]


def test_with_no_recipe_book_a_dropdown_is_filled_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    tried: list[str] = []

    async def way(name: str, session: Any, item: Any, value: str, pick: str = "") -> tuple[str, int]:
        tried.append(name)
        return "", 0

    monkeypatch.setattr(quickfill, "_choice_way", way)
    assert asyncio.run(quickfill._fill_choice(None, {"kind": "choice", "search": True, "sig": "x"}, "Canada")) == ("", 0)
    assert tried == ["search_enter"]


def test_the_store_keeps_the_way_that_works_more_than_it_fails(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    store.recipe_went("sig", "choice", "menu", False)
    assert store.recipe("sig", "choice") == ""
    store.recipe_went("sig", "choice", "search_enter", True)
    store.recipe_went("sig", "choice", "search_enter", True)
    assert store.recipe("sig", "choice") == "search_enter" and store.recipe_count() == 1


# Reports.
def test_failures_scorecard_and_briefs(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    assert "No failed form" in improve.failures(store)
    assert "No application" in improve.scorecard(store)
    body = improve.trace_of("stuck on step 2", "stuck", "https://acme.wd1.myworkdayjobs.com/x", [("Email",)], [], "", ["browser_click -> ok"], {})
    for n in range(3):
        store.add_trace(f"job-{n}", "workday", "workday", "blocked", "stuck", "stuck: country left empty", 9, body)
    store.add_trace("job-9", SITE, "other", "blocked", "too_long", "too_long", 400, body)
    store.add_application_cost("run", "job-0", "acme.wd1.myworkdayjobs.com", "workday", "blocked", "stuck", 9, (90_000, 10_000, 2_000), 0.01)
    store.add_application_cost("run", "job-8", "acme.wd1.myworkdayjobs.com", "workday", "submitted", "", 5, (40_000, 10_000, 1_000), 0.01)
    assert "3  workday: stuck: country left empty" in improve.failures(store)
    card = improve.scorecard(store)
    assert "workday" in card and "50%" in card and "3 traces" in card
    report = improve.improve(store, tmp_path / "improve", briefs=1)
    assert "1. workday: stuck: country left empty, 3 form(s), 27 turns spent" in report
    [brief] = list((tmp_path / "improve").iterdir())
    text = brief.read_text(encoding="utf-8")
    assert "# Fix brief: workday, stuck: country left empty" in text and "Page 1 it got through: Email" in text


def test_forget_wipes_a_site(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    store.keep_partial(script(1))
    store.add_notes(SITE, ["A lesson."])
    store.add_trace("job-1", SITE, "other", "blocked", "stuck", "stuck", 6, {})
    assert store.forget_site(SITE) == 3
    assert store.learned_counts() == {}


def test_the_cli_prints_the_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aihawk.cli import main

    monkeypatch.setenv("AIHAWK_HOME", str(tmp_path))
    monkeypatch.setattr("aihawk.cli.default_home", lambda: tmp_path)
    result = CliRunner().invoke(main, ["--failures", "--bench", "--improve"])
    assert result.exit_code == 0, result.output
    assert "No failed form" in result.output and "No application" in result.output


# The whole loop in a real browser: a form that fails on its second page leaves a trace and its first page as a partial
# script; the next form there gets through the first page with no model, and the agent starts on the second.
FORM = """<!doctype html><title>Careers</title><body>
<form id="one"><label>Full name * <input id="name" required></label><label>Preferred code editor * <input id="editor" required></label>
<button type="button" id="next" onclick="document.getElementById('one').hidden = true; document.getElementById('two').hidden = false;">Next</button></form>
<form id="two" hidden><label>Security clearance number * <input id="clearance" required></label>
<button type="submit">Submit application</button></form>
<script>
document.getElementById('two').addEventListener('submit', event => {
  event.preventDefault();
  document.body.dataset.sent = JSON.stringify({name: document.getElementById('name').value, editor: document.getElementById('editor').value,
    clearance: document.getElementById('clearance').value});
  document.getElementById('two').remove();
  document.body.insertAdjacentHTML('beforeend', '<h1>Thank you for applying</h1>');
});
</script></body>"""


def test_a_failed_form_leaves_a_trace_and_its_first_page_for_the_next_form(tmp_path: Path) -> None:
    from test_quick_fill import Chromium, Model, async_api

    cv_file = tmp_path / "ada-rossi.pdf"
    cv_file.write_bytes(b"%PDF-1.4 cv")
    (tmp_path / "careers.html").write_text(FORM, encoding="utf-8")
    store = Store(tmp_path / "jobs.db")

    async def apply(job_id: str, model: Model) -> tuple[Any, dict[str, str]]:
        async with async_api.async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no Chromium here: {error}")
            page = await browser.new_page()
            await page.goto((tmp_path / "careers.html").as_uri())
            job = Job(job_id, "Acme", "Data Engineer", "Remote", f"https://{SITE}/jobs/1", f"https://{SITE}/jobs/1", "Build billing.")
            scripted = BOOK.set(store)
            try:
                outcome = await run_on_page(Chromium(page), [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
            finally:
                BOOK.reset(scripted)
            store.settle_scripts(job_id, outcome.status == "submitted", outcome.reason in replay_module.FORM_FAULTS)
            sent = await page.evaluate("document.body.dataset.sent || '{}'")
            await browser.close()
            return outcome, json.loads(sent)

    first = Model(
        [tool_call("browser_type", "a1", selector="#name", text="Ada Rossi"), tool_call("browser_type", "a2", selector="#editor", text="Neovim")],
        [tool_call("browser_click", "a3", selector="#next")],
        [tool_call("finish_form", "a4", status="blocked", summary="The form wants a clearance number the CV does not give.", blocked_by="other")],
    )
    outcome, _ = asyncio.run(apply("job-1", first))
    assert outcome.status == "blocked" and outcome.trace is not None
    assert outcome.trace["pages"] == [["Full name", "Preferred code editor"]]
    assert outcome.trace["fields"][0]["label"] == "Security clearance number" and outcome.trace["fields"][0]["required"]
    assert outcome.trace["cause"] == "other: security clearance number"
    assert outcome.trace["fields"][0]["sig"].startswith("input|")
    assert "Ada Rossi" not in json.dumps(outcome.trace)
    [partial] = store.scripts(SITE)
    assert partial.partial and [page.go for page in partial.pages] == [Control("Next")]

    second = Model(
        [tool_call("browser_type", "b1", selector="#clearance", text="12345")],
        [tool_call("finish_form", "b2", status="ready", summary="Done.", submit_selector="button[type=submit]")],
    )
    outcome, sent = asyncio.run(apply("job-2", second))
    assert outcome.status == "submitted"
    assert sent == {"name": "Ada Rossi", "editor": "Neovim", "clearance": "12345"}
    # The agent started on the second page, told what the replay had done.
    told = second.requests[0]["messages"][1]["content"]
    assert "Preferred code editor: Neovim" in told
    # The whole form, sent, takes the place of the partial script.
    assert [(s.partial, len(s.pages)) for s in store.scripts(SITE)] == [(False, 2)]
