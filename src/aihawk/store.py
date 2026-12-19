"""What AIHawk knows about each job, and the person's answers, in one SQLite file of the workspace."""

from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aihawk.database import Job, posting_keys
from aihawk.known import Learned, words
from aihawk.replay import Script
from aihawk.secret import is_sealed, seal, unseal

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL,
    url TEXT NOT NULL,
    apply_url TEXT NOT NULL,
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    score REAL,
    lexical REAL NOT NULL DEFAULT 0,
    note TEXT,
    sent_at TEXT,
    final_url TEXT,
    verdict TEXT,
    verdict_evidence TEXT,
    page_text TEXT,
    screenshot TEXT,
    first_seen TEXT NOT NULL,
    updated TEXT NOT NULL,
    cost REAL,
    reason TEXT
)
"""

# The one password AIHawk makes for the job sites that need an account. Kept sealed: encrypted in the store with a key in
# its own file beside it, and opened only when an answer is read.
ACCOUNT_PASSWORD = "account_password"
SECRET_ANSWERS = frozenset({ACCOUNT_PASSWORD})
# Answers AIHawk keeps for itself: the person is never shown or counted them with their own.
OWN_ANSWERS = frozenset({ACCOUNT_PASSWORD, "mail_provider"})

ACCOUNTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    host TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    made_at TEXT NOT NULL
)
"""

# The fit of each scored posting: how sure the decision model is, and the keywords behind it. One row per job, the latest.
# basis is what the score was asked from, the CV and the question (scoring.basis): a job seen again with the same basis takes
# its score back instead of being scored again. A row is never dropped, by a new search or by a new version of AIHawk: scoring
# is what costs, so a score is kept as long as the store is.
FIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS fit_scores (
    job_id TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    certainty REAL NOT NULL,
    matched TEXT NOT NULL,
    missing TEXT NOT NULL,
    blockers TEXT NOT NULL,
    at TEXT NOT NULL,
    basis TEXT
)
"""

# Every model call AIHawk made, for good: what it was for (a stage, and the job when it was for one), the model, the tokens in
# (of them, read from the provider's cache), the tokens out, and the cost in dollars at LiteLLM's price (null when unpriced).
USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    stage TEXT NOT NULL,
    job_id TEXT NOT NULL,
    model TEXT NOT NULL,
    tokens_in INTEGER NOT NULL,
    cached INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL,
    cost REAL
)
"""

# What each application that opened a browser took of the model, one row per application: the run it was in (one start of the
# app), its site (the form's host) and vendor, how it ended, its model turns, and its tokens and cost. To see what a site
# costs fall as its forms are learned (aihawk --usage).
APPLICATION_COSTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS application_costs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    run TEXT NOT NULL,
    job_id TEXT NOT NULL,
    site TEXT NOT NULL,
    vendor TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    steps INTEGER NOT NULL,
    tokens_in INTEGER NOT NULL,
    cached INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL,
    cost REAL NOT NULL
)
"""

# Each resume tailored for a job, newest last: the resume's parts, the fit it scored (null when its score got no answer), how many
# drafts it took, what the check refused, whether the base stood, and its PDF.
VARIANTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS resume_variants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    model TEXT NOT NULL,
    resume TEXT NOT NULL,
    certainty REAL,
    matched TEXT NOT NULL,
    missing TEXT NOT NULL,
    blockers TEXT NOT NULL,
    drafts INTEGER NOT NULL,
    refused TEXT NOT NULL,
    base INTEGER NOT NULL,
    pdf TEXT NOT NULL,
    at TEXT NOT NULL
)
"""

# The note drafted for each application sent, to the recruiter or hiring manager: the contact the posting names (empty when it
# names no one), the note, and the model that wrote it. One row per job, the latest. AIHawk never sends it: see outreach.py.
OUTREACH_SCHEMA = """
CREATE TABLE IF NOT EXISTS outreach (
    job_id TEXT PRIMARY KEY,
    contact TEXT NOT NULL,
    note TEXT NOT NULL,
    model TEXT NOT NULL,
    at TEXT NOT NULL
)
"""

ANSWERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS answers (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    source TEXT NOT NULL,
    updated TEXT NOT NULL
)
"""

# How a form was filled on a site with no fill script, kept to fill the next one there with no model (replay.py). A row is
# pending (kept = 0) from the moment its form is ready to send until its application ends, like an answer. `shape` is the labels
# of its first page. A replayed script set aside (demoted) is not replayed again.
SCRIPTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS learned_scripts (
    id INTEGER PRIMARY KEY,
    site TEXT NOT NULL,
    shape TEXT NOT NULL,
    body TEXT NOT NULL,
    successes INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    demoted INTEGER NOT NULL DEFAULT 0,
    job_id TEXT NOT NULL,
    kept INTEGER NOT NULL DEFAULT 0,
    updated TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'form',
    family TEXT NOT NULL DEFAULT ''
)
"""
# A replayed script set aside after this many failures in a row.
DEMOTED_AT = 2

# What the system learns from the forms that did not go through (improve.py): a trace of each, scrubbed of the person's details;
# short lessons per site, scored by how the forms that carried them went; and which way of filling worked on each kind of
# field, by its markup (quickfill.RecipeBook), shared by every site that draws that field the same way.
TRACES_SCHEMA = """
CREATE TABLE IF NOT EXISTS form_traces (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    job_id TEXT NOT NULL,
    site TEXT NOT NULL,
    vendor TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    cause TEXT NOT NULL,
    steps INTEGER NOT NULL,
    body TEXT NOT NULL
)
"""
NOTES_SCHEMA = """
CREATE TABLE IF NOT EXISTS site_notes (
    id INTEGER PRIMARY KEY,
    site TEXT NOT NULL,
    note TEXT NOT NULL,
    norm TEXT NOT NULL,
    helped INTEGER NOT NULL DEFAULT 0,
    hurt INTEGER NOT NULL DEFAULT 0,
    dropped INTEGER NOT NULL DEFAULT 0,
    at TEXT NOT NULL
)
"""
RECIPES_SCHEMA = """
CREATE TABLE IF NOT EXISTS widget_recipes (
    sig TEXT NOT NULL,
    kind TEXT NOT NULL,
    strategy TEXT NOT NULL,
    successes INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    updated TEXT NOT NULL,
    PRIMARY KEY (sig, kind, strategy)
)
"""
# The most traces kept for one site: the latest.
TRACES_KEPT = 50
# The most lessons one site's forms carry at once, and the failures that drop one that has not helped more than it hurt.
NOTES_USED = 5
NOTE_DROPPED_AT = 3

# What the model answered on a form, kept to answer the same question again without it (known.py). A row is pending (kept = 0)
# from the moment the form is filled until its application ends: kept when it was sent, dropped otherwise.
LEARNED_SCHEMA = """
CREATE TABLE IF NOT EXISTS learned_answers (
    id INTEGER PRIMARY KEY,
    question TEXT NOT NULL,
    norm TEXT NOT NULL,
    kind TEXT NOT NULL,
    answer TEXT NOT NULL,
    company TEXT NOT NULL,
    tailored INTEGER NOT NULL,
    job_id TEXT NOT NULL,
    kept INTEGER NOT NULL DEFAULT 0,
    updated TEXT NOT NULL
)
"""

# new -> scored -> refused | blocked | failed | submitted | unconfirmed, or new -> passed_over when Jev gave no answer.
# shortlisted is a status an older store may still hold, for a job waiting to be scored: see JEV_ONLY.
SUBMITTED = ("submitted", "unconfirmed")
# How far along a job is, for keeping one of two rows that turn out to be the same posting: a sent one is never lost.
PROGRESS = ("new", "passed_over", "shortlisted", "scored", "failed", "blocked", "refused", "unconfirmed", "submitted")
# The store's ids follow key.sql; 2 is the key that knows a Workday or SmartRecruiters posting under any of its links.
KEY_VERSION = 2
# 3: Jev alone scores; the jobs an older store left waiting or passed over, with no score, are new again.
JEV_ONLY = 3
# 4: a job's id is its address, as the database's since 2026-11-09, and its key is kept beside it: the same posting under
# another of its links is known by the key, and never comes back as new, to be sent twice.
URL_IDS = 4
# 5: a round whose request got no answer used to set its jobs aside for good; those with no score are read again.
RETRY_SET_ASIDE = 5
# The jobs the person sees as tried, and what each status says in plain words.
# The sign each tried job has in the list: sent, sent but not confirmed, not sent.
SENT_MARKS = {"submitted": "✓", "unconfirmed": "?", "refused": "✗", "blocked": "✗", "failed": "✗"}
SENT_WORDS = {
    "submitted": "sent and confirmed",
    "unconfirmed": "sent, not confirmed",
    "refused": "refused by the form",
    "blocked": "blocked",
    "failed": "failed",
}
LEXICAL_SHARE = 0.5
# A spreadsheet runs a cell that starts like a formula; such a cell is written as text.
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
COLUMNS = ("When", "Company", "Role", "Status", "What the page said", "Outreach draft (not sent)", "Posting", "Final address", "Screenshot", "What was filled", "Page text")


@dataclass(frozen=True)
class Fit:
    """How well a posting fits the CV: how sure the decision model is that it is in line (0 to 1), the posting's keywords the CV
    shows, the ones it asks for that the CV does not, and the hard requirements the candidate does not meet."""

    certainty: float
    matched: tuple[str, ...] = field(default_factory=tuple)
    missing: tuple[str, ...] = field(default_factory=tuple)
    blockers: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Variant:
    """A resume tailored for one job, as it was kept: see tailor.py."""

    resume: dict[str, object]
    fit: Fit | None
    drafts: int
    refused: tuple[str, ...]
    base: bool
    pdf: Path
    model: str = ""
    at: str = ""


@dataclass(frozen=True)
class Proof:
    """What the page said after the click. Blank for a job that was not clicked."""

    at: str = ""
    url: str = ""
    verdict: str = ""
    evidence: str = ""
    text: str = ""
    screenshot: str = ""


@dataclass(frozen=True)
class Sent:
    """A job that was tried: when, its status and reason, and what the page said."""

    job: Job
    status: str
    note: str
    when: str
    proof: Proof
    cost: float | None = None
    # Why it was not sent, in one word: see apply.py.
    reason: str = ""
    # The note drafted for the recruiter, for the person to send: see outreach.py. Empty when there is none.
    outreach: str = ""


@dataclass(frozen=True)
class Stored:
    job: Job
    status: str
    score: float | None
    note: str | None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def safe_name(text: str) -> str:
    """A job's id as a file name."""
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")[:120]


def sent_word(item: Sent) -> str:
    return SENT_WORDS.get(item.status, item.status)


def said(item: Sent) -> str:
    """What the page said, or the reason the job was not sent."""
    return item.proof.evidence or item.note


def inert(cell: str) -> str:
    return "'" + cell if cell.startswith(FORMULA_START) else cell


def write_applied(path: Path, sent: list[Sent]) -> None:
    """applied.csv, written whole beside itself and renamed over the old one, so it is never half written."""
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        writer.writerow(COLUMNS)
        for item in sent:
            cells = (item.when, item.job.company, item.job.title, sent_word(item), said(item), item.outreach, item.job.url, item.proof.url, item.proof.screenshot, item.note, item.proof.text)
            writer.writerow(inert(cell) for cell in cells)
    os.replace(temp, path)


@dataclass(frozen=True)
class Cost:
    """What a group of applications took of the model: how many, how many sent, and the tokens and cost of each on average."""

    name: str
    applications: int
    sent: int
    tokens_in: int
    tokens_out: int
    cost: float
    # By run: when its first application started. By site: the run these are of.
    first: str = ""


@dataclass(frozen=True)
class Usage:
    """Model calls added up: how many, the tokens in (of them cached), the tokens out, the cost of the priced ones in dollars,
    and how many had no price."""

    stage: str
    calls: int
    tokens_in: int
    cached: int
    tokens_out: int
    cost: float
    unpriced: int


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._key_file = path.with_name("secret.key")
        self._db = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        self._db.execute(SCHEMA)
        self._db.execute(ANSWERS_SCHEMA)
        self._db.execute(ACCOUNTS_SCHEMA)
        self._db.execute(FIT_SCHEMA)
        self._db.execute(VARIANTS_SCHEMA)
        self._db.execute(USAGE_SCHEMA)
        self._db.execute(APPLICATION_COSTS_SCHEMA)
        self._db.execute(OUTREACH_SCHEMA)
        self._db.execute(LEARNED_SCHEMA)
        self._db.execute(SCRIPTS_SCHEMA)
        self._db.execute(TRACES_SCHEMA)
        self._db.execute(NOTES_SCHEMA)
        self._db.execute(RECIPES_SCHEMA)
        # The lessons each application running now carried, by its job: scored with its outcome (settle_notes).
        self._noted: dict[str, list[int]] = {}
        # The script replayed on each application running now, by its job: settled with its outcome (settle_scripts).
        self._replayed: dict[str, int] = {}
        # The applications whose replayed script is another site's: what they learn is kept for their own site beside it.
        self._borrowed: set[str] = set()
        # Answers left pending by an application that never ended (the app was closed during it) are not kept.
        self._db.execute("DELETE FROM learned_answers WHERE kept = 0")
        self._db.execute("DELETE FROM learned_scripts WHERE kept = 0")
        self._db.execute("CREATE INDEX IF NOT EXISTS resume_variants_job ON resume_variants (job_id)")
        # A store from before the way in was learned: every script it holds is a form's.
        script_columns = {row[1] for row in self._db.execute("PRAGMA table_info(learned_scripts)")}
        if "kind" not in script_columns:
            self._db.execute("ALTER TABLE learned_scripts ADD COLUMN kind TEXT NOT NULL DEFAULT 'form'")
            self._db.commit()
        # And from before scripts were borrowed by the vendor a site runs on: a vendor's site is its own family.
        if "family" not in script_columns:
            self._db.execute("ALTER TABLE learned_scripts ADD COLUMN family TEXT NOT NULL DEFAULT ''")
            self._db.execute("UPDATE learned_scripts SET family = site WHERE site NOT LIKE '%.%'")
            self._db.commit()
        # A store from before the cost was kept gets the column; the rows keep their nulls.
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(jobs)")}
        if "cost" not in columns:
            self._db.execute("ALTER TABLE jobs ADD COLUMN cost REAL")
            self._db.commit()
        if "key" not in columns:
            self._db.execute("ALTER TABLE jobs ADD COLUMN key TEXT")
            self._db.commit()
        if "reason" not in columns:
            self._db.execute("ALTER TABLE jobs ADD COLUMN reason TEXT")
            self._db.commit()
        self._db.execute("CREATE INDEX IF NOT EXISTS jobs_key ON jobs (key)")
        # A store from before scores were kept by their basis gets the column; its rows are stamped by stamp_scores.
        if "basis" not in {row[1] for row in self._db.execute("PRAGMA table_info(fit_scores)")}:
            self._db.execute("ALTER TABLE fit_scores ADD COLUMN basis TEXT")
            self._db.commit()
        if self._db.execute("PRAGMA user_version").fetchone()[0] < KEY_VERSION:
            self._rekey()
        if self._db.execute("PRAGMA user_version").fetchone()[0] < JEV_ONLY:
            # Jobs waiting or passed over that were never scored: Jev reads them again.
            self._db.execute("UPDATE jobs SET status = 'new' WHERE status IN ('shortlisted', 'passed_over') AND score IS NULL")
            self._db.execute(f"PRAGMA user_version = {JEV_ONLY}")
            self._db.commit()
        if self._db.execute("PRAGMA user_version").fetchone()[0] < URL_IDS:
            self._by_address()
        if self._db.execute("PRAGMA user_version").fetchone()[0] < RETRY_SET_ASIDE:
            self._db.execute("UPDATE jobs SET status = 'new' WHERE status = 'passed_over' AND score IS NULL")
            self._db.execute(f"PRAGMA user_version = {RETRY_SET_ASIDE}")
            self._db.commit()

    def _by_address(self) -> None:
        """Each job under its address, its key kept beside it. Two jobs with one address are one row, the one furthest along."""
        rows = self._db.execute("SELECT id, url, status, score FROM jobs").fetchall()
        rows.sort(key=lambda row: (PROGRESS.index(row[2]) if row[2] in PROGRESS else 0, row[3] or 0.0), reverse=True)
        self._db.execute("UPDATE jobs SET key = id WHERE key IS NULL")
        taken: set[str] = set()
        for job_id, url, _, _ in rows:
            if url in taken:
                self._db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
                continue
            taken.add(url)
            if job_id != url:
                self._db.execute("DELETE FROM jobs WHERE id = ?", (url,))
                self._db.execute("UPDATE jobs SET id = ? WHERE id = ?", (url, job_id))
                self._move_kept(job_id, url)
        self._db.execute(f"PRAGMA user_version = {URL_IDS}")
        self._db.commit()

    def _rekey(self) -> None:
        """The jobs stored before a key changed, under the key their link has now. Two that turn out to be one posting are
        one row, the one furthest along: a job sent under one link must not come back as new under the other, and be
        sent twice. Only Workday and SmartRecruiters links changed; the others keep their ids."""
        rows = self._db.execute("SELECT id, url, status, score FROM jobs").fetchall()
        moved: dict[str, list[tuple[str, str, float | None]]] = {}
        for (job_id, _, status, score), key in zip(rows, posting_keys([url for _, url, _, _ in rows]), strict=True):
            if key != job_id and key.startswith(("workday:", "smartrecruiters:")):
                moved.setdefault(key, []).append((job_id, status, score))
        for key, olds in moved.items():
            if self._db.execute("SELECT 1 FROM jobs WHERE id = ?", (key,)).fetchone():
                olds.append((key, *self._db.execute("SELECT status, score FROM jobs WHERE id = ?", (key,)).fetchone()))
            olds.sort(key=lambda old: (PROGRESS.index(old[1]) if old[1] in PROGRESS else 0, old[2] or 0.0), reverse=True)
            kept, *gone = olds
            self._db.executemany("DELETE FROM jobs WHERE id = ?", [(old[0],) for old in gone])
            self._db.execute("UPDATE jobs SET id = ? WHERE id = ?", (key, kept[0]))
            self._move_kept(kept[0], key)
        self._db.execute(f"PRAGMA user_version = {KEY_VERSION}")
        self._db.commit()

    def add_usage(self, used: tuple[str, str, str, int, int, int, float | None]) -> None:
        """One model call's use, in the ledger."""
        self._db.execute(
            "INSERT INTO usage (at, stage, job_id, model, tokens_in, cached, tokens_out, cost) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (_now(), *used)
        )
        self._db.commit()

    def add_application_cost(
        self, run: str, job_id: str, site: str, vendor: str, status: str, reason: str, steps: int, tokens: tuple[int, int, int], cost: float
    ) -> None:
        """What one application took of the model: `tokens` in, of them cached, and out."""
        self._db.execute(
            "INSERT INTO application_costs (at, run, job_id, site, vendor, status, reason, steps, tokens_in, cached, tokens_out, cost)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_now(), run, job_id, site, vendor, status, reason or "", steps, *tokens, cost),
        )
        self._db.commit()

    def costs_by_run(self, limit: int = 10) -> list[Cost]:
        """Each run's applications on average, the latest run first."""
        rows = self._db.execute(
            "SELECT run, COUNT(*), SUM(status IN ('submitted', 'unconfirmed')), AVG(tokens_in), AVG(tokens_out), AVG(cost), MIN(at)"
            " FROM application_costs GROUP BY run ORDER BY MIN(id) DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [Cost(row[0], row[1], row[2] or 0, round(row[3] or 0), round(row[4] or 0), row[5] or 0.0, row[6]) for row in rows]

    def costs_by_site(self, limit: int = 15) -> list[tuple[Cost, Cost]]:
        """Each site's applications on average in the first run it was in and in the latest, the busiest sites first."""
        sites = [row[0] for row in self._db.execute(
            "SELECT site FROM application_costs GROUP BY site ORDER BY COUNT(*) DESC, MAX(id) DESC LIMIT ?", (limit,)
        ).fetchall()]
        out = []
        for site in sites:
            runs = self._db.execute(
                "SELECT run, COUNT(*), SUM(status IN ('submitted', 'unconfirmed')), AVG(tokens_in), AVG(tokens_out), AVG(cost), MIN(at)"
                " FROM application_costs WHERE site = ? GROUP BY run ORDER BY MIN(id)",
                (site,),
            ).fetchall()
            first, last = runs[0], runs[-1]
            out.append(tuple(Cost(site, row[1], row[2] or 0, round(row[3] or 0), round(row[4] or 0), row[5] or 0.0, row[0]) for row in (first, last)))
        return out  # type: ignore[return-value]

    def usage(self, since: str = "") -> list[Usage]:
        """The ledger added up by stage, the calls at or after `since` (an ISO time; "" for all of them)."""
        rows = self._db.execute(
            "SELECT stage, COUNT(*), SUM(tokens_in), SUM(cached), SUM(tokens_out), SUM(cost), SUM(cost IS NULL) FROM usage WHERE at >= ?"
            " GROUP BY stage ORDER BY SUM(tokens_in) DESC",
            (since,),
        ).fetchall()
        return [Usage(row[0], row[1], row[2], row[3], row[4], row[5] or 0.0, row[6]) for row in rows]

    def usage_by_job(self, stage: str, limit: int = 20) -> list[tuple[str, Usage]]:
        """The ledger of one stage added up by job, the latest first: each job's company and title, and its use."""
        rows = self._db.execute(
            "SELECT usage.job_id, COALESCE(jobs.company || ': ' || jobs.title, usage.job_id), COUNT(*), SUM(usage.tokens_in),"
            " SUM(usage.cached), SUM(usage.tokens_out), SUM(usage.cost), SUM(usage.cost IS NULL) FROM usage"
            " LEFT JOIN jobs ON jobs.id = usage.job_id WHERE usage.stage = ? AND usage.job_id != '' GROUP BY usage.job_id"
            " ORDER BY MAX(usage.id) DESC LIMIT ?",
            (stage, limit),
        ).fetchall()
        return [(row[1], Usage(stage, row[2], row[3], row[4], row[5], row[6] or 0.0, row[7])) for row in rows]

    def _move_kept(self, old: str, new: str) -> None:
        """A job's fit and tailored resumes, under the id it has now: a job that changed id keeps what was paid for."""
        if old != new:
            self._db.execute("UPDATE OR REPLACE fit_scores SET job_id = ? WHERE job_id = ?", (new, old))
            self._db.execute("UPDATE resume_variants SET job_id = ? WHERE job_id = ?", (new, old))
            self._db.execute("UPDATE usage SET job_id = ? WHERE job_id = ?", (new, old))

    def close(self) -> None:
        self._db.close()

    def add(self, job: Job) -> bool:
        """Record a job seen in a search; True when it is new. A known job keeps its status and score."""
        return self.add_all([job]) == 1

    def add_all(self, jobs: list[Job], most: int | None = None) -> int:
        """Record the jobs a search found; how many are new. A known job keeps its status and score, and so does one
        known under another of its links: the same key is the same posting, and is not added again. With `most`, the jobs
        are taken in order until that many new ones are added, and the rest are left for a later search."""
        now = _now()
        new = 0
        # In parts: the keys of a few thousand links are computed only as far as the new jobs wanted reach.
        step = len(jobs) if most is None else max(most, 1) * 2
        for start in range(0, len(jobs), max(step, 1)):
            part = jobs[start : start + step]
            for job, key in zip(part, posting_keys([job.url for job in part]), strict=True):
                if most is not None and new >= most:
                    break
                # Only a link has a key worth comparing: another address entirely is another job.
                known = "SELECT 1 FROM jobs WHERE id = ? OR (key = ? AND url LIKE 'http%')" if job.url.startswith("http") else "SELECT 1 FROM jobs WHERE id = ?"
                if self._db.execute(known, (job.id, key) if job.url.startswith("http") else (job.id,)).fetchone():
                    continue
                self._db.execute(
                    "INSERT INTO jobs (id, key, company, title, location, url, apply_url, description, lexical, first_seen, updated)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (job.id, key, job.company, job.title, job.location, job.url, job.apply_url, job.description, job.lexical, now, now),
                )
                new += 1
            if most is not None and new >= most:
                break
        self._db.commit()
        return new

    @staticmethod
    def _job(row: sqlite3.Row) -> Job:
        return Job(row["id"], row["company"], row["title"], row["location"], row["url"], row["apply_url"], row["description"], row["lexical"])

    @classmethod
    def _stored(cls, row: sqlite3.Row) -> Stored:
        return Stored(cls._job(row), row["status"], row["score"], row["note"])

    def sent(self) -> list[Sent]:
        """Every job tried, the newest first."""
        marks = ",".join("?" * len(SENT_WORDS))
        rows = self._db.execute(
            f"SELECT jobs.*, outreach.note AS outreach FROM jobs LEFT JOIN outreach ON outreach.job_id = jobs.id"
            f" WHERE status IN ({marks}) ORDER BY COALESCE(sent_at, updated) DESC", tuple(SENT_WORDS)).fetchall()
        return [
            Sent(self._job(row), row["status"], row["note"] or "", row["sent_at"] or row["updated"], self._proof(row), row["cost"], row["reason"] or "",
                 row["outreach"] or "")
            for row in rows
        ]

    def set_outreach(self, job_id: str, contact: str, note: str, model: str) -> None:
        """The note drafted for this job's recruiter, in place of any before it."""
        self._db.execute(
            "INSERT INTO outreach (job_id, contact, note, model, at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(job_id) DO UPDATE SET"
            " contact = excluded.contact, note = excluded.note, model = excluded.model, at = excluded.at",
            (job_id, contact, note, model, _now()),
        )
        self._db.commit()

    def outreach(self, job_id: str) -> str:
        """The note drafted for this job's recruiter, or empty."""
        row = self._db.execute("SELECT note FROM outreach WHERE job_id = ?", (job_id,)).fetchone()
        return row["note"] if row else ""

    @staticmethod
    def _proof(row: sqlite3.Row) -> Proof:
        return Proof(row["sent_at"] or "", row["final_url"] or "", row["verdict"] or "", row["verdict_evidence"] or "", row["page_text"] or "", row["screenshot"] or "")

    def get(self, job_id: str) -> Stored | None:
        row = self._db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._stored(row) if row else None

    def with_status(self, status: str) -> list[Stored]:
        """The postings in this status, the best fit by title first."""
        rows = self._db.execute("SELECT * FROM jobs WHERE status = ? ORDER BY lexical DESC, rowid", (status,)).fetchall()
        return [self._stored(row) for row in rows]

    def forget_untried(self) -> None:
        """Every job the person has not applied to is dropped, so a new search lists its own jobs and no others. A job that
        was tried stays, with how it went."""
        marks = ",".join("?" * len(SENT_WORDS))
        self._db.execute(f"DELETE FROM jobs WHERE status NOT IN ({marks})", tuple(SENT_WORDS))
        self._db.commit()

    def all(self) -> list[Stored]:
        """What the person sees, the best first: the scored by the score and the title's fit together, then the rest by the title's fit."""
        items = [self._stored(row) for row in self._db.execute("SELECT * FROM jobs").fetchall()]
        scored = sorted(
            (item for item in items if item.score is not None),
            key=lambda item: (-(item.score + LEXICAL_SHARE * item.job.lexical), -item.job.lexical, item.job.id),
        )
        rest = sorted((item for item in items if item.score is None), key=lambda item: (-item.job.lexical, item.job.id))
        return scored + rest

    # The accounts the applications made, one per site: next time the model signs in instead of registering again.
    def account(self, host: str) -> tuple[str, str] | None:
        """The email an account was made with on this host, and when; None where there is none."""
        row = self._db.execute("SELECT email, made_at FROM accounts WHERE host = ?", (host.lower(),)).fetchone()
        return (row["email"], row["made_at"]) if row else None

    def set_account(self, host: str, email: str) -> None:
        self._db.execute(
            "INSERT INTO accounts (host, email, made_at) VALUES (?, ?, ?) ON CONFLICT(host) DO UPDATE SET email = excluded.email",
            (host.lower(), email, _now()),
        )
        self._db.commit()

    # The answers: what the person said about themselves, given to the model with the CV when a form is filled.
    def answers(self) -> dict[str, str]:
        """The answers in plain words. A secret one kept plain by an older AIHawk is sealed now, on this first read."""
        rows = self._db.execute("SELECT name, value FROM answers ORDER BY rowid").fetchall()
        for row in rows:
            if row["name"] in SECRET_ANSWERS and not is_sealed(row["value"]):
                self._db.execute("UPDATE answers SET value = ? WHERE name = ?", (seal(row["value"], self._key_file), row["name"]))
                self._db.commit()
        return {row["name"]: unseal(row["value"], self._key_file) for row in rows}

    def _at_rest(self, name: str, value: str) -> str:
        """How an answer is written to the store: sealed when it is a secret, as it is otherwise."""
        return seal(value, self._key_file) if name in SECRET_ANSWERS else value

    def answers_text(self) -> str:
        """The answers as the model reads them: one line each, name and value."""
        return "\n".join(f"{name}: {value}" for name, value in self.answers().items())

    def add_answers(self, answers: dict[str, str], source: str) -> None:
        """Answers that are new. One already there is kept: what the person said wins over what is read again from a CV."""
        rows = [(name, self._at_rest(name, value.strip()), source, _now()) for name, value in answers.items() if value and value.strip()]
        self._db.executemany("INSERT OR IGNORE INTO answers (name, value, source, updated) VALUES (?, ?, ?, ?)", rows)
        self._db.commit()

    def set_answer(self, name: str, value: str, source: str = "person") -> None:
        """One answer as the person changes it; an empty value removes it."""
        if value.strip():
            self._db.execute(
                "INSERT INTO answers (name, value, source, updated) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET value = excluded.value, source = excluded.source, updated = excluded.updated",
                (name, self._at_rest(name, value.strip()), source, _now()),
            )
        else:
            self._db.execute("DELETE FROM answers WHERE name = ?", (name,))
        self._db.commit()

    # Answers the model gave on forms that were sent, for the same questions on later forms (known.py).
    def learned(self) -> list[Learned]:
        """Every kept answer, the newest first."""
        rows = self._db.execute("SELECT question, answer, kind, company, tailored FROM learned_answers WHERE kept = 1 ORDER BY id DESC").fetchall()
        return [Learned(row["question"], row["answer"], row["kind"], row["company"], bool(row["tailored"])) for row in rows]

    def learn(self, job_id: str, answers: list[Learned]) -> None:
        """A form's answers, pending until its application ends (settle_learned). A question the form has an answer pending
        for already (the quick pass's, then the agent's on the same field) is kept once, its first answer."""
        pending = {row[0] for row in self._db.execute("SELECT norm FROM learned_answers WHERE job_id = ? AND kept = 0", (job_id,))}
        answers = [item for item in answers if words(item.question) not in pending and not pending.add(words(item.question))]
        self._db.executemany(
            "INSERT INTO learned_answers (question, norm, kind, answer, company, tailored, job_id, kept, updated) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)",
            [(item.question, words(item.question), item.kind, item.answer, item.company, int(item.tailored), job_id, _now()) for item in answers],
        )
        self._db.commit()

    def forget_pending(self, job_id: str) -> None:
        """A form's pending answers, dropped: the person changed the form, or it was not sent."""
        self._db.execute("DELETE FROM learned_answers WHERE job_id = ? AND kept = 0", (job_id,))
        self._db.commit()

    def settle_learned(self, job_id: str, sent: bool) -> int:
        """A form's pending answers kept when it was sent, each replacing an earlier answer to the same question (for the same
        company, when it was written for one); dropped otherwise. How many were kept."""
        if not sent:
            self.forget_pending(job_id)
            return 0
        rows = self._db.execute("SELECT id, norm, company, tailored FROM learned_answers WHERE job_id = ? AND kept = 0", (job_id,)).fetchall()
        for row in rows:
            if row["tailored"]:
                self._db.execute("DELETE FROM learned_answers WHERE kept = 1 AND norm = ? AND company = ?", (row["norm"], row["company"]))
            else:
                self._db.execute("DELETE FROM learned_answers WHERE kept = 1 AND norm = ? AND tailored = 0", (row["norm"],))
        self._db.execute("UPDATE learned_answers SET kept = 1, updated = ? WHERE job_id = ? AND kept = 0", (_now(), job_id))
        self._db.commit()
        return len(rows)

    def forget_learned(self, question: str = "") -> int:
        """Kept answers forgotten: those to `question`, or every one. How many."""
        if question:
            cursor = self._db.execute("DELETE FROM learned_answers WHERE norm = ?", (words(question),))
        else:
            cursor = self._db.execute("DELETE FROM learned_answers")
        self._db.commit()
        return cursor.rowcount

    # How forms were filled on sites with no fill script, to fill them again with no model (replay.py).
    def scripts(self, site: str, kind: str = "form") -> list[Script]:
        """The site's kept scripts of a kind (a form's, or a way in's: replay.SIGN_IN, replay.CREATE) that are not set aside, the
        most sent with first."""
        rows = self._db.execute(
            "SELECT id, site, body, successes, failures, kind, family FROM learned_scripts WHERE site = ? AND kind = ? AND kept = 1 AND demoted = 0"
            " ORDER BY successes DESC, id DESC",
            (site, kind),
        ).fetchall()
        # A script of a whole form before one of the pages a form got through before it failed (Script.partial).
        return sorted(self._scripts(rows), key=lambda script: script.partial)

    @staticmethod
    def _scripts(rows: list[sqlite3.Row]) -> list[Script]:
        return [
            script for row in rows
            if (script := Script.from_json(row["site"], row["body"], row["id"], row["successes"], row["failures"], row["kind"], row["family"]))
        ]

    # The most scripts of other sites read to find one with the same layout.
    LIKE_MOST = 300

    def scripts_like(self, kind: str = "form", family: str = "") -> list[Script]:
        """Every site's kept scripts of a kind, or only those of one family (the vendor a site runs on), the most sent first:
        to borrow from when a site has none of its own."""
        rows = self._db.execute(
            "SELECT id, site, body, successes, failures, kind, family FROM learned_scripts WHERE kind = ? AND kept = 1 AND demoted = 0"
            " AND (? = '' OR family = ?) ORDER BY successes DESC, id DESC LIMIT ?",
            (kind, family, family, self.LIKE_MOST),
        ).fetchall()
        return sorted(self._scripts(rows), key=lambda script: script.partial)

    def keep_script(self, job_id: str, script: Script) -> None:
        """A form's script, or its way in's, pending until its application ends; the latest one, when the form was made ready again."""
        self._db.execute("DELETE FROM learned_scripts WHERE job_id = ? AND kept = 0 AND kind = ?", (job_id, script.kind))
        self._db.execute(
            "INSERT INTO learned_scripts (site, shape, body, job_id, kept, updated, kind, family) VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
            (script.site, script.shape, script.to_json(), job_id, _now(), script.kind, script.family),
        )
        self._db.commit()

    def way_in_went(self, script_id: int, went: bool) -> None:
        """How a way-in script replayed went: through to the form, or not (set aside at DEMOTED_AT failures in a row)."""
        if went:
            self._db.execute("UPDATE learned_scripts SET successes = successes + 1, failures = 0, updated = ? WHERE id = ?", (_now(), script_id))
        else:
            self._db.execute(
                "UPDATE learned_scripts SET failures = failures + 1, demoted = (failures + 1 >= ?), updated = ? WHERE id = ?", (DEMOTED_AT, _now(), script_id)
            )
        self._db.commit()

    def _settle_way_in(self, job_id: str) -> None:
        """A way in the agent went through on this form, kept: it is noted only once the form was filled, so it worked. It takes
        the place of the site's script of the same kind and first page."""
        for pending in self._db.execute("SELECT id, site, shape, body, kind FROM learned_scripts WHERE job_id = ? AND kept = 0 AND kind != 'form'", (job_id,)).fetchall():
            same = self._db.execute(
                "SELECT id FROM learned_scripts WHERE site = ? AND kind = ? AND shape = ? AND kept = 1 ORDER BY id DESC", (pending["site"], pending["kind"], pending["shape"])
            ).fetchone()
            if same is not None:
                self._db.execute(
                    "UPDATE learned_scripts SET body = ?, successes = successes + 1, failures = 0, demoted = 0, updated = ? WHERE id = ?", (pending["body"], _now(), same["id"])
                )
                self._db.execute("DELETE FROM learned_scripts WHERE id = ?", (pending["id"],))
            else:
                self._db.execute("UPDATE learned_scripts SET kept = 1, successes = 1, updated = ? WHERE id = ?", (_now(), pending["id"]))

    def used_script(self, job_id: str, script_id: int, borrowed: bool = False) -> None:
        """That the form of `job_id` was replayed from the script `script_id`, `borrowed` from another site."""
        self._replayed[job_id] = script_id
        if borrowed:
            self._borrowed.add(job_id)

    def settle_scripts(self, job_id: str, sent: bool, form_fault: bool = False) -> str:
        """A form's pending script and the one replayed on it, settled with how its application ended. Sent: the pending
        script is kept, in place of the replayed one or of the site's script of the same shape, with one more success and no
        failures. Not sent: the pending one is dropped, and when the form itself went wrong (`form_fault`) the replayed one
        counts a failure, set aside at DEMOTED_AT in a row. What happened, in a word: kept, improved, demoted or nothing."""
        used = self._replayed.pop(job_id, None)
        borrowed = job_id in self._borrowed
        self._borrowed.discard(job_id)
        self._settle_way_in(job_id)
        pending = self._db.execute("SELECT id, site, shape, body FROM learned_scripts WHERE job_id = ? AND kept = 0 AND kind = 'form'", (job_id,)).fetchone()
        what = ""
        if sent:
            if pending is not None and borrowed and used is not None:
                # The other site's script did its part: counted a success there, and this site keeps its own.
                self._db.execute("UPDATE learned_scripts SET successes = successes + 1, failures = 0, updated = ? WHERE id = ?", (_now(), used))
                used = None
            if pending is not None:
                same = used
                if same is None and (row := self._db.execute(
                    "SELECT id FROM learned_scripts WHERE site = ? AND shape = ? AND kind = 'form' AND kept = 1 ORDER BY id DESC", (pending["site"], pending["shape"])
                ).fetchone()):
                    same = row["id"]
                if same is not None:
                    self._db.execute(
                        "UPDATE learned_scripts SET body = ?, shape = ?, successes = successes + 1, failures = 0, demoted = 0, updated = ? WHERE id = ?",
                        (pending["body"], pending["shape"], _now(), same),
                    )
                    self._db.execute("DELETE FROM learned_scripts WHERE id = ?", (pending["id"],))
                    what = "improved"
                else:
                    self._db.execute("UPDATE learned_scripts SET kept = 1, successes = 1, updated = ? WHERE id = ?", (_now(), pending["id"]))
                    what = "kept"
                # The pages a failed form got through, kept for this first page, give way to the whole form.
                self.drop_partials(pending["site"], pending["shape"])
            elif used is not None:
                self._db.execute("UPDATE learned_scripts SET successes = successes + 1, failures = 0, updated = ? WHERE id = ?", (_now(), used))
                what = "improved"
        else:
            self._db.execute("DELETE FROM learned_scripts WHERE job_id = ? AND kept = 0", (job_id,))
            if used is not None and form_fault:
                self._db.execute(
                    "UPDATE learned_scripts SET failures = failures + 1, demoted = (failures + 1 >= ?), updated = ? WHERE id = ?",
                    (DEMOTED_AT, _now(), used),
                )
                row = self._db.execute("SELECT demoted FROM learned_scripts WHERE id = ?", (used,)).fetchone()
                what = "demoted" if row and row["demoted"] else ""
        self._db.commit()
        return what

    def forget_scripts(self, site: str = "") -> int:
        """Kept scripts forgotten: the site's, or every one. How many."""
        if site:
            cursor = self._db.execute("DELETE FROM learned_scripts WHERE site = ?", (site,))
        else:
            cursor = self._db.execute("DELETE FROM learned_scripts")
        self._db.commit()
        return cursor.rowcount

    def set_score(self, job_id: str, score: float) -> None:
        self._db.execute("UPDATE jobs SET status = 'scored', score = ?, updated = ? WHERE id = ?", (score, _now(), job_id))
        self._db.commit()

    def set_fit(self, job_id: str, model: str, fit: Fit, basis: str | None = None) -> None:
        """The fit behind a job's score, replacing an earlier one, with the basis it was asked from."""
        self._db.execute(
            "INSERT OR REPLACE INTO fit_scores (job_id, model, certainty, matched, missing, blockers, at, basis) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (job_id, model, fit.certainty, json.dumps(list(fit.matched)), json.dumps(list(fit.missing)), json.dumps(list(fit.blockers)), _now(), basis),
        )
        self._db.commit()

    def stamp_scores(self, basis: str) -> int:
        """The fits kept before their basis was, of jobs still scored, marked as asked from `basis`: the CV and the question
        AIHawk starts with are the ones those scores came from. Other unstamped fits stay unstamped, and are never reused
        without asking. How many were stamped."""
        done = self._db.execute(
            "UPDATE fit_scores SET basis = ? WHERE basis IS NULL AND job_id IN (SELECT id FROM jobs WHERE score IS NOT NULL)", (basis,)
        ).rowcount
        self._db.commit()
        return done

    def reuse_scores(self, basis: str | None, to_score: Callable[[float], float]) -> int:
        """The new jobs that were scored before take that score back, with no model asked: those scored from `basis`, or with
        None every one, whatever it was scored from. How many."""
        rows = self._db.execute(
            "SELECT jobs.id, fit_scores.certainty FROM jobs JOIN fit_scores ON fit_scores.job_id = jobs.id"
            " WHERE jobs.status = 'new' AND (? IS NULL OR fit_scores.basis = ?)",
            (basis, basis),
        ).fetchall()
        now = _now()
        self._db.executemany("UPDATE jobs SET status = 'scored', score = ?, updated = ? WHERE id = ?", [(to_score(c), now, i) for i, c in rows])
        self._db.commit()
        return len(rows)

    def rescored(self, basis: str) -> list[int]:
        """The new jobs that were scored from another basis, an earlier CV or question, and would be scored again: the
        length of each one's description as stored, 0 when it is not yet."""
        rows = self._db.execute(
            "SELECT LENGTH(COALESCE(jobs.description, '')) FROM jobs JOIN fit_scores ON fit_scores.job_id = jobs.id"
            " WHERE jobs.status = 'new' AND (fit_scores.basis IS NULL OR fit_scores.basis != ?)",
            (basis,),
        ).fetchall()
        return [row[0] for row in rows]

    def fit(self, job_id: str) -> Fit | None:
        """The fit kept for a job; None for one scored before fits were kept, or not scored."""
        row = self._db.execute("SELECT certainty, matched, missing, blockers FROM fit_scores WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        return Fit(row["certainty"], *(tuple(json.loads(row[name])) for name in ("matched", "missing", "blockers")))

    def add_variant(self, job_id: str, variant: Variant) -> None:
        """A resume tailored for the job, kept beside the ones before it."""
        fit = variant.fit or Fit(0.0)
        self._db.execute(
            "INSERT INTO resume_variants (job_id, model, resume, certainty, matched, missing, blockers, drafts, refused, base, pdf, at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                job_id, variant.model, json.dumps(variant.resume, ensure_ascii=False), variant.fit.certainty if variant.fit else None,
                json.dumps(list(fit.matched)), json.dumps(list(fit.missing)), json.dumps(list(fit.blockers)),
                variant.drafts, json.dumps(list(variant.refused)), int(variant.base), str(variant.pdf), _now(),
            ),
        )
        self._db.commit()

    def variant(self, job_id: str) -> Variant | None:
        """The newest resume tailored for the job, or None."""
        row = self._db.execute("SELECT * FROM resume_variants WHERE job_id = ? ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
        if row is None:
            return None
        lists = (tuple(json.loads(row[name])) for name in ("matched", "missing", "blockers"))
        fit = None if row["certainty"] is None else Fit(row["certainty"], *lists)
        return Variant(json.loads(row["resume"]), fit, row["drafts"], tuple(json.loads(row["refused"])), bool(row["base"]), Path(row["pdf"]), row["model"], row["at"])

    def set_statuses(self, job_ids: list[str], status: str) -> None:
        self._db.executemany("UPDATE jobs SET status = ?, updated = ? WHERE id = ?", [(status, _now(), job_id) for job_id in job_ids])
        self._db.commit()

    def set_description(self, job_id: str, description: str) -> None:
        self._db.execute("UPDATE jobs SET description = ?, updated = ? WHERE id = ?", (description, _now(), job_id))
        self._db.commit()

    def set_status(self, job_id: str, status: str, note: str = "", reason: str = "") -> None:
        self._db.execute("UPDATE jobs SET status = ?, note = ?, reason = ?, updated = ? WHERE id = ?", (status, note, reason, _now(), job_id))
        self._db.commit()

    def set_cost(self, job_id: str, cost: float) -> None:
        self._db.execute("UPDATE jobs SET cost = ? WHERE id = ?", (cost, job_id))
        self._db.commit()

    def set_proof(self, job_id: str, proof: Proof) -> None:
        self._db.execute(
            "UPDATE jobs SET sent_at = ?, final_url = ?, verdict = ?, verdict_evidence = ?, page_text = ?, screenshot = ? WHERE id = ?",
            (proof.at or None, proof.url, proof.verdict, proof.evidence, proof.text, proof.screenshot, job_id),
        )
        self._db.commit()

    # What forms that did not go through teach (improve.py).
    def keep_partial(self, script: Script) -> str:
        """The pages a form got through before it failed, kept at once as the site's partial script (Script.partial): the next
        form there is filled through them with no model, and the agent starts where this one stopped. It takes the place of
        the site's partial script with the same first page when it goes further; one that goes no further is not kept. A site
        with a whole script of that first page keeps that. What happened: kept, improved or nothing."""
        rows = self._db.execute(
            "SELECT id, site, body, successes, failures, kind, family FROM learned_scripts WHERE site = ? AND shape = ? AND kind = 'form' AND kept = 1",
            (script.site, script.shape),
        ).fetchall()
        same = self._scripts(rows)
        if any(not old.partial for old in same):
            return ""
        for old in same:
            if len(old.pages) >= len(script.pages):
                return ""
            self._db.execute(
                "UPDATE learned_scripts SET body = ?, failures = 0, demoted = 0, updated = ? WHERE id = ?", (script.to_json(), _now(), old.id)
            )
            self._db.commit()
            return "improved"
        self._db.execute(
            "INSERT INTO learned_scripts (site, shape, body, job_id, kept, updated, kind, family) VALUES (?, ?, ?, '', 1, ?, 'form', ?)",
            (script.site, script.shape, script.to_json(), _now(), script.family),
        )
        self._db.commit()
        return "kept"

    def drop_partials(self, site: str, shape: str) -> None:
        """A site's partial scripts of a first page, gone once a whole form of it was kept."""
        for row in self._db.execute("SELECT id, site, body, successes, failures, kind, family FROM learned_scripts WHERE site = ? AND shape = ? AND kind = 'form'", (site, shape)).fetchall():
            for script in self._scripts([row]):
                if script.partial:
                    self._db.execute("DELETE FROM learned_scripts WHERE id = ?", (script.id,))
        self._db.commit()

    def add_trace(self, job_id: str, site: str, vendor: str, status: str, reason: str, cause: str, steps: int, body: dict[str, Any]) -> int:
        """A form that did not go through, as improve.trace_of made it; the site's oldest past TRACES_KEPT go. Its id."""
        cursor = self._db.execute(
            "INSERT INTO form_traces (at, job_id, site, vendor, status, reason, cause, steps, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_now(), job_id, site, vendor, status, reason or "", cause, steps, json.dumps(body, ensure_ascii=False)),
        )
        self._db.execute(
            "DELETE FROM form_traces WHERE site = ? AND id NOT IN (SELECT id FROM form_traces WHERE site = ? ORDER BY id DESC LIMIT ?)",
            (site, site, TRACES_KEPT),
        )
        self._db.commit()
        return int(cursor.lastrowid or 0)

    def traces(self, since: str = "", site: str = "", limit: int = 500) -> list[dict[str, Any]]:
        """The traces kept, the latest first: since a time, of one site."""
        rows = self._db.execute(
            "SELECT id, at, job_id, site, vendor, status, reason, cause, steps, body FROM form_traces WHERE at >= ? AND (? = '' OR site = ?)"
            " ORDER BY id DESC LIMIT ?",
            (since, site, site, limit),
        ).fetchall()
        out = []
        for row in rows:
            entry = dict(row)
            try:
                entry["body"] = json.loads(row["body"])
            except ValueError:
                entry["body"] = {}
            out.append(entry)
        return out

    def forget_site(self, site: str) -> int:
        """Everything learned about a site wiped: its scripts, lessons and traces. How many rows went."""
        gone = 0
        for sql in (
            "DELETE FROM learned_scripts WHERE site = ?",
            "DELETE FROM site_notes WHERE site = ?",
            "DELETE FROM form_traces WHERE site = ? OR vendor = ?",
        ):
            gone += self._db.execute(sql, (site, site) if sql.count("?") == 2 else (site,)).rowcount
        self._db.commit()
        return gone

    def add_notes(self, site: str, notes: list[str]) -> int:
        """Lessons for a site's forms, those not already kept; how many were new."""
        added = 0
        for note in notes:
            norm = words(note)
            if not norm or self._db.execute("SELECT 1 FROM site_notes WHERE site = ? AND norm = ?", (site, norm)).fetchone():
                continue
            self._db.execute("INSERT INTO site_notes (site, note, norm, at) VALUES (?, ?, ?, ?)", (site, note, norm, _now()))
            added += 1
        self._db.commit()
        return added

    def notes(self, site: str, limit: int = NOTES_USED) -> list[tuple[int, str]]:
        """A site's lessons not dropped, those that helped most first, then the newest."""
        rows = self._db.execute(
            "SELECT id, note FROM site_notes WHERE site = ? AND dropped = 0 ORDER BY (helped - hurt) DESC, id DESC LIMIT ?", (site, limit)
        ).fetchall()
        return [(row["id"], row["note"]) for row in rows]

    def used_notes(self, job_id: str, ids: list[int]) -> None:
        """That the form of `job_id` carried these lessons."""
        if ids:
            self._noted[job_id] = list(ids)

    def settle_notes(self, job_id: str, sent: bool, form_fault: bool = False) -> int:
        """The lessons a form carried, scored with how it went: sent, each helped; the form went wrong, each hurt, and one that has
        hurt NOTE_DROPPED_AT times and more than it helped is dropped. How many were dropped."""
        ids = self._noted.pop(job_id, [])
        if not ids or not (sent or form_fault):
            return 0
        marks = ",".join("?" * len(ids))
        if sent:
            self._db.execute(f"UPDATE site_notes SET helped = helped + 1 WHERE id IN ({marks})", ids)
            self._db.commit()
            return 0
        self._db.execute(f"UPDATE site_notes SET hurt = hurt + 1 WHERE id IN ({marks})", ids)
        cursor = self._db.execute(f"UPDATE site_notes SET dropped = 1 WHERE id IN ({marks}) AND hurt >= ? AND hurt > helped", [*ids, NOTE_DROPPED_AT])
        self._db.commit()
        return cursor.rowcount

    def recipe(self, sig: str, kind: str) -> str:
        """The way of filling that worked most on fields of this markup, while it has worked more than it failed; "" when none has."""
        row = self._db.execute(
            "SELECT strategy FROM widget_recipes WHERE sig = ? AND kind = ? AND successes > failures ORDER BY successes - failures DESC LIMIT 1",
            (sig, kind),
        ).fetchone()
        return row["strategy"] if row else ""

    def recipe_went(self, sig: str, kind: str, strategy: str, worked: bool) -> None:
        """How a way of filling went on a field of this markup."""
        self._db.execute(
            "INSERT INTO widget_recipes (sig, kind, strategy, successes, failures, updated) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (sig, kind, strategy) DO UPDATE SET successes = successes + excluded.successes,"
            " failures = failures + excluded.failures, updated = excluded.updated",
            (sig, kind, strategy, int(worked), int(not worked), _now()),
        )
        self._db.commit()

    def learned_counts(self) -> dict[str, dict[str, int]]:
        """What is learned, by site: whole scripts, partial ones, lessons in use, traces."""
        out: dict[str, dict[str, int]] = {}
        for row in self._db.execute("SELECT site, body, successes, failures, kind, family, id FROM learned_scripts WHERE kept = 1 AND demoted = 0 AND kind = 'form'"):
            for script in self._scripts([row]):
                entry = out.setdefault(script.site, {"scripts": 0, "partial": 0, "notes": 0, "traces": 0})
                entry["partial" if script.partial else "scripts"] += 1
        for row in self._db.execute("SELECT site, COUNT(*) AS n FROM site_notes WHERE dropped = 0 GROUP BY site"):
            out.setdefault(row["site"], {"scripts": 0, "partial": 0, "notes": 0, "traces": 0})["notes"] = row["n"]
        for row in self._db.execute("SELECT site, COUNT(*) AS n FROM form_traces GROUP BY site"):
            out.setdefault(row["site"], {"scripts": 0, "partial": 0, "notes": 0, "traces": 0})["traces"] = row["n"]
        return out

    def recipe_count(self) -> int:
        """How many kinds of field have a way of filling that works."""
        return int(self._db.execute("SELECT COUNT(DISTINCT sig || kind) FROM widget_recipes WHERE successes > failures").fetchone()[0])

    def outcomes_by_vendor(self, since: str = "") -> list[dict[str, Any]]:
        """Each vendor's applications since a time: how many, how many sent, turns and tokens on average."""
        rows = self._db.execute(
            "SELECT vendor, COUNT(*) AS tried, SUM(status IN ('submitted', 'unconfirmed')) AS sent, AVG(steps) AS steps, AVG(tokens_in) AS tokens,"
            " AVG(cost) AS cost FROM application_costs WHERE at >= ? AND reason != 'dry_run' GROUP BY vendor ORDER BY tried DESC",
            (since,),
        ).fetchall()
        return [dict(row) for row in rows]

