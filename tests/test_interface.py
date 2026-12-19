"""The refreshed screen: pasting into any field, the filters, selecting a page, the preview, the theme and the new settings."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual import events
from textual.widgets import Input, Static

from aihawk import clipboard
from aihawk.config import load_config
from aihawk.database import Job
from aihawk.screens import Help, PasteInput, Settings, TextPrompt, score_bar
from aihawk.tui import AIHawk
from test_tui import companies, home, last_line  # noqa: F401  fixtures

JOBS = (
    ("g1", "Green One", "Python Engineer", "Remote, Italy", "https://boards.greenhouse.io/one/jobs/1", 4.4),
    ("l1", "Lever One", "Data Engineer", "Milan", "https://jobs.lever.co/one/1", 3.6),
    ("g2", "Green Two", "Python Developer", "Rome", "https://job-boards.greenhouse.io/two/jobs/2", 3.0),
    ("c1", "Own Site", "Engineer", "Milan", "https://careers.example.com/1", 2.0),
)


def stocked(folder: Path) -> AIHawk:
    app = AIHawk(folder)
    store = app.session.store
    for job_id, company, title, place, url, score in JOBS:
        store.add(Job(job_id, company, title, place, url, url, "A posting about Python."))
        store.set_score(job_id, score)
    app.start = lambda: None  # type: ignore[method-assign]
    app.keep_ahead = lambda: None  # type: ignore[method-assign]
    return app


def test_a_paste_is_one_clean_line_and_a_list_is_joined_with_commas() -> None:
    assert clipboard.cleaned("\n  sk-abc123  \n") == "sk-abc123"
    assert clipboard.cleaned('"C:\\Users\\me\\cv.pdf"') == "C:\\Users\\me\\cv.pdf"
    assert clipboard.cleaned("Milan\r\nRome\n\nRemote", ", ") == "Milan, Rome, Remote"
    assert clipboard.cleaned('say "hi" now') == 'say "hi" now'


def test_ctrl_v_pastes_the_computer_s_clipboard_and_a_terminal_paste_keeps_every_line(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(clipboard, "read", lambda: "\nsk-from-the-browser\n")

    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            app.push_screen(TextPrompt("Paste your key", password=True))
            await pilot.pause()
            field = app.screen.query_one(Input)
            assert isinstance(field, PasteInput)
            await pilot.press("ctrl+v")
            assert field.value == "sk-from-the-browser"
            field.value = ""
            # Textual's own paste kept only the first line, here an empty one: nothing came in.
            field.post_message(events.Paste("\n  sk-second\n"))
            await pilot.pause()
            assert field.value == "sk-second"
            await pilot.press("ctrl+u")
            assert field.value == ""
            await pilot.press("escape")
            app.push_screen(TextPrompt("Where", joiner=", "))
            await pilot.pause()
            field = app.screen.query_one(Input)
            field.post_message(events.Paste("Milan\nRome\n"))
            await pilot.pause()
            assert field.value == "Milan, Rome"

    asyncio.run(run())


def test_the_filters_combine_and_x_clears_them(home: Path) -> None:  # noqa: F811
    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            app.pages = [["g1", "l1", "g2", "c1"]]
            app.refresh_jobs()
            app.text = "python"
            app.apply_filters()
            await pilot.pause()
            assert companies(app) == ["Green One", "Green Two"]
            assert app.query_one("#filters").display
            app.min_score = 3.5
            app.apply_filters()
            assert companies(app) == ["Green One"]
            assert '"python"' in str(app.query_one("#count", Static).render())
            app.text, app.min_score, app.remote = "", None, True
            app.apply_filters()
            assert companies(app) == ["Green One"]
            app.remote, app.status = False, "untried"
            app.selected.add("l1")
            app.apply_filters()
            assert companies(app) == ["Green One", "Green Two", "Own Site"]
            app.status = "selected"
            app.apply_filters()
            assert companies(app) == ["Lever One"]
            await pilot.press("x")
            await pilot.pause()
            assert companies(app) == ["Green One", "Lever One", "Green Two", "Own Site"] and not app.narrowed()
            assert not app.query_one("#filters").display

    asyncio.run(run())


def test_slash_searches_from_the_list(home: Path) -> None:  # noqa: F811
    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            app.pages = [["g1", "l1", "g2", "c1"]]
            app.refresh_jobs()
            await pilot.press("slash")
            await pilot.pause()
            assert isinstance(app.screen, TextPrompt)
            await pilot.press(*"lever", "enter")
            await pilot.pause()
            assert companies(app) == ["Lever One"]
            assert "Press x for every job" in last_line(app)

    asyncio.run(run())


def test_the_filters_screen_sets_the_lowest_score(home: Path) -> None:  # noqa: F811
    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            app.pages = [["g1", "l1", "g2", "c1"]]
            app.refresh_jobs()
            app.edit_filters()
            await pilot.pause()
            assert isinstance(app.screen, Settings)
            await pilot.press("down", "enter")
            await pilot.pause()
            assert isinstance(app.screen, TextPrompt)
            await pilot.press("9", "enter")
            await pilot.pause()
            assert isinstance(app.screen, TextPrompt)  # 9 is refused in the dialog, which stays open
            app.screen.query_one(Input).value = ""
            await pilot.press("3", "enter")
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert app.min_score == 3.0 and companies(app) == ["Green One", "Lever One", "Green Two"]

    asyncio.run(run())


def test_ctrl_a_selects_the_page_s_untried_jobs_and_again_none(home: Path) -> None:  # noqa: F811
    async def run() -> None:
        app = stocked(home)
        app.session.store.set_status("c1", "submitted", "sent")
        async with app.run_test(size=(140, 40)) as pilot:
            app.pages = [["g1", "l1", "g2", "c1"]]
            app.refresh_jobs()
            await pilot.press("ctrl+a")
            assert app.selected == {"g1", "l1", "g2"}
            await pilot.press("ctrl+a")
            assert app.selected == set()

    asyncio.run(run())


def test_the_preview_stands_beside_the_list_on_a_wide_screen_and_p_toggles_it(home: Path) -> None:  # noqa: F811
    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(170, 40)) as pilot:
            app.pages = [["g1", "l1", "g2", "c1"]]
            app.refresh_jobs()
            await pilot.pause()
            assert app.query_one("#preview-box").display
            assert "Python Engineer" in str(app.query_one("#preview", Static).render())
            await pilot.press("down")
            await pilot.pause()
            assert "Data Engineer" in str(app.query_one("#preview", Static).render())
            await pilot.press("p")
            await pilot.pause()
            assert not app.query_one("#preview-box").display
        app = stocked(home)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert not app.query_one("#preview-box").display
            await pilot.press("p")
            await pilot.pause()
            assert app.query_one("#preview-box").display

    asyncio.run(run())


def test_question_mark_lists_the_keys(home: Path) -> None:  # noqa: F811
    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("question_mark")
            await pilot.pause()
            assert isinstance(app.screen, Help)
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, Help)

    asyncio.run(run())


def test_settings_cycle_the_theme_and_the_vision_and_save_new_numbers_and_models(home: Path) -> None:  # noqa: F811
    async def run() -> None:
        app = stocked(home)
        async with app.run_test(size=(140, 40)) as pilot:
            assert app.theme == "hawk"
            app.settings()
            await pilot.pause()
            keys = [key for key, _, _ in app.setting_rows()]

            async def choose(key: str) -> None:
                table = app.screen.query_one("#settings")
                table.move_cursor(row=keys.index(key))  # type: ignore[attr-defined]
                await pilot.press("enter")
                await pilot.pause()

            await choose("theme")
            assert app.theme == "hawk-light" and load_config(home).theme == "hawk-light"
            await choose("vision")
            assert load_config(home).vision is False
            await choose("review_minutes")
            assert isinstance(app.screen, TextPrompt) and app.screen.query_one(Input).value == "15"
            app.screen.query_one(Input).value = "30"
            await pilot.press("enter")
            await pilot.pause()
            assert load_config(home).review_minutes == 30
            await choose("decision_model")
            app.screen.query_one(Input).value = "not a model"
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, TextPrompt)
            app.screen.query_one(Input).value = "anthropic/claude-haiku-5-5"
            await pilot.press("enter")
            await pilot.pause()
            assert load_config(home).decision_model == "anthropic/claude-haiku-5-5"

    asyncio.run(run())


def test_the_score_bar_fills_from_one_to_five() -> None:
    assert score_bar(1.0) == "▱▱▱▱▱" and score_bar(5.0) == "▰▰▰▰▰" and score_bar(3.0) == "▰▰▰▱▱"
