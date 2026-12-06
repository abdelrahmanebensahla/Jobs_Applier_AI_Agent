"""Several windows apply at once, each to its own job and on its own copy of the profile: never more than max_browsers, the free
memory or the site rules allow, and each application counts its own model calls."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aihawk import session as session_module
from aihawk.apply import Outcome
from aihawk.config import ConfigError, load_config
from aihawk.database import Job
from aihawk.llm import SPEND
from aihawk.session import Session, room_for
from aihawk.store import Stored

CV = "# Ada Rossi\nPython.\n"


def stored(company: str, url: str) -> Stored:
    return Stored(Job(url, company, "Engineer", "Rome", url, url, "Build things"), "scored", 4.0, None)


LEVER = [stored(f"Lever{n}", f"https://jobs.lever.co/firm{n}/{n}") for n in range(3)]
OWN = [stored(f"Own{n}", f"https://careers.own{n}.example/{n}") for n in range(6)]


class Windows:
    """apply_to_job, scripted: each call waits for its job's gate, and the most at once, the profiles and the jobs are kept."""

    def __init__(self, outcomes: dict[str, Outcome] | None = None, hold: float = 0.05) -> None:
        self.open: list[str] = []
        self.most = 0
        self.order: list[str] = []
        self.profiles: dict[str, Path] = {}
        self.together: list[set[str]] = []
        self.outcomes = outcomes or {}
        self.hold = hold

    async def __call__(self, client: Any, model: str, job: Job, cv: str, answers: str, cv_file: Path, data_dir: Path, profile: Path, *rest: Any) -> Outcome:
        self.order.append(job.company)
        self.profiles[job.company] = profile
        self.open.append(job.company)
        self.most = max(self.most, len(self.open))
        self.together.append(set(self.open))
        await asyncio.sleep(self.hold)
        self.open.remove(job.company)
        return self.outcomes.get(job.company, Outcome("submitted", "ok"))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "cv.md").write_text(CV, encoding="utf-8")
    monkeypatch.setattr(Session, "_cv_for", lambda self, item: tmp_path / "cv.md")
    monkeypatch.setattr(session_module, "free_memory_mb", lambda: None)
    return tmp_path


def send(home: Path, items: list[Stored], windows: Windows, monkeypatch: pytest.MonkeyPatch, setting: str = "") -> tuple[Session, list[tuple[Stored, Outcome]], list[tuple[int, str, int]]]:
    if setting:
        (home / "aihawk.yaml").write_text(setting, encoding="utf-8")
    monkeypatch.setattr(session_module, "apply_to_job", windows)
    session = Session(home)
    session._client = SimpleNamespace()  # type: ignore[assignment]
    session.store.add_all([item.job for item in items])
    items = [session.store.get(item.job.id) for item in items]  # type: ignore[misc]
    begun: list[tuple[int, str, int]] = []
    results = asyncio.run(session.send(items, lambda line: None, lambda number, total, item, window: begun.append((number, item.job.company, window)), lambda item, outcome: None))
    return session, results, begun


def test_up_to_max_browsers_apply_at_once_each_on_its_own_profile(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    windows = Windows()
    session, results, begun = send(home, OWN, windows, monkeypatch)
    assert windows.most == 5
    assert len(results) == 6 and {outcome.status for _, outcome in results} == {"submitted"}
    # The first five start at once in windows 0 to 4; the sixth takes the first window that is free.
    assert [window for _, _, window in begun[:5]] == [0, 1, 2, 3, 4]
    for together in windows.together:
        profiles = [windows.profiles[company] for company in together]
        assert len(set(profiles)) == len(profiles)
    assert windows.profiles["Own0"] == session.config.browser_profile


def test_one_window_applies_to_one_job_at_a_time(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    windows = Windows()
    send(home, OWN[:3], windows, monkeypatch, "max_browsers: 1\n")
    assert windows.most == 1 and windows.order == ["Own0", "Own1", "Own2"]


def test_no_more_than_two_windows_on_one_vendors_site(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    windows = Windows()
    send(home, [*LEVER, OWN[0]], windows, monkeypatch)
    assert all(sum(company.startswith("Lever") for company in together) <= 2 for together in windows.together)
    # The third Lever form waits, and the company's own site goes ahead of it.
    assert windows.order == ["Lever0", "Lever1", "Own0", "Lever2"]


def test_max_per_site_lets_more_windows_share_one_vendors_site(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ashby = [stored(f"Ashby{n}", f"https://jobs.ashbyhq.com/firm{n}/{n}") for n in range(6)]
    greenhouse = [stored(f"Greenhouse{n}", f"https://job-boards.greenhouse.io/firm{n}/jobs/{n}") for n in range(6)]
    windows = Windows()
    send(home, greenhouse, windows, monkeypatch, "max_browsers: 8\nmax_per_site: 5\n")
    assert windows.most == 5
    # Still one window for any one company, however many the site may take.
    assert not room_for(stored("Ashby0", "https://jobs.ashbyhq.com/firm0/9"), ashby[:1], 8)
    assert room_for(LEVER[2], LEVER[:2], 3) and not room_for(LEVER[2], LEVER[:2], 2)


def test_max_per_site_is_2_unless_set(tmp_path: Path) -> None:
    assert load_config(tmp_path).max_per_site == 2
    (tmp_path / "aihawk.yaml").write_text("max_per_site: 8\n", encoding="utf-8")
    assert load_config(tmp_path).max_per_site == 8
    for wrong in ("0", "9", "many", "true"):
        (tmp_path / "aihawk.yaml").write_text(f"max_per_site: {wrong}\n", encoding="utf-8")
        with pytest.raises(ConfigError, match="max_per_site"):
            load_config(tmp_path)


def test_one_window_per_company() -> None:
    twin = stored("Own0", "https://careers.elsewhere.example/9")
    assert not room_for(twin, [OWN[0]])
    assert not room_for(stored("Other", "https://careers.own0.example/7"), [OWN[0]])
    assert room_for(OWN[1], [OWN[0]])
    assert room_for(LEVER[1], [LEVER[0]]) and not room_for(LEVER[2], LEVER[:2])


def test_an_account_problem_stops_the_jobs_not_yet_started(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    windows = Windows({"Own0": Outcome("failed", "no credit", reason="no_credit")})
    _, results, _ = send(home, OWN, windows, monkeypatch, "max_browsers: 2\n")
    assert len(results) < 6
    assert "Own5" not in windows.order


def test_little_free_memory_opens_fewer_windows(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_module, "free_memory_mb", lambda: 1500)
    windows = Windows()
    send(home, OWN, windows, monkeypatch)
    assert windows.most == 2
    monkeypatch.setattr(session_module, "free_memory_mb", lambda: 100)
    windows = Windows()
    send(home, [stored(f"Late{n}", f"https://late{n}.example/") for n in range(2)], windows, monkeypatch)
    assert windows.most == 1


def test_with_no_engine_here_the_first_window_brings_it_alone(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Session, "engine_here", staticmethod(lambda: False))
    windows = Windows()
    send(home, OWN[:4], windows, monkeypatch)
    assert windows.together[0] == {"Own0"}
    assert windows.most == 3


def test_each_window_gets_a_fresh_copy_of_the_profile_without_its_lock(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    main = home / "browser-profile"
    main.mkdir()
    (main / "cookies.sqlite").write_text("signed in", encoding="utf-8")
    (main / "parent.lock").write_text("held", encoding="utf-8")
    (main / "cache2").mkdir()
    windows = Windows()
    session, _, _ = send(home, OWN[:3], windows, monkeypatch)
    for window in (1, 2):
        copy = session.config.window_profile(window)
        assert (copy / "cookies.sqlite").read_text(encoding="utf-8") == "signed in"
        assert not (copy / "parent.lock").exists() and not (copy / "cache2").exists()
    # A sign-in made in a copy is gone at the next batch, which copies the person's profile again.
    (session.config.window_profile(1) / "stale").write_text("x", encoding="utf-8")
    session.store.close()
    send(home, OWN[3:6], Windows(), monkeypatch)
    assert not (session.config.window_profile(1) / "stale").exists()


def test_each_application_counts_its_own_model_calls_beside_the_others() -> None:
    async def one(model: str, calls: int) -> tuple[float, dict[str, tuple[int, int]]]:
        mark = SPEND.mark()
        for _ in range(calls):
            SPEND.note(model, SimpleNamespace(prompt_tokens=100, completion_tokens=10, prompt_tokens_details=None))
            await asyncio.sleep(0)
        return SPEND.since(mark)

    async def both() -> list[tuple[float, dict[str, tuple[int, int]]]]:
        return list(await asyncio.gather(one("nobody/a", 3), one("nobody/b", 5)))

    first, second = asyncio.run(both())
    assert first[1] == {"nobody/a": (300, 30)}
    assert second[1] == {"nobody/b": (500, 50)}


def test_max_browsers_is_5_unless_set(tmp_path: Path) -> None:
    assert load_config(tmp_path).max_browsers == 5
    (tmp_path / "aihawk.yaml").write_text("max_browsers: 1\n", encoding="utf-8")
    assert load_config(tmp_path).max_browsers == 1
    for wrong in ("0", "9", "many", "true"):
        (tmp_path / "aihawk.yaml").write_text(f"max_browsers: {wrong}\n", encoding="utf-8")
        with pytest.raises(ConfigError, match="max_browsers"):
            load_config(tmp_path)


def test_ashby_takes_two_windows_at_most_whatever_max_per_site_says(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ashby = [stored(f"Ashby{n}", f"https://jobs.ashbyhq.com/firm{n}/{n}") for n in range(5)]
    windows = Windows()
    send(home, [*ashby, *LEVER], windows, monkeypatch, "max_browsers: 8\nmax_per_site: 8\n")
    assert all(sum(company.startswith("Ashby") for company in together) <= 2 for together in windows.together)
    assert any(sum(company.startswith("Lever") for company in together) == 3 for together in windows.together)
    assert not room_for(ashby[2], ashby[:2], 8) and room_for(ashby[2], ashby[:1], 8)
