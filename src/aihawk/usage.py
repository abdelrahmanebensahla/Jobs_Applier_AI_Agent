"""What the model calls cost, from the store's ledger: by stage, today and in all, and by application."""

from __future__ import annotations

from datetime import UTC, datetime

from aihawk.llm import STAGES, money
from aihawk.store import Store, Usage

APPLICATIONS_SHOWN = 15


def today_since() -> str:
    """The start of today on this computer's clock, as the ledger's UTC times are written."""
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(UTC).isoformat(timespec="seconds")


def line(use: Usage) -> str:
    """One count in a person's words: tokens in, how many of them were cached, tokens out, the cost."""
    cost = money(use.cost) if use.calls > use.unpriced else "cost unknown"
    if use.unpriced and use.calls > use.unpriced:
        cost += f", {use.unpriced} call(s) unpriced"
    return f"{use.tokens_in:,} in ({use.cached:,} cached), {use.tokens_out:,} out, {cost}, {use.calls:,} calls"


def _total(uses: list[Usage]) -> Usage:
    return Usage(
        "all", sum(u.calls for u in uses), sum(u.tokens_in for u in uses), sum(u.cached for u in uses), sum(u.tokens_out for u in uses),
        sum(u.cost for u in uses), sum(u.unpriced for u in uses),
    )


def report(store: Store) -> str:
    """The ledger as text: each stage today and in all, then the latest applications and tailored resumes."""
    every = store.usage()
    if not every:
        return "No model calls counted yet. Each one is counted from now on: reading your CV, scoring, tailoring and filling forms."
    today = {use.stage: use for use in store.usage(today_since())}
    out = []
    for title, uses in (("Today", list(today.values())), ("In all", every)):
        out.append(f"{title}: {line(_total(uses))}" if uses else f"{title}: nothing")
        out += [f"  {STAGES.get(use.stage, use.stage)}: {line(use)}" for use in uses]
        out.append("")
    for stage, title in (("application", "Applications, the latest first"), ("tailoring", "Tailored resumes, the latest first")):
        if jobs := store.usage_by_job(stage, APPLICATIONS_SHOWN):
            out.append(f"{title}:")
            out += [f"  {name}: {line(use)}" for name, use in jobs]
            out.append("")
    out.append("Cached tokens are read from the provider's cache, at its lower price. Prices are LiteLLM's.")
    return "\n".join(out)
