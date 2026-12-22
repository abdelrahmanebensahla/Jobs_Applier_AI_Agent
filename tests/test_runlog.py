"""The log each application leaves (aihawk.runlog): whole enough to find why it failed, with nothing of the person in it."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from aihawk import apply as apply_module
from aihawk import runlog
from aihawk import session as session_module
from aihawk.apply import Outcome
from aihawk.database import Job
from aihawk.runlog import Cleaner, RunLog
from aihawk.session import Session
from fakes import ScriptedBrowser, ScriptedModel, tool_call

CV = "# Ada Rossi\nada@example.org, +1 201 555 0142, linkedin.com/in/adarossi\nFive years of Python and task-management skills."
PASSWORD = 'pa"ss\\word-9'
ANSWERS = {
    "email": "ada@example.org", "phone": "+1 201 555 0142", "first_name": "Ada", "last_name": "Rossi", "address": "12 Long Street",
    "website": "none", "account_password": PASSWORD,
}
PERSONAL = ("ada@example.org", "ada%40example.org", "555 0142", "5550142", "555-0142", "Rossi", "12 Long Street", "adarossi", 'pa"ss', "word-9")
URL = "https://careers.example.org/jobs/1"


@pytest.fixture(autouse=True)
def quick_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apply_module, "SEND_POLL_S", 0.05)
    monkeypatch.setattr(apply_module, "SEND_WAIT_S", 6)


def person(tmp_path: Path, model: Any, url: str = URL) -> tuple[Session, Any]:
    """A session of a person with a CV and answers, its model scripted, and one job to apply to."""
    (tmp_path / "cv.md").write_text(CV, encoding="utf-8")
    (tmp_path / "data" / "cvs").mkdir(parents=True)
    (tmp_path / "data" / "cvs" / "original-cv.pdf").write_bytes(b"%PDF-1.4 Ada Rossi")
    session = Session(tmp_path)
    session._client = model
    session.store.add_answers(ANSWERS, "person")
    session.store.set_answer("account_password", PASSWORD)
    session.store.add_all([Job(url, "Acme & Co", "Engineer", "Rome", url, "a", "")])
    [item] = session.store.all()
    return session, item


def logged(tmp_path: Path) -> tuple[Path, dict[str, Any], list[dict[str, Any]]]:
    [folder] = (tmp_path / "data" / "runs").iterdir()
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    return folder, json.loads((folder / "summary.json").read_text(encoding="utf-8")), events


def written(folder: Path) -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in folder.iterdir() if path.suffix != ".png")


def server(monkeypatch: pytest.MonkeyPatch, browser: Any) -> None:
    async def list_tools() -> SimpleNamespace:
        return SimpleNamespace(tools=[])

    browser.list_tools = list_tools

    @asynccontextmanager
    async def started(*_: Any, **__: Any) -> AsyncIterator[tuple[Any, str]]:
        yield browser, ""

    monkeypatch.setattr(apply_module, "_server", started)


# What is taken out.
def test_the_person_is_taken_out_however_it_is_written_and_the_pages_words_stay() -> None:
    clean = Cleaner(ANSWERS, CV, [PASSWORD]).text
    told = clean(
        "ada@example.org ada%40example.org (201) 555-0142 +12015550142 2015550142 https://www.linkedin.com/in/adarossi?x=1 Ada Rossi "
        "12 Long Street 12+Long+Street " + PASSWORD + " " + json.dumps(PASSWORD)
    )
    assert not [part for part in (*PERSONAL, "2015550142") if part in told]
    # Inside other words, and as plain answers, nothing is touched: "Ada" is in "Canada", "none" is an answer.
    assert clean("Canada, task-management skills, none of these, job 4815162342") == "Canada, task-management skills, none of these, job 4815162342"


def test_keys_and_sign_in_tokens_are_taken_out() -> None:
    clean = Cleaner().text
    told = clean('{"csrfToken": "abc123def456", "error": "Phone is invalid"} sk-0123456789abcdef0123 eyJhbGciOiJIUzI1NiJ9.eyJzdWIi.c2ln /x?session_id=99aa88bb&step=2')
    assert not [part for part in ("abc123def456", "sk-0123", "eyJ", "99aa88bb") if part in told]
    assert "Phone is invalid" in told and "step=2" in told


def test_the_mailbox_is_not_kept_and_a_code_from_it_is_hidden_wherever_it_goes(tmp_path: Path) -> None:
    run = RunLog(tmp_path / "run", Cleaner())
    run.call("browser_navigate", {"url": "https://mail.google.com/mail/u/0/"}, "ok", False, 0.1, True)
    run.call("browser_read_text", {"selector": "body"}, "Dr Bianchi: your results. Acme: your code is 482913, sent in 2026", False, 0.1, False)
    run.call("browser_navigate", {"url": URL}, "back", False, 0.1, False)
    run.call("browser_type", {"selector": "#code", "text": "482913"}, "typed 482913 in 2026", False, 0.1, False)
    run.call("browser_press_key", {"key": "4"}, "ok", False, 0.1, False)
    run.call("browser_press_key", {"key": "Enter"}, "ok", False, 0.1, False)
    text = written(tmp_path / "run")
    assert "Bianchi" not in text and "482913" not in text and '"key": "4"' not in text
    assert "in 2026" in text and '"key": "Enter"' in text


def test_a_code_the_mailbox_reader_found_is_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def reader(*_: Any, **__: Any) -> str:
        return "771203"

    monkeypatch.setattr(session_module, "mailbox_reader", lambda *_: reader)

    async def apply_to_job(*given: Any, **__: Any) -> Outcome:
        account = next(value for value in given if isinstance(value, session_module.Account))
        code = await account.read_code("workday", set())
        runlog.event("note", line=f"typed {code}")
        return Outcome("blocked", f"the code {code} was refused", reason="login")

    monkeypatch.setattr(session_module, "apply_to_job", apply_to_job)
    session, item = person(tmp_path, SimpleNamespace())
    asyncio.run(session.apply(item, lambda line: None))
    folder, _, _ = logged(tmp_path)
    assert "771203" not in written(folder)


# What is kept.
def test_a_form_that_failed_keeps_every_step_and_the_page_where_it_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Page(ScriptedBrowser):
        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
            if name == "browser_click":
                return SimpleNamespace(isError=True, content=[SimpleNamespace(text='"#next-7" was not actionable in 5000 ms')])
            return await super().call_tool(name, arguments)

    model = ScriptedModel(
        [tool_call("browser_type", selector="#email", text="ada@example.org")],
        [tool_call("browser_click", selector="#next-7")],
        [tool_call("finish_form", status="blocked", blocked_by="broken_page", summary="Next never works", submit_selector="")],
    )
    server(monkeypatch, Page())
    session, item = person(tmp_path, model)
    outcome = asyncio.run(session.apply(item, lambda line: None))
    assert outcome.status == "blocked"
    folder, summary, events = logged(tmp_path)
    kinds = [event["event"] for event in events]
    assert kinds[0] == "start" and kinds[-1] == "end" and {"route", "known", "opened", "model", "call", "note", "capture"} <= set(kinds)
    failed = next(event for event in events if event.get("name") == "browser_click")
    assert failed["failed"] and failed["turn"] == 2 and "not actionable" in failed["answer"]
    assert (summary["status"], summary["reason"], summary["steps"]) == ("blocked", "broken_page", 3)
    assert summary["tool_errors"] == {"browser_click: '…' was not actionable in N ms": 1}
    assert summary["vendor"] == "other" and summary["site"] == "careers.example.org" and summary["build"]
    assert (folder / "page.png").read_bytes() == b"PNG"
    assert not [part for part in PERSONAL if part in written(folder)]


def test_an_error_past_which_the_code_goes_on_is_kept_with_where_it_came_from(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: Any, **__: Any) -> Any:
        raise KeyError("options of ada@example.org")

    monkeypatch.setattr(apply_module, "quick_fill", broken)
    server(monkeypatch, ScriptedBrowser())
    model = ScriptedModel([tool_call("finish_form", status="blocked", blocked_by="other", summary="no", submit_selector="")])
    session, item = person(tmp_path, model, "https://boards.greenhouse.io/acme/jobs/1")
    asyncio.run(session.apply(item, lambda line: None))
    folder, summary, events = logged(tmp_path)
    [problem] = [event for event in events if event["event"] == "problem"]
    assert problem["where"] == "the one-pass fill" and "in broken" in problem["traceback"]
    assert summary["problems"][0].startswith("the one-pass fill: KeyError at test_runlog.py:")
    assert "ada@example.org" not in written(folder)


def test_a_crash_of_the_application_is_logged_with_its_traceback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def apply_to_job(*_: Any, **__: Any) -> Outcome:
        raise ValueError("no such thing")

    monkeypatch.setattr(session_module, "apply_to_job", apply_to_job)
    session, item = person(tmp_path, SimpleNamespace())
    assert asyncio.run(session.apply(item, lambda line: None)).status == "failed"
    _, summary, _ = logged(tmp_path)
    assert (summary["status"], summary["reason"]) == ("failed", "ValueError") and "no such thing" in summary["problems"][0]


def test_an_application_cut_short_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def apply_to_job(*_: Any, **__: Any) -> Outcome:
        await asyncio.sleep(60)
        raise AssertionError

    monkeypatch.setattr(session_module, "apply_to_job", apply_to_job)
    session, item = person(tmp_path, SimpleNamespace())

    async def stopped() -> None:
        task = asyncio.create_task(session.apply(item, lambda line: None))
        await asyncio.sleep(0.2)
        assert logged(tmp_path)[1]["status"] == runlog.RUNNING
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(stopped())
    assert logged(tmp_path)[1]["status"] == "interrupted"


def test_a_log_that_cannot_be_written_stops_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def apply_to_job(*_: Any, **__: Any) -> Outcome:
        return Outcome("submitted", "sent")

    monkeypatch.setattr(session_module, "apply_to_job", apply_to_job)
    session, item = person(tmp_path, SimpleNamespace())
    (tmp_path / "data" / "runs").write_text("a file where the folder goes", encoding="utf-8")
    assert asyncio.run(session.apply(item, lambda line: None)).status == "submitted"


# How long they are kept.
def test_the_oldest_logs_keep_their_summary_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runlog, "WHOLE_BYTES", 2500)
    monkeypatch.setattr(runlog, "RUNS_KEPT", 3)
    for n in range(4):
        folder = tmp_path / "runs" / f"2026120{n + 1}-100000-acme-abcdef"
        folder.mkdir(parents=True)
        (folder / "summary.json").write_text("{}", encoding="utf-8")
        (folder / "events.jsonl").write_text("x" * 1000, encoding="utf-8")
    runlog._prune(tmp_path / "runs")
    kept = {folder.name[:8]: sorted(path.name for path in folder.iterdir()) for folder in (tmp_path / "runs").iterdir()}
    whole = ["events.jsonl", "summary.json"]
    assert kept == {"20261204": whole, "20261203": whole, "20261202": ["summary.json"]}


# Reading them back.
def some_runs(data: Path) -> None:
    for n, (status, reason, cause) in enumerate((
        ("blocked", "stuck", "stuck: country left empty"), ("blocked", "stuck", "stuck: country left empty"), ("submitted", "", ""), ("blocked", "closed", "closed"),
    )):
        run = runlog.begin(data, "Acme", f"job-{n}", Cleaner(), title="Engineer", url=URL, vendor="workday", dry_run=False)
        run.fields("the end", [{"label": "Country", "kind": "combobox", "required": True, "now": "" if status == "blocked" else "Italy"}])
        run.call("browser_click", {"selector": f"#c{n}"}, f"'#c{n}' not actionable in {n} ms", status == "blocked", 2.0, False)
        run.end(status, reason, "Stopped", cause, steps=6)


def test_the_diagnosis_groups_failures_by_cause_and_names_their_logs(tmp_path: Path) -> None:
    some_runs(tmp_path)
    runlog.begin(tmp_path, "Acme", "job-9", Cleaner(), title="Engineer", url=URL, dry_run=False)
    text = runlog.write_diagnosis(tmp_path)
    assert "### 2x workday: stuck: country left empty" in text and "Required and empty: Country (2)" in text
    assert "browser_click: '…' not actionable in N ms (2)" in text
    assert "1 of 5 sent (20%)" in text and "- 1x closed" in text and "## Never ended" in text
    assert (tmp_path / "diagnosis.md").read_text(encoding="utf-8").strip() == text


def test_the_commands_print_the_diagnosis_and_one_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aihawk import cli

    monkeypatch.setattr(cli, "default_home", lambda: tmp_path)
    assert "No run logged" in CliRunner().invoke(cli.main, ["--diagnose"]).output
    some_runs(tmp_path / "data")
    assert "2x workday" in CliRunner().invoke(cli.main, ["--diagnose", "--days", "3"]).output
    told = CliRunner().invoke(cli.main, ["--run", "last-failed"]).output
    assert "Acme: Engineer, blocked" in told and "required and empty: Country" in told and "ERROR" in told
    assert "Several runs match" in CliRunner().invoke(cli.main, ["--run", "acme"]).output
    assert "No run logged as 'zzz'" in CliRunner().invoke(cli.main, ["--run", "zzz"]).output


# On the real browser: a site that refuses the form in its answer to a request, and says nothing on the page.
class Refusing(BaseHTTPRequestHandler):
    def _answer(self, status: int, kind: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._answer(200, "text/html", b"""<title>Apply</title><script>var csrfToken = "abc123def456";</script>
<label for=email>Email</label><input id=email required><label for=pw>Password</label><input id=pw type=password>
<label for=country>Country</label><input id=country required aria-required=true>
<button id=send type=button onclick="fetch('/api/apply', {method: 'POST', body: email.value}).then(r => r.text())">Submit</button>""")

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self._answer(422, "application/json", b'{"error": "country must be picked from the list", "email": "ada@example.org", "sessionToken": "zz11yy22xx"}')

    def log_message(self, *args: Any) -> None:
        pass


def test_a_refusal_the_page_does_not_show_is_in_the_log_of_a_real_browser(tmp_path: Path) -> None:
    site = ThreadingHTTPServer(("127.0.0.1", 0), Refusing)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    model = ScriptedModel(
        [tool_call("browser_type", selector="#email", text="ada@example.org"), tool_call("browser_type", selector="#pw", text=PASSWORD)],
        [tool_call("browser_type", selector="#country", text="Italy")],
        [tool_call("finish_form", status="ready", summary="filled for ada@example.org", submit_selector="#send")],
        *[json.dumps({"outcome": "unknown", "evidence": "the form is still there"})] * 3,
    )
    session, item = person(tmp_path, model, f"http://127.0.0.1:{site.server_port}/jobs/1")
    try:
        outcome = asyncio.run(session.apply(item, lambda line: None))
    finally:
        site.shutdown()
    assert outcome.status == "unconfirmed", outcome.summary
    folder, summary, events = logged(tmp_path)
    assert {"page.html", "controls.json", "snapshot.txt", "network.json", "page.png"} <= set(summary["kept"]), [e for e in events if e["event"] == "not_captured"]
    assert "country must be picked from the list" in (folder / "network.json").read_text(encoding="utf-8")
    assert any("/api/apply -> 422" in line for line in summary["refused_requests"])
    assert [event["verdict"] for event in events if event["event"] == "sent"] == ["unknown"]
    assert not [part for part in (*PERSONAL, "abc123def456", "zz11yy22xx") if part in written(folder)]
