"""Scoring costs, so a score is kept: a new version of AIHawk, a migration of the store, a new search or the same CV given
again never scores a job again. Only a different CV or question does, and only with the person's yes."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aihawk import session as session_module
from aihawk.database import Job
from aihawk.scoring import basis, estimated_cost, score
from aihawk.session import Session
from aihawk.store import URL_IDS, Fit, Store

CV = "# Ada Rossi\nPython, SQL, five years of data engineering.\n"


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The ids of every posting the decision model is asked about, each time it is."""
    seen: list[str] = []

    async def scripted(client: Any, model: str, cv: str, jobs: list[Job], question: str, why: Any) -> list[Any]:
        seen.extend(job.id for job in jobs)
        return [Fit(0.8, ("Python",), ("Go",)) for _ in jobs]

    monkeypatch.setattr(session_module, "fits", scripted)
    return seen


def job(number: int) -> Job:
    return Job(f"https://jobs.example/{number}", "Firm", f"Engineer {number}", "Rome", f"https://jobs.example/{number}", "", "", 0.5)


def session_with(tmp_path: Path, count: int, cv: str = CV) -> Session:
    (tmp_path / "cv.md").write_text(cv, encoding="utf-8")
    session = Session(tmp_path)
    session.store.add_all([job(number) for number in range(count)])
    session._client = SimpleNamespace()  # type: ignore[assignment]
    return session


def read(session: Session) -> int:
    return asyncio.run(session.read(lambda line: None))


def scores(store: Store) -> dict[str, float | None]:
    return {item.job.id: item.score for item in store.all()}


def test_a_new_search_keeps_the_scores_it_finds_again_and_asks_the_model_nothing(tmp_path: Path, asked: list[str]) -> None:
    session = session_with(tmp_path, 5)
    read(session)
    assert len(asked) == 5
    before = scores(session.store)
    session.store.forget_untried()
    session.store.add_all([job(number) for number in range(5)])
    assert read(session) == 0
    assert len(asked) == 5
    assert scores(session.store) == before
    assert session.store.fit(job(0).id) == Fit(0.8, ("Python",), ("Go",))


def test_the_same_cv_given_again_keeps_every_score(tmp_path: Path, asked: list[str]) -> None:
    session = session_with(tmp_path, 3)
    read(session)
    session.store.forget_untried()
    (tmp_path / "cv.md").write_text(CV, encoding="utf-8")
    session.store.add_all([job(number) for number in range(3)])
    read(session)
    assert len(asked) == 3


def test_a_different_cv_scores_again_only_with_the_persons_yes(tmp_path: Path, asked: list[str]) -> None:
    session = session_with(tmp_path, 3)
    read(session)
    before = scores(session.store)
    session.store.forget_untried()
    (tmp_path / "cv.md").write_text(CV + "Also Go.\n", encoding="utf-8")
    session.store.add_all([job(number) for number in range(3)])
    count, cost = session.rescoring()
    assert count == 3 and cost is not None and cost > 0
    # Kept: the old scores come back and nothing is asked.
    session.keep_old_scores = True
    read(session)
    assert len(asked) == 3
    assert scores(session.store) == before
    # Scored again, when the person says so.
    session.store.forget_untried()
    session.store.add_all([job(number) for number in range(3)])
    session.keep_old_scores = False
    read(session)
    assert len(asked) == 6
    assert session.rescoring() == (0, 0.0)


def test_a_new_version_does_not_score_again(tmp_path: Path, asked: list[str]) -> None:
    """The model, the prompt and AIHawk's code are not what a score is kept by: only the CV and the question are."""
    session = session_with(tmp_path, 4)
    read(session)
    session.store.close()
    (tmp_path / "aihawk.yaml").write_text("decision_model: deepseek/deepseek-chat\n", encoding="utf-8")
    again = Session(tmp_path)
    again._client = SimpleNamespace()  # type: ignore[assignment]
    again.store.forget_untried()
    again.store.add_all([job(number) for number in range(4)])
    assert again.config.decision_model == "deepseek/deepseek-chat"
    read(again)
    assert len(asked) == 4


def old_store(path: Path, version: int) -> None:
    """A store as an earlier AIHawk left it: fit_scores with no basis column, and jobs under ids that were not yet their address."""
    store = Store(path)
    store.add(Job("abc", "Firm", "Engineer", "Rome", "https://jobs.example/abc", "", "", 0.5))
    store.add(Job("https://jobs.example/same", "Firm", "Analyst", "Rome", "https://jobs.example/same", "", "", 0.5))
    for job_id, certainty in (("abc", 0.9), ("https://jobs.example/same", 0.4)):
        store.set_score(job_id, score(certainty))
        store.set_fit(job_id, "anthropic/claude-haiku-5-5", Fit(certainty, ("Python",), (), ()))
    store.close()
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE fit_scores DROP COLUMN basis")
    db.execute(f"PRAGMA user_version = {version}")
    db.commit()
    db.close()


@pytest.mark.parametrize("version", [URL_IDS - 1, URL_IDS])
def test_a_migration_keeps_every_score_and_fit(tmp_path: Path, version: int) -> None:
    path = tmp_path / "jobs.db"
    old_store(path, version)
    store = Store(path)
    # Under its address since URL_IDS, with its score, its fit and its keywords.
    moved = "https://jobs.example/abc" if version < URL_IDS else "abc"
    assert scores(store) == {moved: 4.6, "https://jobs.example/same": 2.6}
    assert store.fit(moved) == Fit(0.9, ("Python",), (), ())
    assert store.fit("https://jobs.example/same") == Fit(0.4, ("Python",), (), ())
    assert "basis" in {row[1] for row in store._db.execute("PRAGMA table_info(fit_scores)")}
    store.close()


def test_scores_from_before_the_basis_are_kept_as_the_current_cvs(tmp_path: Path, asked: list[str]) -> None:
    (tmp_path / "data").mkdir()
    old_store(tmp_path / "data" / "jobs.db", URL_IDS)
    (tmp_path / "cv.md").write_text(CV, encoding="utf-8")
    session = Session(tmp_path)
    session._client = SimpleNamespace()  # type: ignore[assignment]
    session.store.forget_untried()
    session.store.add(Job("https://jobs.example/same", "Firm", "Analyst", "Rome", "https://jobs.example/same", "", "", 0.5))
    assert session.rescoring()[0] == 0
    read(session)
    assert asked == []
    assert scores(session.store)["https://jobs.example/same"] == 2.6


def test_the_basis_is_the_cv_and_the_question_alone() -> None:
    assert basis(CV, "q") == basis(CV + "\n", "q ")
    assert basis(CV, "q") != basis(CV + "x", "q")
    assert basis(CV, "q") != basis(CV, "another question")


def test_the_cost_of_scoring_again_is_estimated_from_the_models_price() -> None:
    cheap = estimated_cost("deepseek/deepseek-chat", CV, "q", [6000] * 100)
    dear = estimated_cost("anthropic/claude-sonnet-4-5", CV, "q", [6000] * 100)
    assert cheap is not None and dear is not None and 0 < cheap < dear
    assert estimated_cost("deepseek/deepseek-chat", CV, "q", []) == 0.0
    assert estimated_cost("nobody/knows-this-model", CV, "q", [6000]) is None
