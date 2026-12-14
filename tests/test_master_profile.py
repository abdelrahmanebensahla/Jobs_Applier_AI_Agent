"""Tailoring that keeps a draft, and the master profile it draws from: the draft held to the base where nothing may change, the
master profile read from any file and kept outside the code's folder, its items chosen per posting with no model, and the check
that takes what it states as the CV's own. No network: a stand-in answers the model calls."""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from aihawk.cli import main
from aihawk.config import Config, ConfigError
from aihawk.database import Job
from aihawk.master import MASTER_FILE, import_master, items, master_path, master_text, read_master, relevant
from aihawk.tailor import anchor, new_claims, tailor
from test_tailor import BASE, CV, FIT, JOB, Gateway, draft, fake_tectonic, make_session

# What every tailoring on 2026-12-14 came to: a CV whose project's name has an en dash, which no draft may write, so that each
# draft named the project another way and was refused, and the base stood.
DASHED_CV = CV + "\nJob Cannon – AI resume-to-job matching SaaS\n- Built software that scores resumes against postings.\nData & Infra: PostgreSQL, Docker"
DASHED = copy.deepcopy(BASE)
DASHED["projects"] = [{"name": "Job Cannon – AI resume-to-job matching SaaS", "bullets": ["Built software that scores resumes against postings."]}]
DASHED["skills"] = ["Python", "Django", "Data & Infra: PostgreSQL, Docker"]
POSTING = Job("acme-2", "Bestco", "Software Engineer", "Rome", "https://jobs.example/2", "https://jobs.example/2", "We build software and REST APIs in Python and Django.")


def written(**changes: Any) -> dict[str, Any]:
    """A draft as the model writes one for DASHED: the project's name without the dash, the skills regrouped."""
    resume = copy.deepcopy(DASHED)
    resume["projects"] = [{"name": "Job Cannon, AI resume-to-job matching SaaS", "bullets": ["Built software that scores resumes against postings."]}]
    resume["skills"] = ["Python", "Django", "Data & Infrastructure: Docker, PostgreSQL"]
    resume["headline"] = "Python developer building Software and REST APIs."
    resume.update(changes)
    return resume


def run(gateway: Gateway, base: dict[str, Any] = DASHED, cv: str = DASHED_CV, library: str = "", job: Job = POSTING) -> Any:
    return asyncio.run(tailor(gateway, "deepseek/forms", "deepseek/decide", cv, base, job, FIT, "Is it in line?", library=library))  # type: ignore[arg-type]


# Why no resume was kept.


def test_a_draft_that_drops_the_dash_from_a_project_name_is_kept() -> None:
    made = run(Gateway(drafts=[written()], scores=[90]))
    assert not made.base and made.refused == ()
    assert made.resume["projects"][0]["name"] == "Job Cannon, AI resume-to-job matching SaaS"


def test_a_plain_word_the_posting_writes_in_lower_case_is_not_a_name() -> None:
    claims = new_claims(DASHED, written(), DASHED_CV, posting=POSTING.description)
    assert claims == []
    # A name the CV does not have is still refused, capitalised or not.
    assert any("'Kubernetes'" in claim for claim in new_claims(DASHED, written(headline="Runs Software on Kubernetes."), DASHED_CV, posting=POSTING.description))


def test_a_skill_line_regrouped_is_checked_item_by_item() -> None:
    assert new_claims(DASHED, written(skills=["Infrastructure: Docker, PostgreSQL (tuned, indexed)"]), DASHED_CV + " PostgreSQL (tuned, indexed)", posting="infrastructure") == []
    claims = new_claims(DASHED, written(skills=["Data & Infra: Docker, Terraform"]), DASHED_CV)
    assert claims == ["the skill 'Terraform', which the CV does not state"]


def test_a_draft_that_rewrites_a_job_or_turns_the_project_into_one_is_held_to_the_base() -> None:
    job = {**DASHED["experience"][0], "dates": "2019 - Present", "company": "ACME"}
    invented = {"title": "Founder", "company": "Job Cannon", "location": "", "dates": "2024 - Present", "bullets": ["Built it."]}
    held = anchor(DASHED, written(experience=[invented, job, copy.deepcopy(job)], name="J. Doe"))
    assert [entry["company"] for entry in held["experience"]] == ["Acme"] and held["experience"][0]["dates"] == "2019-2023"
    assert held["name"] == "Jane Doe" and held["experience"][0]["bullets"] == job["bullets"]
    made = run(Gateway(drafts=[written(experience=[invented, job])], scores=[90]))
    assert not made.base and made.resume["experience"][0]["company"] == "Acme"


def test_a_job_left_out_is_put_back_and_an_empty_one_dropped() -> None:
    held = anchor(DASHED, written(experience=[{"title": "", "company": "", "location": "", "dates": "", "bullets": []}]))
    assert held["experience"] == DASHED["experience"]


# The master profile.

LIBRARY = """# Skills
- Terraform, Kubernetes
- Figma

# Experience
## Data Engineer · Initech · Milan · 2016-2018
- Moved 40 pipelines to Kubernetes.
- Ran the team's Figma library.

# Projects
## Payments platform
- Built a payments ledger in Go.
"""


def test_what_the_master_profile_states_is_accepted_and_nothing_else() -> None:
    extra = {"title": "Data Engineer", "company": "Initech", "location": "Milan", "dates": "2016-2018", "bullets": ["Moved 40 pipelines to Kubernetes."]}
    tailored = written(
        skills=["Python", "Terraform", "Kubernetes"],
        experience=[*DASHED["experience"], extra],
        projects=[*written()["projects"], {"name": "Payments platform", "bullets": ["Built a payments ledger in Go."]}],
    )
    assert new_claims(DASHED, anchor(DASHED, tailored, LIBRARY), DASHED_CV, FIT.missing, POSTING.description, LIBRARY) == []
    # Without the master profile, each of them is refused.
    without = new_claims(DASHED, tailored, DASHED_CV, FIT.missing, POSTING.description)
    assert any("Terraform" in claim for claim in without) and any("Initech" in claim.title() for claim in without)
    assert any("Payments platform" in claim for claim in without) and any("40" in claim for claim in without)
    # A job the master profile does not hold is dropped, not kept.
    made_up = {"title": "CTO", "company": "Globex", "location": "", "dates": "2020", "bullets": []}
    assert [entry["company"] for entry in anchor(DASHED, written(experience=[*DASHED["experience"], made_up]), LIBRARY)["experience"]] == ["Acme"]
    assert any("'Rust'" in claim for claim in new_claims(DASHED, written(skills=["Rust"]), DASHED_CV, library=LIBRARY))


def test_the_master_profile_is_shown_to_the_rewrite_and_its_facts_kept() -> None:
    gateway = Gateway(drafts=[written(skills=["Python", "Kubernetes"])], scores=[90])
    made = run(gateway, library=LIBRARY)
    assert not made.base and "Kubernetes" in made.resume["skills"]
    asked = gateway.asked("tailored_resume")[0]["messages"][1]["content"]
    assert "<library>" in asked and "Moved 40 pipelines to Kubernetes." in asked


def test_without_a_master_profile_no_library_is_sent() -> None:
    gateway = Gateway(drafts=[written()], scores=[90])
    run(gateway)
    assert "<library>" not in gateway.asked("tailored_resume")[0]["messages"][1]["content"]


def test_the_items_that_matter_to_the_posting_are_chosen_within_the_budget() -> None:
    lines = ["# Experience", "## Analyst · Initech · 2015"]
    lines += [f"- Wrote reports on topic {number} for the board." for number in range(200)]
    lines += ["- Built Kubernetes operators in Go for the payments team.", "# Hobbies", "- Sailing and chess."]
    text = "\n".join(lines)
    chosen = relevant(text, "Platform engineer: Go, Kubernetes, payments.", ("Kubernetes",), budget=400)
    assert "Built Kubernetes operators in Go" in chosen and "## Experience > Analyst · Initech · 2015" in chosen
    assert len(chosen) <= 400 + 40 and "Sailing" not in chosen
    # A small profile goes whole.
    assert relevant(LIBRARY, "anything") == LIBRARY.strip()


def test_items_are_read_under_their_headings() -> None:
    found = items(LIBRARY)
    assert found[0].section == "Skills" and found[0].text == "Terraform, Kubernetes"
    assert any(item.section == "Experience > Data Engineer · Initech · Milan · 2016-2018" and item.text.startswith("Moved 40") for item in found)


def test_yaml_and_json_are_turned_into_headings_and_bullets(tmp_path: Path) -> None:
    data = {
        "skills": ["Terraform", "Kubernetes"],
        "experience": [{"title": "Data Engineer", "company": "Initech", "dates": "2016–2018", "achievements": ["Moved 40 pipelines."]}],
        "education": [{"degree": "MSc Data Science", "school": "Polimi"}],
    }
    (tmp_path / "me.yaml").write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "me.json").write_text(json.dumps(data), encoding="utf-8")
    for name in ("me.yaml", "me.json"):
        text = read_master(tmp_path / name)
        assert "## Data Engineer · Initech · 2016-2018" in text and "- Moved 40 pipelines." in text and "- Terraform" in text
        assert "–" not in text and "## MSc Data Science · Polimi" in text
    (tmp_path / "bad.json").write_text("{nope", encoding="utf-8")
    with pytest.raises(ConfigError, match="could not be read"):
        read_master(tmp_path / "bad.json")


def test_the_master_profile_is_kept_in_the_data_folder_and_replaced(tmp_path: Path) -> None:
    config = Config(workspace=tmp_path / "home")
    given = tmp_path / "me.md"
    given.write_text(LIBRARY, encoding="utf-8")
    kept, found = import_master(config, given)
    assert kept == config.data_dir / "profile" / MASTER_FILE == master_path(config) and len(found) == 5
    assert master_text(config) == LIBRARY
    given.write_text("# Skills\n- Rust, and nothing else of note.\n", encoding="utf-8")
    import_master(config, given)
    assert "Terraform" not in master_text(config)
    assert master_text(Config(workspace=tmp_path / "nobody")) == ""


def test_the_command_line_keeps_the_master_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIHAWK_HOME", str(tmp_path / "home"))
    given = tmp_path / "me.md"
    given.write_text(LIBRARY, encoding="utf-8")
    result = CliRunner().invoke(main, ["--profile", str(given)])
    assert result.exit_code == 0 and "Master profile kept: 5 lines" in result.output
    assert "Terraform" in (tmp_path / "home" / "data" / "profile" / MASTER_FILE).read_text(encoding="utf-8")


def test_the_session_tailors_from_the_master_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_tectonic(monkeypatch)
    gateway = Gateway(drafts=[draft(skills=["Python", "Terraform"])], scores=[60, 90])
    session = make_session(tmp_path, gateway)
    given = tmp_path / "me.md"
    given.write_text(LIBRARY, encoding="utf-8")
    import_master(session.config, given)
    item = session.store.get(JOB.id)
    assert item is not None
    variant = asyncio.run(session.tailor(item, lambda line: None))
    assert not variant.base and "Terraform" in variant.resume["skills"]
    assert "<library>" in gateway.asked("tailored_resume")[0]["messages"][1]["content"]
    session.close()
