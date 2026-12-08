"""A site with no script of its own borrows one: from a site on the same vendor's app, else from one with the same layout."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from aihawk import apply as apply_module
from aihawk import replay as replay_module
from aihawk.apply import run_on_page
from aihawk.database import Job
from aihawk.known import MEMORY
from aihawk.replay import BOOK
from aihawk.store import Store
from fakes import tool_call
from test_replay import AGENT, ANSWERS, CV, PAGE

ON_PHENOM = PAGE.replace("<title>Careers</title>", '<title>Careers</title><meta name="generator" content="Phenom People">')
# The same form shown at once, with no posting before it: its first page is the form's own labels.
OPEN_FORM = PAGE.replace('<div id="posting">', '<div id="posting" hidden>').replace('<form id="form" hidden>', '<form id="form">')
OPEN_AGENT = AGENT[1:]


@pytest.fixture(autouse=True)
def quick_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apply_module, "SEND_POLL_S", 0)
    monkeypatch.setattr(apply_module, "SEND_WAIT_S", 2)
    monkeypatch.setattr(replay_module, "PAGE_SETTLE_S", 0)


def applier(tmp_path: Path, store: Store):
    from test_quick_fill import Chromium, async_api

    cv_file = tmp_path / "ada-rossi.pdf"
    cv_file.write_bytes(b"%PDF-1.4 cv")

    def turns(steps: list) -> list:
        return [[tool_call(call.function.name, call.id, **{**json.loads(call.function.arguments), **({"paths": [str(cv_file)]} if "paths" in call.function.arguments else {})}) for call in step] for step in steps]

    async def apply(page_html: str, host: str, job_id: str, model) -> tuple[str, dict[str, str]]:
        (tmp_path / f"{job_id}.html").write_text(page_html, encoding="utf-8")
        async with async_api.async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no Chromium here: {error}")
            page = await browser.new_page()
            await page.goto((tmp_path / f"{job_id}.html").as_uri())
            job = Job(job_id, "Acme", "Data Engineer", "Remote", f"https://{host}/jobs/1", f"https://{host}/jobs/1", "Build billing.")
            remembered, scripted = MEMORY.set(store), BOOK.set(store)
            try:
                outcome = await run_on_page(Chromium(page), [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / f"{job_id}.png")  # type: ignore[arg-type]
            finally:
                MEMORY.reset(remembered)
                BOOK.reset(scripted)
            store.settle_learned(job_id, outcome.status in ("submitted", "unconfirmed"))
            store.settle_scripts(job_id, outcome.status == "submitted")
            sent = await page.evaluate("document.body.dataset.sent || '{}'")
            await browser.close()
            return outcome.status, json.loads(sent)

    return apply, turns


def test_a_company_site_on_a_vendors_app_borrows_the_script_another_site_on_it_left(tmp_path: Path) -> None:
    from test_quick_fill import Model

    store = Store(tmp_path / "jobs.db")
    apply, turns = applier(tmp_path, store)
    status, _ = asyncio.run(apply(ON_PHENOM, "careers.acme.example", "job-1", Model(*turns(AGENT))))
    assert status == "submitted"
    [first] = store.scripts("careers.acme.example")
    assert first.family == "phenom"

    model = Model()
    status, sent = asyncio.run(apply(ON_PHENOM, "jobs.globex.example", "job-2", model))
    assert status == "submitted" and model.agent_turns() == 0
    assert (sent["editor"], sent["years"]) == ("Neovim", "3-5")
    # The borrowed one is counted a success where it came from, and the new site keeps a script of its own.
    assert [script.successes for script in store.scripts("careers.acme.example")] == [2]
    assert [script.family for script in store.scripts("jobs.globex.example")] == ["phenom"]


def test_a_site_borrows_by_layout_only_when_most_of_its_labels_are_the_same(tmp_path: Path) -> None:
    from test_quick_fill import Model

    store = Store(tmp_path / "jobs.db")
    apply, turns = applier(tmp_path, store)
    assert asyncio.run(apply(OPEN_FORM, "careers.acme.example", "job-1", Model(*turns(OPEN_AGENT))))[0] == "submitted"
    assert store.scripts("careers.acme.example")[0].family == ""

    model = Model()
    status, sent = asyncio.run(apply(OPEN_FORM, "jobs.initrode.example", "job-2", model))
    assert status == "submitted" and model.agent_turns() == 0
    assert sent["editor"] == "Neovim"

    # A form that shares too little with it is the agent's.
    other = OPEN_FORM.replace("Preferred code editor", "Favourite colour").replace("Years of Python", "Shoe size").replace("Full name", "Nickname")
    agent = Model(*turns([[tool_call("finish_form", "x", status="blocked", blocked_by="other", summary="mine", submit_selector="", made_account=False)]]))
    asyncio.run(apply(other, "hr.umbrella.example", "job-3", agent))
    assert agent.agent_turns() == 1
