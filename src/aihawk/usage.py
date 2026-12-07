"""What the model calls cost, from the store's ledger: by stage, today and in all, and by application."""

from __future__ import annotations

from datetime import UTC, datetime

from aihawk.llm import STAGES, money
from aihawk.store import Cost, Store, Usage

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
    out += costs(store)
    out.append("Cached tokens are read from the provider's cache, at its lower price. Prices are LiteLLM's.")
    return "\n".join(out)


def _each(cost: Cost) -> str:
    return f"{cost.applications} application(s), {cost.sent} sent, {cost.tokens_in:,} in and {cost.tokens_out:,} out each, {money(cost.cost)} each"


def costs(store: Store) -> list[str]:
    """What an application took on average, by run (one start of AIHawk) and by site, its first run beside its latest: a site
    whose forms are learned (a fill script, a way in) costs less run after run."""
    runs = store.costs_by_run()
    if not runs:
        return []
    out = ["Applications by run, the latest first:"]
    out += [f"  {cost.name}: {_each(cost)}" for cost in runs]
    out.append("")
    out.append("Applications by site, the first run there and the latest:")
    for first, last in store.costs_by_site():
        if first.first == last.first:
            out.append(f"  {first.name}: {_each(first)}")
            continue
        change = f", {round(100 * (last.tokens_in - first.tokens_in) / first.tokens_in):+d}% tokens" if first.tokens_in else ""
        out.append(f"  {first.name}: first {first.tokens_in:,} in each ({first.applications}), latest {last.tokens_in:,} in each ({last.applications}){change}")
    out.append("")
    return out
