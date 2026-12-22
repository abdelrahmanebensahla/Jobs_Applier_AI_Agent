"""A whole form in one model call, on recorded copies of a Greenhouse, a Lever and an Ashby form in a real browser.

The browser here is Chromium driven by Playwright, behind the same tool calls the browser server answers (browser_type,
browser_select_option, browser_click, browser_upload_files, browser_press_key, browser_evaluate), with the server's refusals
where they matter: a hidden file input refuses a file, and a script may not change the page.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aihawk import apply as apply_module
from aihawk.apply import run_on_page
from aihawk.database import Job
from aihawk.quickfill import FORM_FIELDS, quick_fill, submit_control
from fakes import tool_call

async_api = pytest.importorskip("playwright.async_api")

FORMS = Path(__file__).parent / "forms"
CHROMIUM = "/opt/pw-browsers/chromium-1243/chrome-linux64/chrome"
CV = "# Ada Rossi\nada@example.org, +1 201 555 0142, Jersey City, NJ. linkedin.com/in/ada-rossi\nFive years of Python and SQL at Acme."
ANSWERS = "needs_sponsorship: no\nwork_authorization: Authorized to work in United States without visa sponsorship"

# What the scripted model answers, by a word of the field's label; a list's answer is one of its options.
REPLIES = {
    "first name": "Ada", "last name": "Rossi", "full name": "Ada Rossi", "name": "Ada Rossi", "email": "ada@example.org",
    "phone": "+1 201 555 0142", "linkedin": "linkedin.com/in/ada-rossi", "resume": "resume", "legally authorized": "Yes",
    "authorized to work": "Yes", "sponsorship": "No", "why do you want": "Your team builds billing systems — my field.",
    "gender": "Decline To Self Identify", "privacy": "yes", "hear about": "Company website", "languages": "Python | SQL",
    "current company": "Acme",
}


class Chromium:
    """The browser server's tools, answered by a Playwright page."""

    def __init__(self, page: Any) -> None:
        self.page = page
        self.calls: list[tuple[str, dict[str, Any]]] = []

    @staticmethod
    def said(text: str, error: bool = False) -> Any:
        return SimpleNamespace(isError=error, content=[SimpleNamespace(type="text", text=text)])

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        arguments = arguments or {}
        self.calls.append((name, arguments))
        page = self.page
        try:
            if name == "browser_evaluate":
                if re.search(r"\.(value|checked|selected)\s*=[^=]|\.click\(\)|dispatchEvent\(", arguments["expression"]):
                    return self.said("Acting on the page is refused: use browser_click or browser_type.", True)
                return self.said(json.dumps(await page.evaluate(arguments["expression"])))
            if name == "browser_type":
                await page.fill(arguments["selector"], arguments["text"], timeout=2000)
                return self.said(f"typed into {arguments['selector']}")
            if name == "browser_click":
                await page.click(arguments["selector"], timeout=2000)
                return self.said(f"clicked {arguments['selector']}")
            if name == "browser_select_option":
                await page.select_option(arguments["selector"], label=arguments["value"], timeout=2000)
                return self.said("selected")
            if name == "browser_press_key":
                await page.keyboard.press(arguments["key"])
                return self.said("pressed")
            if name == "browser_upload_files":
                element = page.locator(arguments["selector"])
                if await element.evaluate("el => el.tagName === 'INPUT' && el.type === 'file'"):
                    # As the browser server does: an input no pointer can aim at (hidden, or a 1px "visually hidden" one) refuses.
                    box = await element.bounding_box()
                    if not await element.is_visible() or not box or box["width"] <= 2 or box["height"] <= 2:
                        return self.said("This file input is hidden and refuses the file: pass the button that opens it.", True)
                    await element.set_input_files(arguments["paths"])
                else:
                    async with page.expect_file_chooser(timeout=2000) as chooser:
                        await element.click(timeout=2000)
                    await (await chooser.value).set_files(arguments["paths"])
                return self.said("attached 1 file")
            if name in ("browser_snapshot", "browser_read_text"):
                return self.said(await page.inner_text("body"))
            if name == "browser_read_html":
                return self.said(await page.content())
            if name == "browser_take_screenshot":
                return SimpleNamespace(isError=False, content=[SimpleNamespace(type="image", mimeType="image/png", data="UE5H")])
        except Exception as error:  # noqa: BLE001  A tool that fails answers with its error, as the server does.
            return self.said(f"{name} failed: {error}", True)
        return self.said("ok")


class Model:
    """A model for both kinds of call: the form's answers in one JSON (from REPLIES), and the agent's turns from a script."""

    def __init__(self, *turns: Any) -> None:
        self.turns = list(turns)
        self.requests: list[dict[str, Any]] = []

    async def complete(self, **request: Any) -> Any:
        self.requests.append(request)
        usage = SimpleNamespace(prompt_tokens=sum(len(str(m.get("content", ""))) for m in request["messages"]) // 4, completion_tokens=200, prompt_tokens_details=None)
        if request.get("response_format") and "one a line:" not in request["messages"][1]["content"]:
            content = json.dumps({"outcome": "submitted", "evidence": "Thank you for applying"})
            message = SimpleNamespace(content=content, tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)
        if request.get("response_format"):
            fields = [json.loads(line) for line in request["messages"][1]["content"].split("one a line:\n", 1)[1].splitlines()]
            answers = []
            for item in fields:
                label = item["label"].lower()
                reply = next((value for word, value in REPLIES.items() if word in label), "")
                if reply:
                    answers.append({"key": item["key"], "value": reply})
            content = json.dumps({"answers": answers, "blocked": ""})
            message = SimpleNamespace(content=content, tool_calls=None, model_dump=lambda **_: {"role": "assistant", "content": content})
            return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)
        step = self.turns.pop(0)
        calls = [{"id": call.id, "type": "function", "function": {"name": call.function.name, "arguments": call.function.arguments}} for call in step]
        message = SimpleNamespace(content=None, tool_calls=step, model_dump=lambda **_: {"role": "assistant", "content": None, "tool_calls": calls})
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)

    def agent_turns(self) -> int:
        return sum(bool(request.get("tools")) for request in self.requests)


async def on_form(name: str, work: Any) -> Any:
    async with async_api.async_playwright() as playwright:
        try:
            browser = await playwright.chromium.launch(executable_path=CHROMIUM if Path(CHROMIUM).exists() else None)
        except Exception as error:  # noqa: BLE001
            pytest.skip(f"no Chromium here: {error}")
        page = await browser.new_page()
        await page.goto((FORMS / f"{name}.html").as_uri())
        try:
            return await work(Chromium(page), page)
        finally:
            await browser.close()


@pytest.fixture(autouse=True)
def no_wait_after_a_send(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apply_module, "SEND_POLL_S", 0)
    monkeypatch.setattr(apply_module, "SEND_WAIT_S", 2)


@pytest.fixture
def cv_file(tmp_path: Path) -> Path:
    path = tmp_path / "ada-resume.pdf"
    path.write_bytes(b"%PDF-1.4 a CV")
    return path


def brief() -> str:
    return f"The job: Engineer at Acme\n\nThe CV:\n{CV}\n\nThe answers:\n{ANSWERS}"


def test_the_form_reads_with_its_labels_kinds_options_and_what_is_required() -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        return await page.evaluate(FORM_FIELDS)

    fields = asyncio.run(on_form("lever", work))
    by_label = {item["label"]: item for item in fields}
    assert by_label["Full name"]["kind"] == "text" and by_label["Full name"]["required"]
    assert by_label["How did you hear about us?"]["options"] == ["Company website", "LinkedIn", "Referral"]
    assert by_label["Are you authorized to work in the US?"]["kind"] == "radio"
    assert [option["label"] for option in by_label["Which languages do you use?"]["options"]] == ["Python", "Go", "SQL"]
    assert by_label["Resume/CV"]["kind"] == "file"


def test_a_lever_form_with_a_select_radios_and_boxes_is_filled_and_sent(cv_file: Path, tmp_path: Path) -> None:
    model = Model()

    async def work(browser: Chromium, page: Any) -> Any:
        job = Job("l", "Acme", "Backend Engineer", "NYC", "https://jobs.lever.co/acme/1", "https://jobs.lever.co/acme/1/apply", "")
        outcome = await run_on_page(browser, [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        state = await page.evaluate("""() => ({
            source: document.querySelector('#source').value,
            authorized: (document.querySelector('input[type=radio]:checked') || {}).value,
            languages: Array.from(document.querySelectorAll('input[type=checkbox]:checked')).map(el => el.value),
            resume: document.querySelector('input[type=file]').files.length,
            sent: document.body.dataset.sent || ''})""")
        return outcome, state

    outcome, state = asyncio.run(on_form("lever", work))
    # Every required field is known by rule, so no model is asked, and the optional boxes stay empty.
    assert state == {"source": "Company website", "authorized": "Yes", "languages": [], "resume": 1, "sent": "1"}
    assert model.agent_turns() == 0 and form_calls(model) == [] and outcome.status in ("submitted", "unconfirmed")


def test_an_ashby_form_hands_what_it_cannot_see_to_the_agent_with_the_rest_done(cv_file: Path, tmp_path: Path) -> None:
    model = Model(
        [tool_call("browser_click", "c1", selector=".yesno .yes")],
        [tool_call("finish_form", "c2", status="ready", summary="done", submit_selector="button[type=submit]", blocked_by="", made_account=False)],
    )

    async def work(browser: Chromium, page: Any) -> Any:
        job = Job("a", "Kira", "Software Engineer", "NYC", "https://jobs.ashbyhq.com/kira/1", "https://jobs.ashbyhq.com/kira/1/application", "")
        outcome = await run_on_page(browser, [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        state = await page.evaluate("""() => ({name: document.querySelector('#_systemfield_name').value,
            resume: document.querySelector('#_systemfield_resume').files.length,
            office: document.querySelector('.yesno').dataset.answer || '', sent: document.body.dataset.sent || ''})""")
        return outcome, state

    outcome, state = asyncio.run(on_form("ashby", work))
    assert state == {"name": "Ada Rossi", "resume": 1, "office": "Yes", "sent": "1"}
    # The agent was told what was done, and took two turns where it took eight on this form before.
    handed = next(request for request in model.requests if request.get("tools"))["messages"][1]["content"]
    assert "AIHawk has already filled this form" in handed and "- Name: Ada Rossi" in handed
    assert model.agent_turns() == 2 and outcome.steps == 3


def test_on_a_site_with_no_script_the_agent_fills_a_page_in_one_call_and_does_the_rest(cv_file: Path, tmp_path: Path) -> None:
    model = Model(
        [tool_call("fill_page", "c1")],
        [tool_call("browser_click", "c2", selector=".yesno .yes")],
        [tool_call("finish_form", "c3", status="ready", summary="done", submit_selector="button[type=submit]", blocked_by="", made_account=False)],
    )

    async def work(browser: Chromium, page: Any) -> Any:
        address = "https://acme.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/1"
        outcome = await run_on_page(browser, [], model, "m", Job("o", "Acme", "Engineer", "NYC", address, address, ""), CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        state = await page.evaluate("""() => ({name: document.querySelector('#_systemfield_name').value,
            resume: document.querySelector('#_systemfield_resume').files.length,
            office: document.querySelector('.yesno').dataset.answer || '', sent: document.body.dataset.sent || ''})""")
        return outcome, state

    outcome, state = asyncio.run(on_form("ashby", work))
    assert state == {"name": "Ada Rossi", "resume": 1, "office": "Yes", "sent": "1"} and outcome.status == "submitted"
    asked = [request for request in model.requests if request.get("tools")]
    assert "fill_page" in {tool["function"]["name"] for tool in asked[0]["tools"]} and "call fill_page first" in asked[0]["messages"][0]["content"]
    told = next(message["content"] for message in asked[1]["messages"] if message["role"] == "tool")
    assert "- Name: Ada Rossi" in told and "still to do" in told


def test_a_page_filled_for_one_entry_of_several_says_which_to_the_model(cv_file: Path, tmp_path: Path) -> None:
    model = Model()

    async def work(browser: Chromium, page: Any) -> Any:
        await page.set_content("<label>Employer*<input id=e required></label>")
        return await quick_fill(browser, model, "m", "brief\n\nThis page is for one entry of several, and only this one: second job", cv_file)  # type: ignore[arg-type]

    asyncio.run(on_form("ashby", work))
    assert "only this one: second job" in form_calls(model)[0]["messages"][1]["content"]


def test_a_page_with_no_form_is_the_agents_from_the_start(cv_file: Path) -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        await page.set_content("<html><body><h1>This job is no longer available</h1></body></html>")
        return await quick_fill(browser, Model(), "m", brief(), cv_file), await submit_control(browser)

    assert asyncio.run(on_form("lever", work)) == (None, "")


def test_quick_vendors_only() -> None:
    from aihawk.quickfill import QUICK_VENDORS

    assert {"greenhouse", "lever", "ashby"} <= QUICK_VENDORS
    assert "workday" in QUICK_VENDORS and "oracle" not in QUICK_VENDORS
    assert apply_module.QUICK_VENDORS is QUICK_VENDORS


def form_calls(model: Model) -> list[dict[str, Any]]:
    return [request for request in model.requests if request.get("response_format") and "one a line:" in request["messages"][1]["content"]]


def test_standard_fields_are_filled_by_rule_and_a_form_with_nothing_else_required_asks_no_model(cv_file: Path, tmp_path: Path) -> None:
    # Name, email, phone, LinkedIn, the CV, work authorization, sponsorship, gender, consent: all known. The optional "why us"
    # is left empty rather than paid for.
    model = Model()

    async def work(browser: Chromium, page: Any) -> Any:
        job = Job("g", "Faropoint", "Software Engineer", "NYC", "https://job-boards.greenhouse.io/faropoint/jobs/1", "https://job-boards.greenhouse.io/faropoint/jobs/1", "")
        outcome = await run_on_page(browser, [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
        values = await page.evaluate("""() => Object.fromEntries(Array.from(document.querySelectorAll('input, textarea'))
            .filter(el => el.name).map(el => [el.name, el.type === 'checkbox' ? String(el.checked) : el.type === 'file' ? Array.from(el.files).map(f => f.name).join() : el.value]))""")
        return outcome, values, await page.evaluate("document.body.dataset.sent || ''")

    _, values, sent = asyncio.run(on_form("greenhouse", work))
    assert (values["first_name"], values["last_name"], values["email"], values["phone"]) == ("Ada", "Rossi", "ada@example.org", "+1 201 555 0142")
    assert values["question_1"] == "linkedin.com/in/ada-rossi" and values["resume"] == "ada-resume.pdf"
    assert (values["question_2"], values["question_3"], values["gender"], values["consent"]) == ("Yes", "No", "Decline To Self Identify", "true")
    assert values["question_4"] == ""
    assert sent == "1" and form_calls(model) == [] and model.agent_turns() == 0


REQUIRED_QUESTION = """<script>
  const area = document.querySelector('#question_4');
  area.required = true;
  area.closest('form') && area.labels[0].insertAdjacentHTML('beforeend', '<span>*</span>');
  document.querySelector('label[for=question_4]').insertAdjacentHTML('afterend',
    '<label for="years">How many years of Python experience do you have?<span>*</span></label><input id="years" name="years" required>');
</script>"""


def test_the_model_is_asked_only_what_is_left_and_its_answer_is_reused_on_the_next_form(cv_file: Path, tmp_path: Path) -> None:
    from aihawk.known import MEMORY
    from aihawk.store import Store

    store = Store(tmp_path / "jobs.db")
    REPLIES["years of python"] = "5"

    async def apply_once(company: str, job_id: str) -> tuple[Model, dict[str, str]]:
        model = Model()

        async def work(browser: Chromium, page: Any) -> Any:
            await page.add_script_tag(content=REQUIRED_QUESTION.split("<script>")[1].split("</script>")[0])
            job = Job(job_id, company, "Software Engineer", "NYC", f"https://job-boards.greenhouse.io/{company}/jobs/1", f"https://job-boards.greenhouse.io/{company}/jobs/1", "")
            token = MEMORY.set(store)
            try:
                outcome = await run_on_page(browser, [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png")  # type: ignore[arg-type]
            finally:
                MEMORY.reset(token)
            store.settle_learned(job_id, outcome.status in ("submitted", "unconfirmed"))
            return await page.evaluate("({years: document.querySelector('#years').value, why: document.querySelector('#question_4').value})")

        return model, await on_form("greenhouse", work)

    try:
        model, values = asyncio.run(apply_once("Faropoint", "g1"))
        asked = form_calls(model)
        assert len(asked) == 1
        fields = asked[0]["messages"][1]["content"].split("one a line:\n", 1)[1].splitlines()
        # Only the two questions no rule answers; none of the standard fields.
        assert {json.loads(line)["label"] for line in fields} == {"Why do you want to work at Faropoint?", "How many years of Python experience do you have?"}
        assert values == {"years": "5", "why": "Your team builds billing systems, my field."}
        assert {item.question for item in store.learned()} == {"Why do you want to work at Faropoint?", "How many years of Python experience do you have?"}

        # The next company: the years come from the first form; the "why us" is written again, with the first one as a draft.
        model, values = asyncio.run(apply_once("Kira", "g2"))
        asked = form_calls(model)
        assert len(asked) == 1
        fields = [json.loads(line) for line in asked[0]["messages"][1]["content"].split("one a line:\n", 1)[1].splitlines()]
        assert [item["label"] for item in fields] == ["Why do you want to work at Faropoint?"]
        assert fields[0]["earlier"] == ["Your team builds billing systems, my field."]
        assert values["years"] == "5"
    finally:
        del REPLIES["years of python"]
        store.close()
