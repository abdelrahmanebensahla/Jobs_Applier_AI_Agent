"""The way in to a form (making the account, the mailed code) learned from the agent's run and replayed with no model."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from aihawk import apply as apply_module
from aihawk import replay as replay_module
from aihawk.apply import run_on_page
from aihawk.database import Job
from aihawk.known import MEMORY
from aihawk.replay import BOOK, CREATE, SIGN_IN, Control, Entry, Page, entry_of, way_in_split
from aihawk.signin import Account
from aihawk.store import Store
from fakes import tool_call

CV = "# Ada Rossi\nada@example.org, +1 201 555 0142, Jersey City, NJ.\nFive years of Python and SQL at Initech."
ANSWERS = "email: ada@example.org\nneeds_sponsorship: no"
SITE = "jobs.example-hcm.net"
PASSWORD = "S3cret-pw!42"
CODE = "604217"

# A posting whose Apply asks for an account first, then a code mailed to the address, then shows the form. One address
# throughout, as these apps are.
PAGE = """<!doctype html><title>Careers</title><body>
<div id="posting"><h1>Data Engineer</h1><a href="#" id="go" onclick="show('account'); return false;">Apply now</a></div>
<div id="account" hidden>
<label>Email address * <input id="acct-email" required></label>
<label>Password * <input id="pw" type="password" required></label>
<label>Confirm password * <input id="pw2" type="password" required></label>
<button id="create" onclick="if (pw.value && pw.value === pw2.value) { document.body.dataset.password = pw.value; show('verify'); }">Create account</button>
</div>
<div id="verify" hidden>
<label>Verification code * <input id="code" required></label>
<button id="check" onclick="if (code.value === '""" + CODE + """') { document.body.dataset.code = code.value; show('form'); }">Verify</button>
</div>
<form id="form" hidden>
<label>Full name * <input id="name" required></label>
<label>Favourite database * <input id="db" required></label>
<button type="submit">Submit application</button>
</form>
<script>
function show(id) { for (const el of ['posting', 'account', 'verify', 'form']) document.getElementById(el).hidden = el !== id; }
document.getElementById('form').addEventListener('submit', event => {
  event.preventDefault();
  document.body.dataset.sent = JSON.stringify({name: document.getElementById('name').value, db: document.getElementById('db').value, email: document.getElementById('acct-email').value,
    password: document.body.dataset.password || '', code: document.body.dataset.code || ''});
  document.getElementById('form').remove();
  document.body.insertAdjacentHTML('beforeend', '<h1>Thank you for applying</h1>');
});
</script></body>"""

# The agent's first run there: the account made by hand, the code asked of AIHawk, then the form.
AGENT = [
    [tool_call("browser_click", "c1", selector="#go")],
    [
        tool_call("browser_type", "c2", selector="#acct-email", text="ada@example.org"),
        tool_call("browser_type", "c3", selector="#pw", text=PASSWORD),
        tool_call("browser_type", "c4", selector="#pw2", text=PASSWORD),
    ],
    [tool_call("browser_click", "c5", selector="#create")],
    [tool_call(apply_module.EMAIL_CODE_NAME, "c6", want="code")],
    [tool_call("browser_type", "c7", selector="#code", text=CODE), tool_call("browser_click", "c8", selector="#check")],
    [tool_call("browser_type", "c9", selector="#name", text="Ada Rossi"), tool_call("browser_type", "c10", selector="#db", text="Postgres")],
    [tool_call("finish_form", "c11", status="ready", blocked_by="none", summary="All filled.", submit_selector="button[type=submit]", made_account=True)],
]


@pytest.fixture(autouse=True)
def quick_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apply_module, "SEND_POLL_S", 0)
    monkeypatch.setattr(apply_module, "SEND_WAIT_S", 2)
    monkeypatch.setattr(replay_module, "PAGE_SETTLE_S", 0.2)


def test_a_password_or_a_mailed_code_is_never_kept_only_where_it_comes_from(tmp_path: Path) -> None:
    from aihawk.known import Known

    have = Known({"email": "ada@example.org"}, CV, "Acme", "Data Engineer")
    assert entry_of({"label": "Password", "kind": "text", "secret": True, "now": "(set)"}, have, tmp_path / "cv.pdf") == Entry("Password", "text", "password")
    assert entry_of({"label": "Verification code", "kind": "text", "now": CODE}, have, tmp_path / "cv.pdf") == Entry("Verification code", "text", "mail_code")
    pages = [
        Page(("email", "password"), (Entry("Email", "text", "rule"), Entry("Password", "text", "password")), Control("Sign in")),
        Page(("full name",), (Entry("Full name", "text", "rule"),)),
    ]
    assert way_in_split(pages) == 1
    assert way_in_split(pages[1:]) == 0


def test_the_way_in_the_agent_went_through_is_replayed_with_no_model_and_no_secret_is_stored(tmp_path: Path) -> None:
    from test_quick_fill import Chromium, Model, async_api

    cv_file = tmp_path / "ada-rossi.pdf"
    cv_file.write_bytes(b"%PDF-1.4 cv")
    (tmp_path / "careers.html").write_text(PAGE, encoding="utf-8")
    store = Store(tmp_path / "jobs.db")
    reads: list[str] = []

    async def read_code(vendor: str, tried: set[str], link: bool = False, host: str = "") -> str:
        reads.append(host)
        return CODE

    async def apply(job_id: str, model: Model) -> tuple[str, dict[str, str], bool]:
        async with async_api.async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                pytest.skip(f"no Chromium here: {error}")
            page = await browser.new_page()
            await page.goto((tmp_path / "careers.html").as_uri())
            job = Job(job_id, "Acme", "Data Engineer", "Remote", f"https://{SITE}/jobs/{job_id}", f"https://{SITE}/jobs/{job_id}", "Build billing.")
            remembered, scripted = MEMORY.set(store), BOOK.set(store)
            try:
                account = Account("ada@example.org", PASSWORD, known=False, read_code=read_code)
                outcome = await run_on_page(Chromium(page), [], model, "m", job, CV, ANSWERS, cv_file, tmp_path / "proofs" / "shot.png", sign_in=account)  # type: ignore[arg-type]
            finally:
                MEMORY.reset(remembered)
                BOOK.reset(scripted)
            store.settle_learned(job_id, outcome.status in ("submitted", "unconfirmed"))
            store.settle_scripts(job_id, outcome.status == "submitted")
            sent = await page.evaluate("document.body.dataset.sent || '{}'")
            await browser.close()
            return outcome.status, json.loads(sent), outcome.made_account

    first = Model(*AGENT)
    status, sent, made = asyncio.run(apply("job-1", first))
    assert status == "submitted" and made
    assert first.agent_turns() == len(AGENT)
    [way_in] = store.scripts(SITE, CREATE)
    assert [page.go for page in way_in.pages] == [Control("Apply now", "link"), Control("Create account"), Control("Verify")]
    sources = {entry.label: entry.source for page in way_in.pages for entry in page.entries}
    assert sources["Password"] == sources["Confirm password"] == "password" and sources["Verification code"] == "mail_code"
    [form] = store.scripts(SITE)
    assert [page.go for page in form.pages] == [None] and "favourite database" in form.pages[0].labels
    assert store.scripts(SITE, SIGN_IN) == []
    # Neither the password nor the code is anywhere in the store's file, nor among the answers it learned.
    stored = (tmp_path / "jobs.db").read_bytes()
    assert PASSWORD.encode() not in stored and CODE.encode() not in stored

    # Another posting there: the account made, the code typed and the form filled with no model turn.
    second = Model()
    status, sent, made = asyncio.run(apply("job-2", second))
    assert status == "submitted" and made
    assert second.agent_turns() == 0
    assert sent == {"name": "Ada Rossi", "db": "Postgres", "email": "ada@example.org", "password": PASSWORD, "code": CODE}
    assert reads == [SITE, SITE]
    assert [script.successes for script in store.scripts(SITE, CREATE)] == [2]
