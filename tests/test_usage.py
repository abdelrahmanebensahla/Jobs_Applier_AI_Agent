"""Every model call is counted for good, by what it was for: the tokens in (and how many were cached), out, and the cost."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from aihawk import cli
from aihawk.database import Job
from aihawk.llm import SPEND, staged
from aihawk.session import Session
from aihawk.store import Store
from aihawk.usage import report

PRICED = "deepseek/deepseek-chat"


def usage(prompt: int, completion: int, cached: int = 0) -> SimpleNamespace:
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, prompt_tokens_details=SimpleNamespace(cached_tokens=cached))


@pytest.fixture
def session(tmp_path: Path) -> Session:
    (tmp_path / "cv.md").write_text("# Ada Rossi\n", encoding="utf-8")
    made = Session(tmp_path)
    made.store.add(Job("https://jobs.example/1", "Kira", "Software Engineer", "NYC", "https://jobs.example/1", "", "", 0.5))
    yield made
    made.close()


def test_each_call_is_kept_with_its_stage_its_job_its_tokens_and_its_cost(session: Session) -> None:
    with staged("scoring"):
        SPEND.note(PRICED, usage(10_000, 500))
    with staged("application", "https://jobs.example/1"):
        SPEND.note(PRICED, usage(20_000, 300, cached=15_000))
        SPEND.note(PRICED, usage(22_000, 200, cached=20_000))
    SPEND.note("nobody/unpriced-model", usage(1_000, 100))
    by_stage = {use.stage: use for use in session.store.usage()}
    assert by_stage["application"].tokens_in == 42_000 and by_stage["application"].cached == 35_000
    assert by_stage["application"].tokens_out == 500 and by_stage["application"].calls == 2
    assert by_stage["scoring"].cost > 0
    # Cached tokens cost less than fresh ones, at LiteLLM's prices.
    fresh = SPEND.price(PRICED, 20_000, 300)
    assert fresh is not None and by_stage["application"].cost < 2 * fresh
    assert by_stage["other"].unpriced == 1 and by_stage["other"].cost == 0.0
    ((name, application),) = session.store.usage_by_job("application")
    assert name == "Kira: Software Engineer" and application.tokens_in == 42_000


def test_the_report_says_today_in_all_by_stage_and_by_application(session: Session) -> None:
    with staged("resume"):
        SPEND.note(PRICED, usage(3_000, 800))
    with staged("application", "https://jobs.example/1"):
        SPEND.note(PRICED, usage(256_419, 2_949, cached=200_000))
    text = report(session.store)
    assert text.startswith("Today: 259,419 in (200,000 cached), 3,749 out")
    assert "In all: 259,419 in" in text
    assert "Reading your CV and planning the search: 3,000 in (0 cached), 800 out" in text
    assert "Filling forms: 256,419 in (200,000 cached), 2,949 out" in text
    assert "Applications, the latest first:\n  Kira: Software Engineer: 256,419 in" in text


def test_an_empty_ledger_says_so(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    assert report(store).startswith("No model calls counted yet.")
    store.close()


def test_a_ledger_that_cannot_be_written_stops_nothing(session: Session) -> None:
    session.store.close()
    assert SPEND.note(PRICED, usage(100, 10)) > 0


def test_aihawk_usage_prints_the_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "default_home", lambda: tmp_path)
    store = Store(tmp_path / "data" / "jobs.db")
    store.add_usage(("scoring", "", PRICED, 1_000, 0, 100, 0.02))
    store.close()
    result = CliRunner().invoke(cli.main, ["--usage"])
    assert result.exit_code == 0
    assert "Scoring jobs: 1,000 in (0 cached), 100 out, 2 cents, 1 calls" in result.output


def test_what_each_application_took_is_shown_by_run_and_by_site_first_run_beside_the_latest(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    # The first run: the agent fills every Oracle form. The next: a learned script fills them, with almost no model.
    store.add_application_cost("2026-12-07T10:00+01:00", "j1", "acme.fa.oraclecloud.com", "oracle", "submitted", "", 30, (200_000, 150_000, 4_000), 0.02)
    store.add_application_cost("2026-12-07T10:00+01:00", "j2", "acme.fa.oraclecloud.com", "oracle", "blocked", "stuck", 40, (100_000, 80_000, 2_000), 0.01)
    store.add_application_cost("2026-12-08T09:00+01:00", "j3", "acme.fa.oraclecloud.com", "oracle", "submitted", "", 1, (3_000, 0, 200), 0.001)
    store.add_application_cost("2026-12-08T09:00+01:00", "j4", "boards.greenhouse.io", "greenhouse", "submitted", "", 1, (1_000, 0, 100), 0.0005)
    store.add_usage(("application", "j3", PRICED, 3_000, 0, 200, 0.001))
    text = report(store)
    assert "Applications by run, the latest first:\n  2026-12-08T09:00+01:00: 2 application(s), 2 sent, 2,000 in and 150 out each" in text
    assert "  2026-12-07T10:00+01:00: 2 application(s), 1 sent, 150,000 in and 3,000 out each" in text
    assert "  acme.fa.oraclecloud.com: first 150,000 in each (2), latest 3,000 in each (1), -98% tokens" in text
    assert "  boards.greenhouse.io: 1 application(s), 1 sent, 1,000 in and 100 out each" in text
    store.close()
