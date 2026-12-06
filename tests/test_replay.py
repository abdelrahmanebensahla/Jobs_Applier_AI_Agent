"""A form the agent filled on a site with no fill script, kept and filled again with no model (aihawk.replay)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from aihawk import apply as apply_module
from aihawk import replay as replay_module
from aihawk.apply import run_on_page
from aihawk.database import Job
from aihawk.known import MEMORY, Known
from aihawk.replay import BOOK, Control, Entry, Page, Script, entry_of
from aihawk.store import Store
from fakes import tool_call

CV = "# Ada Rossi\nada@example.org, +1 201 555 0142, Jersey City, NJ.\nFive years of Python and SQL at Initech."
ANSWERS = "needs_sponsorship: no\nwork_authorization: Authorized to work in United States without visa sponsorship"
SITE = "careers.example.org"

# A company's own careers page: the posting, whose "Apply now" shows the form in its place; the form sends itself by script and
# thanks the candidate. Nothing on it is a vendor's, so no driver knows it.
PAGE = """<!doctype html><title>Careers</title><body>
<div id="posting"><h1>Data Engineer</h1><p>Acme builds billing systems.</p>
<a href="#" id="go" onclick="document.getElementById('posting').hidden = true; document.getElementById('form').hidden = false; return false;">Apply now</a></div>
<form id="form" hidden>
<label>Full name * <input id="name" required></label>
<label>Email * <input id="email" required></label>
<label>Preferred code editor * <input id="editor" required></label>
<label for="years">Years of Python *</label> <select id="years" required><option value="">Choose</option><option>1-2</option><option>3-5</option><option>6+</option></select>
<fieldset><legend>Are you legally authorized to work in the United States? *</legend>
<label><input type="radio" name="auth" value="Yes"> Yes</label><label><input type="radio" name="auth" value="No"> No</label></fieldset>
<label>Why do you want to join Acme? <textarea id="why"></textarea></label>
<label>Resume * <input id="resume" type="file" required></label>
<button type="submit">Submit application</button>
</form>
<script>
document.getElementById('form').addEventListener('submit', event => {
  event.preventDefault();
  const value = id => document.getElementById(id).value;
  const auth = document.querySelector('input[name=auth]:checked');
  document.body.dataset.sent = JSON.stringify({name: value('name'), email: value('email'), editor: value('editor'), years: value('years'),
    auth: auth ? auth.value : '', why: value('why'), resume: document.getElementById('resume').files.length});
  document.getElementById('form').remove();
  document.body.insertAdjacentHTML('beforeend', '<h1>Thank you for applying</h1>');
});
</script></body>"""

# What the agent does on the first form there: every field, as a model would, then the send control named.
AGENT = [
    [tool_call("browser_click", "c1", selector="#go")],
    [
        tool_call("browser_type", "c2", selector="#name", text="Ada Rossi"),
        tool_call("browser_type", "c3", selector="#email", text="ada@example.org"),
        tool_call("browser_type", "c4", selector="#editor", text="Neovim"),
        tool_call("browser_select_option", "c5", selector="#years", value="3-5"),
        tool_call("browser_click", "c6", selector="input[name=auth][value=Yes]"),
        tool_call("browser_type", "c7", selector="#why", text="Acme's billing work is what I do best."),
    ],
    [tool_call("browser_upload_files", "c8", selector="#resume", paths=["CV"])],
    [tool_call("finish_form", "c9", status="ready", summary="All filled.", submit_selector="button[type=submit]")],
]


@pytest.fixture(autouse=True)
def quick_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apply_module, "SEND_POLL_S", 0)
    monkeypatch.setattr(apply_module, "SEND_WAIT_S", 2)
    monkeypatch.setattr(replay_module, "PAGE_SETTLE_S", 0)


def known() -> Known:
    return Known({"needs_sponsorship": "no", "work_authorization": "Authorized to work in United States"}, CV, "Acme", "Data Engineer")


# What a script keeps of each field.
def test_a_script_keeps_where_each_answer_comes_from_and_no_more(tmp_path: Path) -> None:
    cv = tmp_path / "ada-rossi.pdf"
    have = known()
    kept = {
        label: entry_of({"label": label, "kind": kind, "now": now, **({"options": [{"label": "Yes"}, {"label": "No"}]} if kind == "radio" else {})}, have, cv)
        for label, kind, now in (
            ("Email", "text", "ada@example.org"),
            ("Preferred code editor", "text", "Neovim"),
            ("Will you now or in the future require visa sponsorship?", "radio", "No"),
            ("Do you hold a security clearance or work permit for Canada?", "radio", "Yes"),
            ("Why do you want to join Acme?", "textarea", "Your billing systems."),
            ("Anything else?", "textarea", "I have shipped billing at Acme before."),
            ("Desired salary", "text", "120000"),
            ("Resume", "file", "ada-rossi.pdf"),
            ("Photo", "file", "me.jpg"),
            ("I agree to the privacy notice", "checkbox", "yes"),
        )
    }
    assert kept["Email"] == Entry("Email", "text", "rule")
    assert kept["Preferred code editor"] == Entry("Preferred code editor", "text", "agent", "Neovim")
    # Sponsorship from the answers only: by rule, never with a value of its own; a work right the answers do not settle, never.
    assert kept["Will you now or in the future require visa sponsorship?"] == Entry("Will you now or in the future require visa sponsorship?", "radio", "rule")
    assert kept["Do you hold a security clearance or work permit for Canada?"] is None
    # Nothing written for one company, nothing that names it, nothing that goes stale, no file but the CV.
    assert kept["Why do you want to join Acme?"] is None
    assert kept["Anything else?"] is None
    assert kept["Desired salary"] is None
    assert kept["Resume"] == Entry("Resume", "file", "cv")
    assert kept["Photo"] is None
    assert kept["I agree to the privacy notice"] == Entry("I agree to the privacy notice", "checkbox", "agent", "yes")


def script(shape: str = "full name") -> Script:
    return Script(SITE, (Page((shape,), (Entry("Full name", "text", "rule"),)),), Control("Submit application"))


def test_a_script_is_kept_only_once_its_form_was_sent(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    store.keep_script("job-1", script())
    assert store.scripts(SITE) == []
    assert store.settle_scripts("job-1", sent=False) == ""
    store.keep_script("job-2", script())
    assert store.settle_scripts("job-2", sent=True) == "kept"
    [kept] = store.scripts(SITE)
    assert (kept.successes, kept.pages, kept.submit) == (1, script().pages, Control("Submit application"))
    # A second sent form of the same shape improves the one kept, rather than keeping two.
    store.keep_script("job-3", script())
    assert store.settle_scripts("job-3", sent=True) == "improved"
    assert [item.successes for item in store.scripts(SITE)] == [2]
    # Nothing pending outlives the app: a form never settled is dropped on the next start.
    store.keep_script("job-4", script("another"))
    store.close()
    assert [item.shape for item in Store(tmp_path / "jobs.db").scripts(SITE)] == ["full name"]


def test_a_replayed_script_is_set_aside_after_two_failures_in_a_row(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    store.keep_script("job-1", script())
    store.settle_scripts("job-1", sent=True)
    [kept] = store.scripts(SITE)
    # A captcha or a busy site says nothing about the script.
    store.used_script("job-2", kept.id)
    assert store.settle_scripts("job-2", sent=False, form_fault=False) == ""
    store.used_script("job-3", kept.id)
    assert store.settle_scripts("job-3", sent=False, form_fault=True) == ""
    # A success between two failures starts the count again.
    store.used_script("job-4", kept.id)
    assert store.settle_scripts("job-4", sent=True) == "improved"
    store.used_script("job-5", kept.id)
    store.settle_scripts("job-5", sent=False, form_fault=True)
    store.used_script("job-6", kept.id)
    assert store.settle_scripts("job-6", sent=False, form_fault=True) == "demoted"
    assert store.scripts(SITE) == []
    # The agent's next sent form there makes it anew.
    store.keep_script("job-7", script())
    assert store.settle_scripts("job-7", sent=True) == "improved"
    assert [item.failures for item in store.scripts(SITE)] == [0]


def test_a_question_answered_twice_on_one_form_is_learned_once(tmp_path: Path) -> None:
    from aihawk.known import Learned

    store = Store(tmp_path / "jobs.db")
    store.learn("job-1", [Learned("Preferred code editor", "Neovim")])
    store.learn("job-1", [Learned("Preferred code editor", "Vim"), Learned("Years of Python", "3-5", "select")])
    store.settle_learned("job-1", True)
    assert [(item.question, item.answer) for item in store.learned()] == [("Years of Python", "3-5"), ("Preferred code editor", "Neovim")]


# The whole loop, on a real page in Chromium.
def test_the_agents_sent_form_is_filled_again_with_no_model(tmp_path: Path) -> None:
    from test_quick_fill import Chromium, Model, async_api

    cv_file = tmp_path / "ada-rossi.pdf"
    cv_file.write_bytes(b"%PDF-1.4 cv")
    (tmp_path / "careers.html").write_text(PAGE, encoding="utf-8")
    store = Store(tmp_path / "jobs.db")
    turns = [[tool_call(call.function.name, call.id, **{**json.loads(call.function.arguments), **({"paths": [str(cv_file)]} if "paths" in call.function.arguments else {})}) for call in step] for step in AGENT]

    async def apply(job_id: str, model: Model) -> tuple[str, dict[str, str]]:
        async with async_api.async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no Chromium here: {error}")
            page = await browser.new_page()
            await page.goto((tmp_path / "careers.html").as_uri())
            job = Job(job_id, "Acme", "Data Engineer", "Remote", f"https://{SITE}/jobs/1", f"https://{SITE}/jobs/1", "Build billing.")
            remembered, scripted = MEMORY.set(store), BOOK.set(store)
            try:
                outcome = await run_on_page(Chromium(page), [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
            finally:
                MEMORY.reset(remembered)
                BOOK.reset(scripted)
            store.settle_learned(job_id, outcome.status in ("submitted", "unconfirmed"))
            store.settle_scripts(job_id, outcome.status == "submitted")
            sent = await page.evaluate("document.body.dataset.sent || '{}'")
            await browser.close()
            return outcome.status, json.loads(sent)

    first = Model(*turns)
    status, sent = asyncio.run(apply("job-1", first))
    assert status == "submitted"
    assert first.agent_turns() == len(AGENT)
    [kept] = store.scripts(SITE)
    assert [page.go for page in kept.pages] == [Control("Apply now", "link"), None]
    entries = {entry.label: entry for entry in kept.pages[1].entries}
    assert entries["Preferred code editor"] == Entry("Preferred code editor", "text", "agent", "Neovim")
    assert entries["Years of Python"] == Entry("Years of Python", "select", "agent", "3-5")
    assert entries["Are you legally authorized to work in the United States?"].source == "rule"
    assert entries["Resume"].source == "cv"
    assert "Why do you want to join Acme?" not in entries
    # The agent's answers are kept for later forms, as the quick pass's are; the one written for Acme only as a draft.
    assert {item.question: item.tailored for item in store.learned()} == {
        "Preferred code editor": False, "Years of Python": False, "Why do you want to join Acme?": True,
    }

    # The next form there: no agent turn at all, only the check of the page after the send.
    second = Model()
    status, sent = asyncio.run(apply("job-2", second))
    assert status == "submitted"
    assert second.agent_turns() == 0
    assert sent == {"name": "Ada Rossi", "email": "ada@example.org", "editor": "Neovim", "years": "3-5", "auth": "Yes", "why": "", "resume": 1}
    assert [item.successes for item in store.scripts(SITE)] == [2]


def test_a_form_the_script_does_not_cover_goes_to_the_agent_with_what_is_left(tmp_path: Path) -> None:
    from test_quick_fill import Chromium, Model, async_api

    cv_file = tmp_path / "ada-rossi.pdf"
    cv_file.write_bytes(b"%PDF-1.4 cv")
    # The same site, a question the script never met: required, so the agent is told about it and nothing else.
    (tmp_path / "careers.html").write_text(PAGE.replace("<label>Why do you want", '<label>Favourite SQL database * <input id="db" required></label>\n<label>Why do you want'), encoding="utf-8")
    store = Store(tmp_path / "jobs.db")
    store.keep_script("job-0", Script(SITE, (
        # The form's file input, hidden under the posting, is read there too: as the agent's own run noted it.
        Page(("resume",), (), Control("Apply now", "link")),
        Page(("full name", "email", "preferred code editor"), (Entry("Full name", "text", "rule"), Entry("Preferred code editor", "text", "agent", "Neovim"),
             Entry("Years of Python", "select", "agent", "3-5"), Entry("Resume", "file", "cv"))),
    ), Control("Submit application")))
    store.settle_scripts("job-0", sent=True)
    model = Model(
        [tool_call("browser_click", "a1", selector="input[name=auth][value=Yes]"), tool_call("browser_type", "a2", selector="#db", text="Postgres")],
        [tool_call("finish_form", "a3", status="ready", summary="Done.", submit_selector="button[type=submit]")],
    )

    async def apply() -> tuple[str, dict[str, str]]:
        async with async_api.async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no Chromium here: {error}")
            page = await browser.new_page()
            await page.goto((tmp_path / "careers.html").as_uri())
            job = Job("job-1", "Acme", "Data Engineer", "Remote", f"https://{SITE}/jobs/1", f"https://{SITE}/jobs/1", "Build billing.")
            scripted = BOOK.set(store)
            try:
                # The answers here say nothing of the right to work: the radio button is the agent's.
                outcome = await run_on_page(Chromium(page), [], model, "m", job, CV, "", cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
            finally:
                BOOK.reset(scripted)
            store.settle_scripts("job-1", outcome.status == "submitted")
            sent = await page.evaluate("document.body.dataset.sent || '{}'")
            await browser.close()
            return outcome.status, json.loads(sent)

    status, sent = asyncio.run(apply())
    assert status == "submitted"
    told = next(request for request in model.requests if request.get("tools"))["messages"][1]["content"]
    assert "Still to do:\n- Are you legally authorized to work in the United States?\n- Favourite SQL database" in told
    assert "- Preferred code editor: Neovim" in told
    assert model.agent_turns() == 2
    assert (sent["editor"], sent["years"], sent["auth"], sent["resume"]) == ("Neovim", "3-5", "Yes", 1)
    # The replayed script came out of it better: it now knows the new question too.
    [kept] = store.scripts(SITE)
    assert kept.successes == 2
    assert "favourite sql database" in kept.pages[1].labels
