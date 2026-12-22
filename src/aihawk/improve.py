"""What forms that did not go through teach, so that the next form on that site, and on every site built the same way, costs less.

Two loops run on what is learned:

- Every application. A form that is not sent leaves a trace (form_traces): the pages it got through, the fields on the page
  where it stopped and whether each held a value, what the page's own validation said, and the last browser calls. The person's
  details are taken out first (recorder.scrub), and the account password never goes in. From the same run:
  - the pages it got through are kept as a partial script for the site (replay.Script.partial): the next form there is filled
    through them with no model, and the agent starts where this one stopped;
  - one short call to the quick model reads the trace and writes at most NOTES_WRITTEN lessons for the site ("Next stays
    disabled until the country is picked from the list"). The site's next forms carry them in the agent's guidance; a lesson
    that is on forms that keep failing is dropped (store.settle_notes);
  - every field the code filled teaches which way of filling worked on that markup (quickfill.RecipeBook), on every site.
- Weekly, or whenever the person asks. `aihawk --improve` groups the traces by site and cause, ranks them by how many forms
  each cost, and writes a brief for each of the top ones (data/improve/): the traces and the pages, and what a code change must
  do and pass. A coding agent writes the change; the person merges it.

Whether a form went through is never the model's word: it is the confirmation the code reads (submit_and_verify). And nothing
learned here answers for the person: work authorization, sponsorship, salary and the rest come only from their answers.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from aihawk.recorder import personal_values, scrub

# The most lessons one failed form adds for its site, and the longest one kept.
NOTES_WRITTEN = 3
NOTE_LONGEST = 240
# The outcomes that are no fault of the form's filling, which leave no trace: the person's skip, a closed posting, a busy site,
# a trial (its form was filled), a browser that did not open.
NO_TRACE = frozenset({
    "dry_run", "skipped_at_review", "review_timed_out", "closed", "site_busy", "browser_did_not_open", "browser_not_ready", "form_not_loaded",
})
# The most fields and browser calls a trace keeps.
TRACE_FIELDS = 60
TRACE_CALLS = 12
# How many of the top causes `aihawk --improve` writes a brief for.
BRIEFS = 3

LESSONS_SYSTEM = """\
You review one failed attempt by a browser agent to fill a job application form. From the trace, write at most {most} lessons
that will help the next attempt on this same site's forms get further. Each lesson is one plain sentence about how this site's
form behaves or what to do differently on it (a field that must be picked from a list, a button that stays disabled until
something is done, a step that needs a file, a control to use instead of another). Never about the candidate, never an answer
to a question, never a name, email, phone, address or any other personal detail, never a guess you cannot see in the trace.
No dashes as punctuation. When the trace shows nothing the next attempt could use, return no lessons."""

LESSONS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["lessons"],
    "properties": {"lessons": {"type": "array", "items": {"type": "string"}, "maxItems": NOTES_WRITTEN}},
}


def cause_of(reason: str, invalid: str = "", fields: list[dict[str, Any]] | None = None) -> str:
    """What stopped a form, in a few words that group alike failures: the reason, and what the page wanted when it says."""
    reason = reason or "other"
    if invalid:
        first = invalid.split(";")[0].split("(")[0].strip()
        return f"{reason}: {first.lower()[:60]}" if first else reason
    empty = [str(item.get("label") or "") for item in fields or () if item.get("required") and not item.get("now")]
    if empty and empty[0]:
        return f"{reason}: {empty[0].lower()[:60]} left empty"
    return reason


def _clean(text: str, personal: list[str], secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "(hidden)")
    return scrub(text, personal)


def trace_of(
    outcome_summary: str, reason: str, address: str, pages: list[tuple[str, ...]], fields: list[dict[str, Any]], invalid: str, calls: list[str],
    answers: dict[str, str], secrets: tuple[str, ...] = (), stuck: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A failed form as it is kept: nothing of the person in it (their details from `answers`, and `secrets`, are taken out;
    a field's value is kept only as whether it holds one)."""
    personal = personal_values(answers)
    clean = lambda text: _clean(str(text), personal, secrets)
    return {
        "address": clean(address)[:300],
        "summary": clean(outcome_summary)[:600],
        "reason": reason,
        "pages": [[clean(label)[:120] for label in labels][:40] for labels in pages][:12],
        "fields": [
            {
                "label": clean(item.get("label") or "")[:120],
                "kind": str(item.get("kind") or ""),
                "required": bool(item.get("required")),
                "filled": bool(item.get("now")),
                **({"sig": str(item["sig"])[:120]} if item.get("sig") else {}),
            }
            for item in fields[:TRACE_FIELDS]
        ],
        "invalid": clean(invalid)[:600],
        "calls": [clean(line)[:300] for line in calls[-TRACE_CALLS:]],
        **({"stuck": stuck} if stuck else {}),
    }


def trace_text(trace: dict[str, Any]) -> str:
    """A trace as the lesson writer and a coding agent read it."""
    out = [f"Stopped: {trace.get('reason')}. {trace.get('summary', '')}", f"Address: {trace.get('address', '')}"]
    for number, labels in enumerate(trace.get("pages") or [], 1):
        out.append(f"Page {number} it got through: {', '.join(labels) or '(no fields)'}")
    out.append("Fields on the page where it stopped:")
    for item in trace.get("fields") or []:
        flags = ", ".join(word for word, on in (("required", item.get("required")), ("filled", item.get("filled"))) if on)
        out.append(f"- {item.get('label') or '(no label)'} [{item.get('kind')}{', ' + flags if flags else ''}]")
    if trace.get("invalid"):
        out.append(f"The page's own validation said: {trace['invalid']}")
    if trace.get("calls"):
        out.append("Last browser calls:")
        out += [f"  {line}" for line in trace["calls"]]
    return "\n".join(out)


def clean_note(note: str) -> str:
    """A lesson as it is kept: one line, no dash as punctuation, not too long; "" when nothing is left of it."""
    text = re.sub(r"\s*[\u2014\u2013]\s*|\s+-\s+", ", ", " ".join(str(note).split())).strip(" -,")
    if len(text) > NOTE_LONGEST:
        text = text[:NOTE_LONGEST].rsplit(" ", 1)[0].rstrip(",;") + "."
    return text


# A lesson that carries what looks like a person's detail, or an answer, is never kept.
PERSONAL_LOOKING = re.compile(r"@|\+?\d[\d\s().-]{7,}\d|https?://", re.IGNORECASE)


async def lessons(client: Any, model: str, site: str, trace: dict[str, Any]) -> list[str]:
    """At most NOTES_WRITTEN lessons for the site from one failed form; none when the call fails."""
    from aihawk.llm import structured

    try:
        reply = await structured(
            client, model, LESSONS_SYSTEM.format(most=NOTES_WRITTEN), f"The site: {site}\n\n{trace_text(trace)}", "form_lessons", LESSONS_SCHEMA,
        )
    except Exception:  # noqa: BLE001  A lesson is a bonus: the form's outcome is kept whatever this does.
        return []
    out = []
    for note in reply.get("lessons") or []:
        text = clean_note(note)
        if text and not PERSONAL_LOOKING.search(text):
            out.append(text)
    return out[:NOTES_WRITTEN]


def notes_guidance(notes: list[tuple[int, str]]) -> str:
    """The site's lessons as the agent's guidance carries them."""
    if not notes:
        return ""
    lines = "\n".join(f"- {note}" for _, note in notes)
    return f"\n\nLessons from earlier forms on this site (follow them unless the page clearly shows otherwise):\n{lines}"


def _since(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")


def failures(store: Any, days: int = 30) -> str:
    """`aihawk --failures`: the forms that did not go through, by site and cause, the most first, with the latest of each."""
    traces = store.traces(_since(days))
    if not traces:
        return f"No failed form kept in the last {days} days. Every form that is not sent leaves a trace from now on."
    groups = Counter((trace["site"], trace["cause"]) for trace in traces)
    out = [f"Forms not sent in the last {days} days, by site and cause ({len(traces)} in all):"]
    for (site, cause), count in groups.most_common(30):
        latest = next(trace for trace in traces if trace["site"] == site and trace["cause"] == cause)
        out.append(f"  {count:3d}  {site}: {cause}  (latest {latest['at'][:16].replace('T', ' ')}, {latest['steps']} turns)")
    return "\n".join(out)


def scorecard(store: Any, days: int = 30) -> str:
    """`aihawk --bench`: how each vendor's forms go now, and what has been learned for each, to see the system get better."""
    rows = store.outcomes_by_vendor(_since(days))
    learned = store.learned_counts()
    if not rows:
        return f"No application in the last {days} days to score. Apply to a few jobs, then run this again."
    out = [f"Forms by vendor, last {days} days (dry runs left out):", f"  {'vendor':<16}{'tried':>6}{'sent':>6}{'rate':>7}{'turns':>7}{'tokens':>10}  learned"]
    for row in rows:
        vendor, tried, sent = row["vendor"] or "other", int(row["tried"] or 0), int(row["sent"] or 0)
        mine = learned.get(vendor, {})
        have = ", ".join(f"{count} {what}" for what, count in mine.items() if count) or "nothing yet"
        out.append(
            f"  {vendor:<16}{tried:>6}{sent:>6}{(100 * sent / tried if tried else 0):>6.0f}%{(row['steps'] or 0):>7.1f}{int(row['tokens'] or 0):>10,}  {have}"
        )
    out.append("")
    out.append(f"Field recipes that work, shared by every site: {store.recipe_count()}.")
    out.append("A rate that rises and turns and tokens that fall, run after run, are the system learning.")
    return "\n".join(out)


BRIEF = """\
# Fix brief: {site}, {cause}

{count} form(s) on {site} stopped for this cause in the last {days} days. Below are the latest traces, with the person's
details taken out. The whole log of each, with the page where it stopped, is under data/runs/ (`aihawk --diagnose` names
them; docs/diagnosing.md says how to read one). Recorded pages of this site, when there are any, are in data/recorded/.

## What the change must do

- Make the next form on {site} get past this point with no model call where code can do it: a driver in
  src/aihawk/drivers.py, a field reader or filler in src/aihawk/quickfill.py, or a rule in src/aihawk/known.py.
- Keep every rule in the repository's docs: work authorization, sponsorship, salary and start dates only from the person's
  answers; no photo uploads; no dashes as punctuation in anything written; the review gate before any send.
- Add a test with a local copy of the page (tests/forms/ or tests/sites/), and run `python -m pytest`.
- Then `aihawk --bench` on the person's computer: the rate for this vendor must not fall.

## Traces

{traces}
"""


def improve(store: Any, out_dir: Path, days: int = 7, briefs: int = BRIEFS) -> str:
    """`aihawk --improve`: the week's failures by site and cause, the costliest first, and a brief for a coding agent for each of
    the top `briefs`, written to `out_dir`."""
    traces = store.traces(_since(days))
    if not traces:
        return f"No failed form kept in the last {days} days: nothing to improve from yet."
    groups = Counter((trace["site"], trace["cause"]) for trace in traces)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d")
    lines = [f"Failures in the last {days} days, the costliest first:"]
    for rank, ((site, cause), count) in enumerate(groups.most_common(), 1):
        mine = [trace for trace in traces if trace["site"] == site and trace["cause"] == cause]
        turns = sum(trace["steps"] for trace in mine)
        lines.append(f"  {rank}. {site}: {cause}, {count} form(s), {turns} turns spent")
        if rank > briefs:
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", f"{site}-{cause}".lower()).strip("-")[:80]
        path = out_dir / f"{stamp}-{slug}.md"
        shown = "\n\n".join(f"### {trace['at'][:16].replace('T', ' ')}\n\n```\n{trace_text(trace['body'])}\n```" for trace in mine[:5])
        path.write_text(BRIEF.format(site=site, cause=cause, count=count, days=days, traces=shown), encoding="utf-8")
        lines.append(f"     brief: {path}")
    lines.append("")
    lines.append("Give a brief to a coding agent (Claude Code in this repository) to write the fix, then merge it once its tests pass.")
    return "\n".join(lines)


def trace_json(trace: dict[str, Any]) -> str:
    return json.dumps(trace, ensure_ascii=False)
