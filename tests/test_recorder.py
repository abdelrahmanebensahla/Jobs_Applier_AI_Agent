"""Pages saved as the person fills a form themselves (recorder.py): their details taken out, and the local Workday recorded."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from aihawk.recorder import personal_values, record, scrub
from fakes import load_script

ANSWERS = {
    "full_name": "Ada Lovelace", "email": "ada@example.com", "phone": "+1 555 010 0199", "address": "12 Analytical Way",
    "city": "Rome", "account_password": "Aa1!secret", "work_authorization": "Yes", "sponsorship": "No",
}  # fmt: skip


def test_the_persons_details_and_every_value_attribute_are_taken_out() -> None:
    personal = personal_values(ANSWERS)
    # Yes and No are answers, not details: a page keeps its yes and no.
    assert "Yes" not in personal and "No" not in personal
    page = (
        '<input data-automation-id="email" value="ada@example.com"><p>Ada Lovelace, ADA@EXAMPLE.COM, +1 555 010 0199, '
        '12 Analytical Way, Rome</p><input type="password" value="Aa1!secret"><label>Yes</label>'
    )
    clean = scrub(page, personal)
    for detail in ("ada@example.com", "Ada Lovelace", "ADA@EXAMPLE", "555 010", "Analytical", "Rome", "secret"):
        assert detail.lower() not in clean.lower()
    assert 'data-automation-id="email" value=""' in clean and "<label>Yes</label>" in clean


@pytest.mark.browser
def test_the_local_workday_is_recorded_page_by_page(tmp_path: Path) -> None:
    site = load_script("tests/sites", "workday_local")
    server = ThreadingHTTPServer(("127.0.0.1", 0), site.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}{site.JOB_PATH}/apply"
    steps = iter([True, False])

    async def next_step() -> bool:
        return next(steps)

    try:
        saved = asyncio.run(record(tmp_path / "profile", tmp_path / "browser", tmp_path / "out", url, ANSWERS, next_step, lambda line: None))
    finally:
        server.shutdown()
    (html,) = saved
    assert html.parent.name == "127.0.0.1" and html.name.startswith("01-")
    assert 'data-automation-id="applyManually"' in html.read_text(encoding="utf-8")
    controls = json.loads(html.with_suffix(".json").read_text(encoding="utf-8"))["controls"]
    assert any(control["automation_id"] == "applyManually" for control in controls)
