"""A code the site mails once the form is sent, and holds the application until it is entered: Greenhouse's and Oracle's."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aihawk import apply
from aihawk.apply import MAILBOX_SIGNED_OUT, NO_CODE_REASON, Outcome, submit_and_verify
from aihawk.signin import MailboxSignedOut, codes_in
from test_quick_fill import Chromium, on_form

CODES = {"greenhouse_code": "80737846", "oracle_code": "334502"}


class Reads:
    """The verifying model: it says what the page says, and counts how often it is asked."""

    def __init__(self) -> None:
        self.asked = 0

    async def complete(self, **request: Any) -> Any:
        self.asked += 1
        outcome = "submitted" if "Thank you for" in str(request["messages"]) else "unknown"
        content = f'{{"outcome": "{outcome}", "evidence": "read"}}'
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))], usage=None)


def send(form: str, tmp_path: Path, *mailed: str, signed_out: bool = False, mailbox: bool = True) -> tuple[Outcome, str, Reads]:
    left, reads = list(mailed), Reads()

    async def reader(vendor: str, tried: set[str], link: bool = False, host: str = "") -> str:
        if signed_out:
            raise MailboxSignedOut("gmail")
        return left.pop(0) if left else ""

    async def work(browser: Chromium, page: Any) -> Any:
        token = apply.MAIL.set((reader, "greenhouse", "job-boards.greenhouse.io") if mailbox else None)
        try:
            outcome = await submit_and_verify(browser, reads, "m", "#send", "filled", "", tmp_path / "shot.png")  # type: ignore[arg-type]
        finally:
            apply.MAIL.reset(token)
        return outcome, await page.evaluate("document.body.dataset.sent || ''")

    outcome, sent = asyncio.run(on_form(form, work))
    return outcome, sent, reads


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apply, "SEND_WAIT_S", 3)
    monkeypatch.setattr(apply, "SEND_POLL_S", 0.1)


@pytest.mark.parametrize("form", list(CODES))
def test_the_mailed_code_is_entered_and_the_application_goes(form: str, tmp_path: Path) -> None:
    outcome, sent, reads = send(form, tmp_path, CODES[form])
    assert outcome.status == "submitted" and sent == "1"
    assert reads.asked == 1, "a page that asks for a code is not given to the model to judge"


@pytest.mark.parametrize("form", list(CODES))
def test_an_older_messages_code_is_followed_by_the_next(form: str, tmp_path: Path) -> None:
    right = CODES[form]
    outcome, sent, _ = send(form, tmp_path, "1" * len(right), right)
    assert outcome.status == "submitted" and sent == "1"


def test_a_code_of_another_length_is_another_sites_and_never_typed(tmp_path: Path) -> None:
    outcome, sent, _ = send("greenhouse_code", tmp_path, "334502", "80737846")
    assert outcome.status == "submitted" and sent == "1"


@pytest.mark.parametrize(("options", "reason"), [({}, NO_CODE_REASON), ({"mailbox": False}, NO_CODE_REASON), ({"signed_out": True}, MAILBOX_SIGNED_OUT)])
def test_without_the_code_it_is_said_that_nothing_was_sent(options: dict[str, bool], reason: str, tmp_path: Path) -> None:
    outcome, sent, _ = send("oracle_code", tmp_path, **options)
    assert (outcome.status, outcome.reason, sent) == ("blocked", reason, "")


def test_three_refused_codes_end_it(tmp_path: Path) -> None:
    outcome, sent, _ = send("oracle_code", tmp_path, "111111", "222222", "333333", "334502")
    assert (outcome.status, outcome.reason, sent) == ("blocked", NO_CODE_REASON, "") and "refused" in outcome.summary


def test_the_codes_are_read_from_the_mail_these_sites_send() -> None:
    assert codes_in("Security code for your application to Acme, Inc. - Copy and paste this code into the security code field on your application: 80737846 After you enter the code") == ["80737846"]
    assert codes_in("Confirm your identity for job AI Engineer - 86124 - Hello, We need you to confirm your identity so that your job application is considered. Confirm your identity using this code: 334502. The code expires in") == ["334502"]
    assert codes_in("You must confirm your identity using the one-time pass code : 131462 Note : This code will expire in 10 minutes.") == ["131462"]
    assert codes_in("Please use this code to confirm your identity on our careers site: 113906 This verification code will expire") == ["113906"]
