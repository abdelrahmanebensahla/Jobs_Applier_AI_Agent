"""What the model calls cost: tokens at LiteLLM's prices, per call, per application, and said in plain words."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from aihawk.llm import Spend, money
from aihawk.store import Store


def usage(prompt: int, completion: int, cached: int = 0) -> SimpleNamespace:
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, prompt_tokens_details=SimpleNamespace(cached_tokens=cached))


PRICES = {"m": {"input_cost_per_token": 0.15e-6, "output_cost_per_token": 0.60e-6, "cache_read_input_token_cost": 0.003e-6}}


@pytest.fixture(autouse=True)
def prices(monkeypatch: pytest.MonkeyPatch) -> None:
    """LiteLLM's price list, with the test's models in it."""
    import litellm

    monkeypatch.setattr(litellm, "model_cost", {**litellm.model_cost, **PRICES, "priced/model": {"input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6}})


def test_a_call_costs_its_tokens_at_the_models_prices_and_cached_tokens_at_theirs() -> None:
    spend = Spend()
    cost = spend.note("m", usage(17_441, 13))
    assert round(cost, 6) == round(17_441 * 0.15e-6 + 13 * 0.60e-6, 6)
    cost = spend.note("m", usage(1_000_000, 0, cached=1_000_000))
    assert round(cost, 6) == 0.003
    assert round(spend.total, 6) == round(17_441 * 0.15e-6 + 13 * 0.60e-6 + 0.003, 6)


def test_a_model_the_list_does_not_price_is_counted_as_unpriced_and_a_missing_usage_costs_nothing() -> None:
    spend = Spend()
    assert spend.note("unknown", usage(10, 10)) == 0.0 and spend.unpriced == 1
    assert spend.note("unknown", None) == 0.0 and spend.unpriced == 1 and spend.total == 0.0


def test_money_says_a_cost_as_a_person_would() -> None:
    assert money(0.0001) == "under a cent"
    assert money(0.0431) == "4 cents"
    assert money(1.2) == "1.20 $"


def test_a_store_from_before_costs_were_kept_gets_the_column_and_an_application_keeps_its_cost(tmp_path: Path) -> None:
    path = tmp_path / "jobs.db"
    old = sqlite3.connect(path)
    old.execute(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, company TEXT NOT NULL, title TEXT NOT NULL, location TEXT NOT NULL, url TEXT NOT NULL,"
        " apply_url TEXT NOT NULL, description TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new', score REAL, report TEXT, ref TEXT,"
        " lexical REAL NOT NULL DEFAULT 0, evidence REAL, note TEXT, sent_at TEXT, final_url TEXT, verdict TEXT, verdict_evidence TEXT,"
        " page_text TEXT, screenshot TEXT, first_seen TEXT NOT NULL, updated TEXT NOT NULL)"
    )
    old.execute(
        "INSERT INTO jobs (id, company, title, location, url, apply_url, description, status, first_seen, updated)"
        " VALUES ('a', 'Co', 'Eng', 'Rome', 'a', 'u', 'd', 'submitted', 't', 't')"
    )
    old.commit()
    old.close()
    store = Store(path)
    assert store.sent()[0].cost is None
    store.set_cost("a", 0.0312)
    assert store.sent()[0].cost == 0.0312
    store.close()


def test_an_account_is_kept_per_host_and_read_back(tmp_path: Path) -> None:
    # What the applications made, so the next form on that site signs in instead of registering again.
    store = Store(tmp_path / "jobs.db")
    assert store.account("nvidia.wd5.myworkdayjobs.com") is None
    store.set_account("NVIDIA.wd5.MyWorkdayJobs.com", "ada@example.com")
    known = store.account("nvidia.wd5.myworkdayjobs.com")
    assert known is not None and known[0] == "ada@example.com" and known[1].startswith("20")
    store.set_account("nvidia.wd5.myworkdayjobs.com", "other@example.com")
    changed = store.account("nvidia.wd5.myworkdayjobs.com")
    assert changed is not None and changed[0] == "other@example.com"
    store.close()


def test_every_call_counts_its_tokens_read_and_written_by_model_priced_or_not() -> None:

    spend = Spend()
    spend.note("priced/model", usage(100, 20))
    spend.note("priced/model", usage(50, 5))
    spend.note("unpriced/model", usage(7, 3))
    spend.note("unpriced/model", None)
    assert spend.tokens == {"priced/model": (150, 25), "unpriced/model": (7, 3)}


def test_a_model_litellm_knows_is_priced_without_its_provider_prefix() -> None:
    assert Spend.price("anthropic/claude-sonnet-5-5", 1000, 100) is not None
    assert Spend.price("ollama/my-local-model", 1000, 100) is None
