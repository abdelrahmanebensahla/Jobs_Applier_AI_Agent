"""The note to the recruiter: drafted by the quick model for each application sent, never sent, kept with the job, in applied.csv
and in the application's details, its tokens counted under outreach. No network."""

from __future__ import annotations

import asyncio
import csv
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import aihawk.session as session_module
from aihawk.apply import Outcome
from aihawk.database import Job
from aihawk.llm import STAGES
from aihawk.outreach import GENERIC, MAX_SENTENCES, named, note_text, short
from aihawk.session import Session
from aihawk.store import COLUMNS, Store

CV = "Ada Rossi\nBackend Engineer, Acme, 2019-2023\n- Built REST APIs in Django.\nSkills: Python, Django"
POSTING = "We build payments. Python and Django. Questions? Contact Maria Bianchi, Talent Partner."


class Notes:
    """A gateway that answers the outreach request with a scripted note, and counts its tokens."""

    def __init__(self, contact: str = "", body: str = "I applied for the Backend role. I built REST APIs in Django. Could we talk?") -> None:
        self.answer = {"contact": contact, "body": body}
        self.requests: list[dict[str, Any]] = []

    async def complete(self, **request: Any) -> Any:
        self.requests.append(request)
        usage = SimpleNamespace(prompt_tokens=300, completion_tokens=40)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(self.answer), tool_calls=None))], usage=usage)


def session_with(tmp_path: Path, client: Any, outcome: Outcome, monkeypatch: pytest.MonkeyPatch, description: str = POSTING) -> tuple[Session, str]:
    (tmp_path / "cv.md").write_text(CV, encoding="utf-8")
    (tmp_path / "data" / "cvs").mkdir(parents=True)
    (tmp_path / "data" / "cvs" / "original-cv.txt").write_text(CV, encoding="utf-8")
    session = Session(tmp_path)
    session._client = client  # type: ignore[assignment]
    session.config.cv.write_text(CV, encoding="utf-8")
    sent: list[str] = []

    async def apply_to_job(*_: Any, **__: Any) -> Outcome:
        return outcome

    monkeypatch.setattr(session_module, "apply_to_job", apply_to_job)
    job = Job("https://jobs.lever.co/acme/1", "Acme", "Backend Engineer", "Rome", "https://jobs.lever.co/acme/1", "a", description)
    session.store.add_all([job])
    item = session.store.get(job.id)
    assert item is not None
    asyncio.run(session.apply(item, sent.append))
    return session, job.id


def test_a_sent_application_gets_a_note_named_from_the_posting_in_the_store_and_applied_csv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = Notes(contact="Maria Bianchi", body="I applied for the Backend Engineer role at Acme — I built REST APIs in Django. Could we talk?")
    session, job_id = session_with(tmp_path, client, Outcome("submitted", "sent"), monkeypatch)
    (request,) = client.requests
    assert request["model"] == session.config.quick_model
    note = session.store.outreach(job_id)
    assert note.startswith("Hi Maria,\n\n") and "—" not in note and "–" not in note
    (item,) = session.store.sent()
    assert item.outreach == note
    with (tmp_path / "applied.csv").open(newline="", encoding="utf-8-sig") as file:
        rows = list(csv.reader(file))
    assert rows[1][COLUMNS.index("Outreach draft (not sent)")] == note
    session.close()


def test_its_tokens_are_counted_under_outreach_for_the_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    session, _ = session_with(tmp_path, Notes(), Outcome("submitted", "sent"), monkeypatch)
    assert "outreach" in STAGES
    (use,) = [use for use in session.store.usage() if use.stage == "outreach"]
    assert (use.calls, use.tokens_in, use.tokens_out) == (1, 300, 40)
    assert [name for name, _ in session.store.usage_by_job("outreach", 5)]
    session.close()


@pytest.mark.parametrize("status", ["blocked", "failed", "refused"])
def test_an_application_not_sent_gets_no_note_and_no_model_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    client = Notes()
    session, job_id = session_with(tmp_path, client, Outcome(status, "no"), monkeypatch)
    assert client.requests == [] and session.store.outreach(job_id) == ""
    session.close()


def test_a_note_that_cannot_be_drafted_leaves_the_sent_application_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Down:
        async def complete(self, **_: Any) -> Any:
            raise RuntimeError("the service is down")

    session, _ = session_with(tmp_path, Down(), Outcome("submitted", "sent"), monkeypatch)
    (item,) = session.store.sent()
    assert item.status == "submitted" and item.outreach == ""
    session.close()


def test_a_name_the_posting_does_not_write_is_never_used() -> None:
    assert named("Maria Bianchi", POSTING) == "Maria Bianchi"
    assert named("John Smith", POSTING) == ""
    assert named("", POSTING) == ""
    assert note_text("", "Body.").startswith(GENERIC + "\n\n")
    assert note_text("Dr. Rossi", "Body.").startswith("Hi Dr. Rossi,")


def test_the_note_is_kept_short_and_plain() -> None:
    body = " ".join(f"Sentence {number} — with a dash." for number in range(1, 9))
    kept = short(body)
    assert kept.count(".") == MAX_SENTENCES and "—" not in kept


def test_a_later_note_replaces_the_one_before(tmp_path: Path) -> None:
    store = Store(tmp_path / "jobs.db")
    store.set_outreach("j", "", "first", "m")
    store.set_outreach("j", "Ann", "second", "m")
    assert store.outreach("j") == "second"


def test_nothing_that_types_into_a_page_ever_sees_the_note() -> None:
    # The form filler and the mail sign-in are the only code that writes to a site: neither reads the note.
    source = Path(session_module.__file__).parent
    for name in ("apply.py", "browser_server.py"):
        assert "outreach" not in (source / name).read_text(encoding="utf-8")
