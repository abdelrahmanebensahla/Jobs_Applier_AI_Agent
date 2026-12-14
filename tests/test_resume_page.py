"""The tailored resume on its page: always exactly one page, nothing past the margins, each job once, and what has to go for it
the least relevant lines. The first tests use a stand-in for tectonic; the last ones typeset real resumes, when tectonic is here."""

from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader, PdfWriter

from aihawk import render
from aihawk.config import ConfigError
from aihawk.render import LAYOUTS, cut, escape, fit, latex, skill_groups, template_text, tidy
from aihawk.tailor import new_claims

RESUMES = Path(__file__).parent / "resumes"
TEMPLATE = template_text(Path("/nowhere"))


def sample(name: str) -> dict[str, Any]:
    return json.loads((RESUMES / f"{name}.json").read_text(encoding="utf-8"))


def job(title: str, bullets: int, length: int = 60) -> dict[str, Any]:
    return {
        "title": title,
        "company": "Acme",
        "location": "Rome",
        "dates": "2019 - 2023",
        "bullets": [f"{title} line {number} " + "x" * length for number in range(1, bullets + 1)],
    }


def resume(*jobs: dict[str, Any], **parts: Any) -> dict[str, Any]:
    return {
        "name": "Jane Doe",
        "headline": "",
        "contact": {"email": "jane@example.com", "phone": "", "location": "Rome", "links": []},
        "summary": "",
        "skills": ["Python"],
        "experience": list(jobs),
        "projects": [],
        "education": [],
        "other": [],
        **parts,
    }


# The resume, tidied for the page.


def test_a_job_written_twice_is_shown_once_with_its_lines() -> None:
    first = job("Engineer", 2)
    again = {**first, "bullets": [], "dates": " 2019 - 2023 "}
    tidied = tidy(resume(first, again, {**first, "bullets": [first["bullets"][0], "One more."]}))
    assert len(tidied["experience"]) == 1
    assert tidied["experience"][0]["bullets"] == [*first["bullets"], "One more."]


def test_no_dash_a_blank_line_or_a_repeated_skill_reaches_the_page() -> None:
    tidied = tidy(resume(job("Engineer", 0) | {"bullets": ["Shipped it — fast.", "  ", "Shipped it — fast."]}, skills=["Go", "go", " ", "SQL"]))
    assert tidied["experience"][0]["bullets"] == ["Shipped it, fast."]
    assert tidied["skills"] == ["Go", "SQL"]


def test_a_projects_list_of_tools_is_shown_apart_from_its_bullets() -> None:
    projects = [
        {"name": "Job Cannon", "bullets": ["Next.js, TypeScript, Claude API, Stripe", "Built and run it, with 30 paying subscribers."]},
        {"name": "Notes", "bullets": ["Wrote it in a weekend, with tests, docs, and a CLI."]},
    ]
    tidied = tidy(resume(projects=projects))
    assert tidied["projects"][0]["stack"] == "Next.js, TypeScript, Claude API, Stripe"
    assert tidied["projects"][0]["bullets"] == ["Built and run it, with 30 paying subscribers."]
    assert tidied["projects"][1]["stack"] == "" and len(tidied["projects"][1]["bullets"]) == 1


def test_labelled_skills_make_one_line_each() -> None:
    skills = ["Languages: TypeScript", "Python", "AI / LLM: Claude API", "prompt design", "Data & Infra: PostgreSQL"]
    assert skill_groups(skills) == [
        {"label": "Languages", "items": ["TypeScript", "Python"]},
        {"label": "AI / LLM", "items": ["Claude API", "prompt design"]},
        {"label": "Data & Infra", "items": ["PostgreSQL"]},
    ]
    assert skill_groups(["Go", "SQL"]) == [{"label": "", "items": ["Go", "SQL"]}]


def test_a_long_word_may_break_and_a_plain_link_stays_whole_and_clickable() -> None:
    assert escape("see github.com/someone/a-very-long-repository-name") == (
        r"see github.\allowbreak{}com/\allowbreak{}someone/\allowbreak{}a-\allowbreak{}very-\allowbreak{}long-\allowbreak{}"
        r"repository-\allowbreak{}name"
    )
    assert escape("short words stay as they are") == "short words stay as they are"
    links = ["linkedin.com/in/someone-with-a-long-name", "https://example.com/a_b%20c"]
    source = latex(resume(contact={"email": "jane@example.com", "phone": "", "location": "", "links": links}), TEMPLATE)
    assert r"\href{https://linkedin.com/in/someone-with-a-long-name}{linkedin.\allowbreak{}com" in source
    assert r"\href{mailto:jane@example.com}{jane@example.com}" in source
    # An address with a character LaTeX reads is shown, not linked.
    assert r"\mbox{example.com/a\_b\%20c}" in source
    assert r"\href{https://example.com/a" not in source


def test_a_job_listed_twice_is_refused_by_the_check() -> None:
    base = resume(job("Engineer", 1))
    cv = "Jane Doe jane@example.com Rome Python Engineer Acme Rome 2019 - 2023 " + base["experience"][0]["bullets"][0]
    assert new_claims(base, base, cv) == []
    twice = copy.deepcopy(base)
    twice["experience"].append({**base["experience"][0], "bullets": []})
    assert any("listed twice" in claim for claim in new_claims(base, twice, cv))


# Leaving lines out.


def test_the_last_lines_of_the_longest_lists_go_first_and_jobs_and_schools_stay() -> None:
    projects = [{"name": "Tool", "stack": "", "bullets": ["p1", "p2", "p3", "p4"]}]
    education = [{"degree": "BSc", "school": "Sapienza", "dates": "2018", "details": ["d1"]}]
    other = [{"heading": "Languages", "items": ["Italian", "English"]}]
    page = tidy(resume(job("Lead", 5), job("Dev", 3), projects=projects, education=education, other=other, summary="One. Two."))
    gone = []
    while (what := cut(page)) is not None:
        gone.append(what)
    assert gone[:4] == ["a bullet: Lead line 5 " + "x" * 60, "a bullet: p4", "a bullet: Lead line 4 " + "x" * 60, "a bullet: p3"]
    # Two lists as long: the later one's line goes first.
    assert gone[4:6] == ["a bullet: Dev line 3 " + "x" * 60, "a bullet: Lead line 3 " + "x" * 60]
    assert gone[6:] == [
        "the project Tool",
        "a detail: d1",
        "Languages: English",
        "Languages: Italian",
        "a bullet: Dev line 2 " + "x" * 60,
        "the summary's sentence: Two.",
        "the summary's sentence: One.",
        "a bullet: Dev line 1 " + "x" * 60,
    ]
    assert [entry["title"] for entry in page["experience"]] == ["Lead", "Dev"] and len(page["experience"][0]["bullets"]) == 2
    assert page["education"][0]["school"] == "Sapienza"


# The check after each typesetting, with a stand-in for tectonic.


def stand_in(monkeypatch: pytest.MonkeyPatch, room: dict[str, int], overfull: float = 0.0, least: int = 1) -> list[str]:
    """A tectonic that makes as many pages as the bullets need, `room` saying how many fit on a page at each margin, and logs
    what the real one logs. Each source it was given is kept."""
    sources: list[str] = []

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        tex = Path(command[-1])
        source = tex.read_text(encoding="utf-8")
        sources.append(source)
        size = re.search(r"\\documentclass\[(\d+)pt\]", source).group(1)  # type: ignore[union-attr]
        margin = size + "/" + re.search(r"margin=([\d.]+)in", source).group(1)  # type: ignore[union-attr]
        items = source.count(r"\item ")
        pages = max(least, -(-items // room.get(margin, 4)))
        writer = PdfWriter()
        for _ in range(pages):
            writer.add_blank_page(612, 792)
        writer.write(tex.with_suffix(".pdf"))
        last = items - (pages - 1) * room.get(margin, 4)
        log = f"AIHAWK-FIT used={last * 24}.0pt goal=700.0pt lead=12.0pt width=500.0pt size=10.0pt\n"
        if overfull:
            log += f"Overfull \\hbox ({overfull}pt too wide) in paragraph at lines 44--44\n"
        tex.with_suffix(".log").write_text(log, encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(render, "tectonic", lambda: "/usr/bin/tectonic")
    monkeypatch.setattr(render.subprocess, "run", run)
    return sources


def test_one_that_fits_is_set_at_the_roomiest_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sources = stand_in(monkeypatch, {"11/0.70": 8})
    made = fit(resume(job("Engineer", 6)), tmp_path, "jane", TEMPLATE)
    assert made.layout == LAYOUTS[0] and made.left_out == () and len(sources) == 1
    assert len(PdfReader(made.pdf).pages) == 1


def test_one_over_a_page_is_set_tighter_until_it_fits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sources = stand_in(monkeypatch, {"11/0.70": 4, "11/0.60": 5, "10/0.60": 7})
    made = fit(resume(job("Engineer", 7)), tmp_path, "jane", TEMPLATE)
    assert made.layout == LAYOUTS[2] and made.left_out == () and len(sources) == 3
    assert len(PdfReader(made.pdf).pages) == 1 and made.resume["experience"][0]["bullets"] == resume(job("Engineer", 7))["experience"][0]["bullets"]


def test_at_the_tightest_the_least_relevant_lines_go_until_it_fits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sources = stand_in(monkeypatch, {"10/0.50": 8})
    made = fit(resume(job("Lead", 6), job("Dev", 6)), tmp_path, "jane", TEMPLATE)
    assert len(PdfReader(made.pdf).pages) == 1 and made.layout == LAYOUTS[-1]
    kept = [len(entry["bullets"]) for entry in made.resume["experience"]]
    assert sum(kept) <= 8 and min(kept) >= 1 and len(made.left_out) == 12 - sum(kept)
    # Every source that was typeset last is the one on the page, each job in it.
    assert sources[-1].count(r"\item ") == sum(kept) and "Lead" in sources[-1] and "Dev" in sources[-1]


def test_a_resume_that_can_never_fit_is_refused_not_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Two pages whatever is left out: once nothing more can go, it is refused.
    sources = stand_in(monkeypatch, {"10/0.50": 2}, least=2)
    with pytest.raises(ConfigError, match="could not fit on one page"):
        fit(resume(*[job(f"Job {number}", 2) for number in range(4)]), tmp_path, "jane", TEMPLATE)
    assert all(f"Job {number}" in sources[-1] for number in range(4))


def test_a_line_past_the_margin_is_refused_not_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stand_in(monkeypatch, {"11/0.70": 8}, overfull=40.0)
    with pytest.raises(ConfigError, match="past the page's margin"):
        fit(resume(job("Engineer", 2)), tmp_path, "jane", TEMPLATE)


def test_a_line_just_over_the_margin_by_less_than_a_point_is_not_seen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stand_in(monkeypatch, {"11/0.70": 8}, overfull=0.4)
    assert fit(resume(job("Engineer", 2)), tmp_path, "jane", TEMPLATE).left_out == ()


# Real resumes, really typeset.

needs_tectonic = pytest.mark.skipif(shutil.which("tectonic") is None, reason="tectonic is not installed")


def stress() -> dict[str, Any]:
    """Far too much for a page, with a long link and a long word that no space breaks."""
    long_link = "github.com/someone-with-a-long-handle/an-extremely-long-repository-name-for-testing"
    base = sample("dense")
    base["contact"]["links"].append(long_link)
    base["experience"] += [job(f"Engineer {number}", 6, 140) for number in range(4)]
    base["experience"][0]["bullets"][0] += " Released as supercalifragilisticexpialidociouslyunbreakableidentifier_v2."
    return base


@needs_tectonic
@pytest.mark.parametrize("name", ["short", "typical", "dense", "stress"])
def test_a_real_resume_is_one_page_with_nothing_past_its_margins(name: str, tmp_path: Path) -> None:
    given = stress() if name == "stress" else sample(name)
    made = fit(given, tmp_path, name, TEMPLATE)
    assert len(PdfReader(made.pdf).pages) == 1
    log = made.pdf.with_suffix(".log").read_text(encoding="utf-8", errors="replace")
    assert "Overfull \\hbox" not in log
    text = " ".join(PdfReader(made.pdf).pages[0].extract_text().split())
    # Every job and school is on the page, whatever had to go.
    for entry in given["experience"]:
        assert entry["title"] in text
    for school in given["education"]:
        assert school["degree"] in text
    if name == "short":
        assert made.layout == LAYOUTS[0] and made.left_out == ()
    if name == "stress":
        assert made.layout == LAYOUTS[-1] and made.left_out
