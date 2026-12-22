"""Forms whose fields were misread on live sites: Manatal's untied labels and see-through CV input, and React Select's choice."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aihawk import quickfill
from aihawk.apply import Report, _invalid_fields, _Patient, _went_anyway, submit_and_verify
from aihawk.drivers import driver_for
from aihawk.known import Known, answers_from
from aihawk.quickfill import read_fields
from aihawk.replay import Control, Entry, Page, Script, replay
from test_quick_fill import ANSWERS, CV, Chromium, on_form


class AsTheServer(Chromium):
    """The stand-in with the browser server's own refusal of a file input a pointer sees nothing of."""

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        if name == "browser_upload_files":
            element = self.page.locator((arguments or {})["selector"])
            if await element.evaluate("el => el.tagName === 'INPUT' && parseFloat(getComputedStyle(el).opacity) <= 0.01"):
                return SimpleNamespace(isError=True, structuredContent=None, content=[SimpleNamespace(
                    type="text", text="#field103 is a hidden file input, and no label on the page opens it.")])
        result = await super().call_tool(name, arguments)
        result.structuredContent = None
        return result


@pytest.fixture
def cv_file(tmp_path: Path) -> Path:
    path = tmp_path / "ada-resume.pdf"
    path.write_bytes(b"%PDF-1.4 a CV")
    return path


def known() -> Known:
    return Known(answers_from(ANSWERS), CV, "Acme", "Backend Engineer")


def test_a_label_tied_to_no_field_names_the_field_after_it_before_and_after_the_cv_is_attached(cv_file: Path) -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        before = await read_fields(browser)
        await page.set_input_files("#field103", str(cv_file))
        return before, await read_fields(browser)

    before, after = asyncio.run(on_form("manatal_live", work))
    assert [(item["label"], item["kind"], item["required"]) for item in before] == [
        ("Full name", "text", True), ("Email", "text", True), ("Resume", "file", True), ("Notes", "textarea", False)]
    assert [item["label"] for item in after] == [item["label"] for item in before], "the file's name is no label"
    assert before[2]["opener"] and after[2]["now"] == cv_file.name


def test_a_script_attaches_the_cv_to_a_see_through_input(cv_file: Path) -> None:
    script = Script("careers-page.com", (Page(("full name", "email", "resume", "notes"), (Entry("old-cv.pdf", "file", "cv"),)),), Control("Apply"))

    async def work(browser: Chromium, page: Any) -> Any:
        filled = await replay(AsTheServer(page), script, known(), cv_file)
        return filled, await page.evaluate("Array.from(document.querySelector('#field103').files).map(f => f.name)"), await page.evaluate("document.body.dataset.sent || ''")

    filled, files, sent = asyncio.run(on_form("manatal_live", work))
    assert files == [cv_file.name] and filled.ready and filled.left == [] and sent == ""


def test_the_agents_upload_to_a_see_through_input_goes_through_its_box(cv_file: Path) -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        result = await _Patient(AsTheServer(page)).call_tool("browser_upload_files", {"selector": "#field103", "paths": [str(cv_file)]})  # type: ignore[arg-type]
        return result.isError, await page.evaluate("document.querySelector('#field103').files.length")

    assert asyncio.run(on_form("manatal_live", work)) == (False, 1)


def test_fields_marked_is_invalid_are_named_as_the_person_reads_them() -> None:
    async def work(browser: Chromium, page: Any) -> Any:
        await page.click("button[type=submit]")
        return await _invalid_fields(browser)  # type: ignore[arg-type]

    said = asyncio.run(on_form("manatal_live", work))
    assert [part.split(" (")[0] for part in said.split("; ")] == ["Full name", "Email", "Resume"]


@pytest.mark.parametrize(("address", "status"), [("https://job-boards.greenhouse.io/acme/jobs/1/confirmation", "submitted"), ("https://job-boards.greenhouse.io/acme/jobs/1", None)])
def test_a_form_on_its_confirmation_page_before_it_was_finished_is_not_listed_as_unsent(address: str, status: str | None, tmp_path: Path) -> None:
    class There(Chromium):
        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
            return self.said(json.dumps({"url": address}))

    outcome = asyncio.run(_went_anyway(There(None), driver_for("greenhouse"), Report("blocked", "The form is gone."), tmp_path / "shot.png", SimpleNamespace(note=lambda line: None)))  # type: ignore[arg-type]
    assert (outcome and outcome.status) == status and (outcome is None or "may lack" in outcome.summary)


class Book:
    def __init__(self) -> None:
        self.went: list[tuple[str, bool]] = []

    def recipe(self, sig: str, kind: str) -> str:
        return ""

    def recipe_went(self, sig: str, kind: str, strategy: str, worked: bool) -> None:
        self.went.append((strategy, worked))


def fill_dropdown(value: str) -> tuple[Any, list[tuple[str, bool]], Any]:
    book = Book()

    async def work(browser: Chromium, page: Any) -> Any:
        [item] = await read_fields(browser)
        assert item["now"] == "" and item["options"] == ["Yes", "No"]
        token = quickfill.RECIPES.set(book)
        try:
            done = await quickfill._fill_choice(browser, item, value)
        finally:
            quickfill.RECIPES.reset(token)
        [after] = await read_fields(browser, open_lists=False)
        return done, after["now"], await page.evaluate("document.body.dataset.sent || ''")

    done, now, sent = asyncio.run(on_form("react_select", work))
    return done, book.went, (now, sent)


def test_a_react_select_shows_its_choice_so_the_first_way_counts_as_worked() -> None:
    done, went, after = fill_dropdown("No")
    assert done == ("No", 2) and went == [("type_pick", True)] and after == ("No", "")


def test_an_answer_no_option_names_never_sends_the_form() -> None:
    done, went, (_, sent) = fill_dropdown("Maybe")
    assert done == ("", 0) and not any(worked for _, worked in went) and sent == ""


def test_a_send_control_that_cannot_be_clicked_gives_way_to_the_one_the_page_shows(tmp_path: Path) -> None:
    class HiddenFirst(Chromium):
        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
            if name == "browser_click" and (arguments or {}).get("selector") == "#hidden":
                return self.said("Page.click: '#hidden' not actionable in 15s after 290 attempts. Last reason: missing visible", True)
            return await super().call_tool(name, arguments)

    class Says:
        async def complete(self, **request: Any) -> Any:
            content = '{"outcome": "submitted", "evidence": "Thank you"}'
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))], usage=None)

    async def work(browser: Chromium, page: Any) -> Any:
        for field in ("#field101", "#field102"):
            await page.fill(field, "x")
        await page.set_input_files("#field103", str(__file__))
        outcome = await submit_and_verify(HiddenFirst(page), Says(), "m", "#hidden", "done", "", tmp_path / "shot.png")  # type: ignore[arg-type]
        return outcome.status, await page.evaluate("document.body.dataset.sent || ''")

    assert asyncio.run(on_form("manatal_live", work)) == ("submitted", "1")
