"""F5 looks for new jobs, f narrows the list to one application site, and auto-approve sends filled forms without the review."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import DataTable, Static

from aihawk.config import ConfigError, load_config
from aihawk.database import Job
from aihawk.profile import save_setting
from aihawk.screens import Choice, Confirm, SendBatch, Settings
from aihawk.store import Stored
from aihawk.tui import AIHawk, site_key
from test_tui import companies, home, last_line, resume, scripted_app, settle  # noqa: F401  fixtures

SITES = (
    ("g1", "Green One", "https://boards.greenhouse.io/one/jobs/1", 4.0),
    ("l1", "Lever One", "https://jobs.lever.co/one/1", 3.5),
    ("g2", "Green Two", "https://job-boards.greenhouse.io/two/jobs/2", 3.0),
    ("c1", "Own Site", "https://careers.example.com/1", 2.0),
)


def stocked(folder: Path) -> AIHawk:
    app = AIHawk(folder)
    store = app.session.store
    for job_id, company, url, score in SITES:
        store.add(Job(job_id, company, "Engineer", "Milan", url, url, "d"))
        store.set_score(job_id, score)
    app.start = lambda: None  # type: ignore[method-assign]
    app.keep_ahead = lambda: None  # type: ignore[method-assign]
    return app


def test_a_job_s_site_is_its_form_s_vendor_and_a_company_s_own_site_is_other() -> None:
    def stored(url: str, apply_url: str = "") -> Stored:
        return Stored(Job("x", "Co", "T", "L", url, apply_url, ""), "scored", 1.0, None)

    assert site_key(stored("https://x", "https://boards.greenhouse.io/a/jobs/1")) == "greenhouse"
    assert site_key(stored("https://jobs.lever.co/a/1")) == "lever"
    assert site_key(stored("https://careers.example.com/1")) == "other"


def test_f_narrows_the_list_to_one_site_from_the_stored_links_and_asks_no_model(home: Path) -> None:  # noqa: F811
    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            app.pages = [["g1", "l1", "g2", "c1"]]
            app.refresh_jobs()
            app.choose_site()
            await pilot.pause()
            assert isinstance(app.screen, Choice)
            # Every site first, then the sites by how many jobs they have, a company's own site after the vendors.
            assert [label for _, label in app.screen.options] == ["Every site (4)", "Greenhouse (2)", "Lever (1)", "Company sites (1)"]
            await pilot.press("down", "enter")
            await pilot.pause()
            assert companies(app) == ["Green One", "Green Two"]
            assert "Greenhouse: page 1 of 1" in str(app.query_one("#count", Static).render())
            # No more pages of the site: said, and nothing is scored for it.
            app.turn(1)
            assert "No more Greenhouse jobs" in last_line(app)
            app.choose_site()
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert companies(app) == ["Green One", "Lever One", "Green Two", "Own Site"] and app.site is None

    asyncio.run(run())


def test_a_site_with_more_than_a_page_of_jobs_turns_its_own_pages(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    import aihawk.tui as tui_module

    monkeypatch.setattr(tui_module, "PAGE", 2)

    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            app.pages = [["g1", "l1"], ["g2", "c1"]]
            app.show_site("greenhouse")
            await pilot.pause()
            assert companies(app) == ["Green One", "Green Two"]
            monkeypatch.setattr(tui_module, "PAGE", 1)
            app.show_site("greenhouse")
            app.turn(1)
            await pilot.pause()
            assert companies(app) == ["Green Two"] and app.view_page == 1

    asyncio.run(run())


def test_f5_brings_new_jobs_scores_them_and_makes_the_pages_again(home: Path, resume: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    async def run() -> None:
        app = scripted_app(home, resume)
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(pilot, app)
            assert companies(app) == ["Bestco", "Lowly", "Noplugin"]
            synced: list[bool] = []

            async def sync(*_: Any) -> None:
                synced.append(True)

            async def find() -> int:
                # A posting published since the list was made: the model is sure of Bestco, as before.
                url = "https://jobs.lever.co/bestco/9"
                return app.session.store.add_all([Job("new", "Bestco", "Staff Python Engineer", "Milan", url, url, "A posting.")])

            monkeypatch.setattr(app.session, "sync", sync)
            monkeypatch.setattr(app.session, "find", find)
            await pilot.press("f5")
            for _ in range(100):
                await pilot.pause(0.05)
                if not any(worker.group == "refresh" and not worker.is_finished for worker in app.workers):
                    break
            assert synced
            assert "Staff Python Engineer" in [str(app.query_one(DataTable).get_row_at(row)[3]) for row in range(app.query_one(DataTable).row_count)]
            assert last_line(app) == "1 new job found."

    asyncio.run(run())


def test_f5_while_the_jobs_still_come_says_they_show_up_as_they_arrive(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            monkeypatch.setattr(app.session.library, "complete", lambda: False)
            app.action_refresh_listings()
            await pilot.pause()
            assert "still coming" in last_line(app)

    asyncio.run(run())


def test_auto_approve_is_off_unless_turned_on_and_then_no_form_waits_for_review(tmp_path: Path) -> None:
    config = load_config(tmp_path)
    assert config.auto_approve is False and config.review_wait == 15
    save_setting(config, "auto_approve", "on")
    config = load_config(tmp_path)
    assert config.auto_approve is True and config.review_wait == 0 and config.review_minutes == 15
    save_setting(config, "auto_approve", "off")
    assert load_config(tmp_path).auto_approve is False
    (tmp_path / "aihawk.yaml").write_text("auto_approve: maybe\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="auto_approve"):
        load_config(tmp_path)


def test_settings_turn_auto_approve_on_after_one_question_and_the_batch_question_says_so(home: Path) -> None:  # noqa: F811
    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            app.settings()
            await pilot.pause()
            assert isinstance(app.screen, Settings)
            keys = [key for key, _, _ in app.setting_rows()]
            for _ in range(keys.index("auto_approve")):
                await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, Confirm)
            await pilot.press("enter")
            await pilot.pause()
            assert app.session.config.auto_approve
            await pilot.press("escape")
            await pilot.pause()
            batch = SendBatch([app.session.store.get("g1")], auto=True)  # type: ignore[list-item]
            app.push_screen(batch)
            await pilot.pause()
            words = " ".join(str(widget.render()) for widget in batch.query(Static))
            assert "auto-approve is on" in words

    asyncio.run(run())


def test_with_auto_approve_on_the_application_gets_no_review_wait(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    import aihawk.session as session_module

    save_setting(load_config(home), "auto_approve", "on")
    app = AIHawk(home)
    seen: list[int] = []

    async def apply_to_job(*args: Any) -> Any:
        seen.append(args[-3])
        raise RuntimeError("stop here")

    monkeypatch.setattr(session_module, "apply_to_job", apply_to_job)
    store = app.session.store
    url = "https://boards.greenhouse.io/one/jobs/1"
    store.add(Job("g1", "Green One", "Engineer", "Milan", url, url, "d"))
    app.session._own_cv = lambda: home / "cv.pdf"  # type: ignore[method-assign]
    (home / "cv.pdf").write_bytes(b"%PDF-1.4")
    (home / "cv.md").write_text("# Ada", encoding="utf-8")
    item = store.get("g1")
    assert item is not None
    asyncio.run(app.session.apply(item, lambda line: None))
    assert seen == [0]
    app.session.close()


def test_settings_change_how_many_windows_run_at_once_and_refuse_a_number_out_of_range(home: Path) -> None:  # noqa: F811
    from aihawk.screens import TextPrompt
    from aihawk.tui import window_count

    assert window_count("3") is None and window_count("") is None
    assert window_count("0") and window_count("9") and window_count("two")

    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            app.settings()
            await pilot.pause()
            keys = [key for key, _, _ in app.setting_rows()]
            for _ in range(keys.index("max_browsers")):
                await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, TextPrompt)
            app.screen.query_one("Input").value = ""  # type: ignore[attr-defined]
            await pilot.press("2", "enter")
            await pilot.pause()
            assert app.session.config.max_browsers == 2 and load_config(home).max_browsers == 2
            assert app.session.windows_for(5) <= 2

    asyncio.run(run())


def test_headless_is_off_unless_turned_on_and_only_the_applications_browser_hides(tmp_path: Path) -> None:
    from aihawk.apply import server_parameters

    config = load_config(tmp_path)
    assert config.headless is False
    save_setting(config, "headless", "on")
    assert load_config(tmp_path).headless is True
    assert server_parameters(tmp_path, tmp_path, headless=True).env["STEALTHFOX_HEADLESS"] == "1"
    # A sign-in or the recorder starts the server with no word on it: its window shows.
    assert server_parameters(tmp_path, tmp_path).env["STEALTHFOX_HEADLESS"] == "0"


def test_with_headless_on_the_application_is_started_headless(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    import aihawk.session as session_module

    save_setting(load_config(home), "headless", "on")
    app = AIHawk(home)
    seen: list[bool] = []

    async def apply_to_job(*args: Any) -> Any:
        seen.append(args[-1])
        raise RuntimeError("stop here")

    monkeypatch.setattr(session_module, "apply_to_job", apply_to_job)
    store = app.session.store
    url = "https://boards.greenhouse.io/one/jobs/1"
    store.add(Job("g1", "Green One", "Engineer", "Milan", url, url, "d"))
    app.session._own_cv = lambda: home / "cv.pdf"  # type: ignore[method-assign]
    (home / "cv.pdf").write_bytes(b"%PDF-1.4")
    (home / "cv.md").write_text("# Ada", encoding="utf-8")
    item = store.get("g1")
    assert item is not None
    asyncio.run(app.session.apply(item, lambda line: None))
    assert seen == [True]
    app.session.close()


def test_a_refresh_that_fails_says_why_and_keeps_the_details(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from aihawk import errors
    from aihawk.library import LibraryError

    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:

            async def sync(*_: Any) -> None:
                raise LibraryError("Cannot save the jobs on this computer (PermissionError: in use). Close other AIHawk windows, then try again.")

            monkeypatch.setattr(app.session, "sync", sync)
            monkeypatch.setattr(app.session.library, "complete", lambda: True)
            app.action_refresh_listings()
            for _ in range(40):
                await pilot.pause(0.05)
                if "refresh failed" in last_line(app):
                    break
            assert last_line(app).startswith("The refresh failed: Cannot save the jobs on this computer")
            assert errors.LOG in last_line(app)

    asyncio.run(run())
