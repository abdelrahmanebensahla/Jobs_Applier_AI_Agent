"""The way in to a Workday form by code (signin.py): on a scripted copy of its pages, then on the local copy in a real browser."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aihawk.database import Job
from aihawk.signin import LOGIN, MAILBOX_SIGNED_OUT, NO_CODE, Account, MailboxSignedOut, SignIn, codes_in, is_workday, workday
from fakes import load_script

EMAIL, PASSWORD = "ada@example.com", "Aa1!aaaa-long"


def _result(text: str = "", error: bool = False) -> SimpleNamespace:
    return SimpleNamespace(isError=error, content=[SimpleNamespace(type="text", text=text)])


class FakeWorkday:
    """Workday's way in as a little state machine, read through the same script the code runs on a real page."""

    def __init__(
        self, accounts: dict[str, str] | None = None, code: str = "424242", stage: str = "start", verify: bool = True, box: bool = True,
        after_create: str = "", blank: int = 0, covered: bool = False, link: str = "",
    ) -> None:
        # `covered`: the account buttons lie under a click_filter, and take no click themselves; `link`: a new account is
        # refused, as with a wrong password, until this mailed link is opened.
        self.covered = ["signInSubmitButton", "createAccountSubmitButton"] if covered else []
        self.link = link
        # `box`: whether the Create Account form has a terms box; `after_create`: where a made account goes when it is not to
        # a code (the form itself, or the sign-in page); `blank`: how many reads a page is blank for, after each click.
        self.box, self.after_create, self.blank, self.blank_left = box, after_create, blank, 0
        self.accounts = dict(accounts or {})
        self.verified: set[str] = set(self.accounts)
        self.code, self.stage, self.verify, self.errors = code, stage, verify, ""
        self.fields: dict[str, str] = {}
        self.checked = False
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> SimpleNamespace:
        self.calls.append((name, arguments))
        if name == "browser_evaluate":
            if self.blank_left:
                self.blank_left -= 1
                return _result(json.dumps({"stage": "unknown", "errors": "", "checked": False, "box": False, "url": "https://acme.wd1.myworkdayjobs.com/loading"}))
            return _result(json.dumps({"stage": self.stage, "errors": self.errors, "checked": self.checked, "box": self.box, "covered": self.covered, "url": f"https://acme.wd1.myworkdayjobs.com/{self.stage}"}))
        if name == "browser_type":
            self.fields[arguments["selector"].split('"')[1]] = arguments["text"]
            return _result("typed")
        if name == "browser_navigate":
            if arguments["url"] == self.link:
                self.verified.add(EMAIL)
            self.go("start")
            return _result("opened")
        if name == "browser_click":
            covers = arguments["selector"].startswith('[data-automation-id="click_filter"]:has(+ ')
            control = arguments["selector"].split('"')[3 if covers else 1]
            if (control in self.covered) != covers:
                return _result("click_filter intercepts pointer events", error=True)
            if control == "createAccountCheckbox" and not self.box:
                return _result("No element matches the selector", error=True)
            self.click(control)
            self.blank_left = self.blank
            return _result("clicked")
        return _result()

    def go(self, stage: str, errors: str = "") -> None:
        self.stage, self.errors = stage, errors
        if stage != "verify":
            self.fields = {}

    def signed_in(self, email: str) -> None:
        if self.verify and email not in self.verified:
            self.go("verify")
        else:
            self.go("form")

    def click(self, control: str) -> None:
        email = self.fields.get("email", "")
        if control == "applyManually":
            self.go("options")
        elif control == "SignInWithEmailButton":
            self.go("email")
        elif control == "createAccountLink":
            self.go("create")
        elif control == "signInLink":
            self.go("email")
        elif control == "createAccountCheckbox":
            self.checked = not self.checked
        elif control == "signInSubmitButton":
            if email not in self.accounts:
                self.go("email", "The account does not exist. Create an account to continue.")
            elif self.accounts[email] != self.fields.get("password"):
                self.go("email", "Invalid email address or password.")
            elif self.link and email not in self.verified:
                self.go("email", "You may have entered the wrong email address or password or your account might be locked.")
            else:
                self.signed_in(email)
        elif control == "createAccountSubmitButton":
            if email in self.accounts:
                self.go("create", "An account with this email address already exists. Sign in instead.")
            elif (self.box and not self.checked) or self.fields.get("password") != self.fields.get("verifyPassword"):
                self.go("create", "You must agree to the Terms and Conditions.")
            else:
                self.accounts[email] = self.fields["password"]
                self.email = email
                if self.link:
                    self.go("email")
                elif self.after_create:
                    self.verified.add(email)
                    self.go(self.after_create)
                else:
                    self.signed_in(email)
        elif control == "verifyButton":
            if self.fields.get("verificationCode") == self.code:
                self.verified.add(self.email if hasattr(self, "email") else email)
                self.go("form")
            else:
                self.go("verify", "The verification code is not valid.")


def run(page: FakeWorkday, account: Account) -> SignIn:
    return asyncio.run(workday(page, account))


def reader(*codes: str) -> tuple[Any, list[str]]:
    asked: list[str] = []
    left = list(codes)

    async def read(vendor: str, tried: set[str]) -> str:
        asked.append(vendor)
        return left.pop(0) if left else ""

    return read, asked


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("aihawk.signin.PAGE_POLL_S", 0.0)
    monkeypatch.setattr("aihawk.signin.PAGE_WAIT_S", 0.05)


def test_a_new_account_is_made_verified_with_the_mailed_code_and_left_on_the_form() -> None:
    page = FakeWorkday()
    read, asked = reader("424242")
    done = run(page, Account(EMAIL, PASSWORD, known=False, read_code=read))
    assert done == SignIn(True, made_account=True, steps=done.steps)
    assert page.accounts == {EMAIL: PASSWORD} and asked == ["workday"]
    # The terms box ticked once; the robots-only field never touched; no model, so ten or so browser calls.
    clicks = [arguments["selector"] for name, arguments in page.calls if name == "browser_click"]
    assert clicks.count('[data-automation-id="createAccountCheckbox"]') == 1
    assert not any("beecatcher" in json.dumps(arguments) for _, arguments in page.calls)
    assert done.steps <= 12


def test_a_new_account_goes_on_to_the_form_by_itself_and_nothing_more_is_clicked() -> None:
    # As recorded on a live site: no terms box, and once the account is made Workday opens the form's first step itself,
    # through a page that is blank for a moment.
    page = FakeWorkday(box=False, after_create="form", blank=3)
    done = run(page, Account(EMAIL, PASSWORD, known=False))
    assert done == SignIn(True, made_account=True, steps=done.steps)
    clicks = [arguments["selector"] for name, arguments in page.calls if name == "browser_click"]
    assert clicks == ['[data-automation-id="applyManually"]', '[data-automation-id="SignInWithEmailButton"]', '[data-automation-id="createAccountLink"]', '[data-automation-id="createAccountSubmitButton"]']


def test_a_new_account_sent_to_the_sign_in_page_is_signed_in_to_and_kept() -> None:
    page = FakeWorkday(box=False, after_create="options")
    done = run(page, Account(EMAIL, PASSWORD, known=False))
    assert done.reached and done.made_account
    assert sum(1 for name, arguments in page.calls if name == "browser_click" and "signInSubmitButton" in arguments["selector"]) == 1


@pytest.mark.parametrize("known", [False, True])
def test_the_layer_workday_lays_over_its_account_buttons_is_what_is_clicked(known: bool) -> None:
    # Read on real sites on 2026-12-22: a click on the button under the layer never lands, and no account was ever made.
    page = FakeWorkday({EMAIL: PASSWORD} if known else {}, verify=False, covered=True)
    done = run(page, Account(EMAIL, PASSWORD, known=known))
    assert done.reached and done.made_account != known


def test_a_button_that_takes_no_click_leaves_the_form_to_the_model_rather_than_blaming_workday() -> None:
    page = FakeWorkday(verify=False)
    page.covered = ["createAccountSubmitButton"]
    real = page.call_tool

    async def uncovered(name: str, arguments: dict[str, Any]) -> SimpleNamespace:
        result = await real(name, arguments)
        return _result(result.content[0].text.replace('"covered": ["createAccountSubmitButton"]', '"covered": []')) if name == "browser_evaluate" else result

    page.call_tool = uncovered  # type: ignore[method-assign]
    done = run(page, Account(EMAIL, PASSWORD, known=False))
    assert not done.reached and done.reason == "" and "took no click" in done.summary


@pytest.mark.parametrize("known", [False, True])
def test_a_button_pressed_before_the_page_listens_is_pressed_once_more(known: bool) -> None:
    page = FakeWorkday({EMAIL: PASSWORD} if known else {}, verify=False, covered=True)
    real, deaf = page.click, [1]

    def click(control: str) -> None:
        if control.endswith("SubmitButton") and deaf:
            deaf.pop()
            return
        real(control)

    page.click = click  # type: ignore[method-assign]
    done = run(page, Account(EMAIL, PASSWORD, known=known))
    assert done.reached and done.made_account != known


def test_a_new_account_refused_until_its_address_is_confirmed_is_confirmed_with_the_mailed_link() -> None:
    link = "https://acme.wd1.myworkdayjobs.com/x/activate/abc"
    page = FakeWorkday(covered=True, link=link)
    asked: list[tuple[bool, str]] = []

    async def read(vendor: str, tried: set[str], link: bool = False, host: str = "") -> str:
        asked.append((link, host))
        return page.link

    done = run(page, Account(EMAIL, PASSWORD, known=False, read_code=read))
    assert done.reached and done.made_account and asked == [(True, "acme.wd1.myworkdayjobs.com")]


def test_a_new_account_with_no_link_in_the_mail_is_kept_and_left_for_the_person() -> None:
    async def read(vendor: str, tried: set[str], link: bool = False, host: str = "") -> str:
        return ""

    done = run(FakeWorkday(covered=True, link="https://x/activate"), Account(EMAIL, PASSWORD, known=False, read_code=read))
    assert done.reason == NO_CODE and done.made_account and "address is confirmed" in done.summary


def test_a_known_account_on_a_site_that_opens_on_create_account_is_signed_in_to() -> None:
    page = FakeWorkday({EMAIL: PASSWORD}, stage="create")
    done = run(page, Account(EMAIL, PASSWORD, known=True))
    assert done.reached and not done.made_account
    assert not any("createAccountSubmitButton" in str(arguments) for name, arguments in page.calls if name == "browser_click")


def test_a_known_account_is_signed_in_to_and_none_is_made() -> None:
    page = FakeWorkday({EMAIL: PASSWORD})
    done = run(page, Account(EMAIL, PASSWORD, known=True))
    assert done.reached and not done.made_account
    assert not any(name != "browser_evaluate" and "createAccount" in json.dumps(arguments) for name, arguments in page.calls)


def test_an_account_the_store_does_not_know_is_signed_in_to_when_workday_says_it_exists() -> None:
    page = FakeWorkday({EMAIL: PASSWORD})
    done = run(page, Account(EMAIL, PASSWORD, known=False))
    assert done.reached and not done.made_account


def test_a_known_account_workday_does_not_have_is_made() -> None:
    page = FakeWorkday(verify=False)
    done = run(page, Account(EMAIL, PASSWORD, known=True))
    assert done.reached and done.made_account and page.accounts == {EMAIL: PASSWORD}


def test_a_refused_password_is_never_tried_twice() -> None:
    page = FakeWorkday({EMAIL: "Another1!"})
    done = run(page, Account(EMAIL, PASSWORD, known=True))
    assert not done.reached and done.reason == LOGIN and "not tried again" in done.summary
    assert sum(1 for name, arguments in page.calls if name == "browser_click" and "signInSubmitButton" in arguments["selector"]) == 1


def test_no_code_in_the_mailbox_or_no_mailbox_leaves_it_for_the_person() -> None:
    read, _ = reader()
    assert run(FakeWorkday(), Account(EMAIL, PASSWORD, known=False, read_code=read)).reason == NO_CODE
    done = run(FakeWorkday(), Account(EMAIL, PASSWORD, known=False))
    # The account was made all the same: kept, so the next form signs in.
    assert done.reason == NO_CODE and done.made_account


def test_an_old_code_is_followed_by_the_next_one_and_two_wrong_codes_stop() -> None:
    read, asked = reader("111111", "424242")
    assert run(FakeWorkday(), Account(EMAIL, PASSWORD, known=False, read_code=read)).reached and len(asked) == 2
    read, _ = reader("111111", "222222", "424242")
    assert run(FakeWorkday(), Account(EMAIL, PASSWORD, known=False, read_code=read)).reason == NO_CODE


def test_a_signed_out_mailbox_is_said_so_the_person_signs_in_to_it() -> None:
    async def read(vendor: str, tried: set[str]) -> str:
        raise MailboxSignedOut("gmail")

    assert run(FakeWorkday(), Account(EMAIL, PASSWORD, known=False, read_code=read)).reason == MAILBOX_SIGNED_OUT


def test_a_page_it_does_not_know_is_left_for_the_model() -> None:
    done = run(FakeWorkday(stage="unknown"), Account(EMAIL, PASSWORD, known=False))
    assert not done.reached and done.reason == "" and "does not know" in done.summary


def test_only_workday_pages_are_taken_for_workday() -> None:
    assert asyncio.run(is_workday(FakeWorkday(stage="unknown"), "greenhouse")) is None
    assert asyncio.run(is_workday(FakeWorkday(stage="start"), "other"))["stage"] == "start"  # type: ignore[index]
    # The application's own steps count as Workday's only on a Workday host.
    assert asyncio.run(is_workday(FakeWorkday(stage="form"), "other")) is None


def test_codes_are_read_from_what_a_mailbox_shows() -> None:
    text = "Example Careers  Your verification code - Your verification code is 482913. Enter it on the page. 10:02\nOrder 12345 shipped"
    assert codes_in(text) == ["482913"]
    assert codes_in("Verify your email. Code: 7731 expires in 10 minutes") == ["7731"]


# --- the local copy of Workday, in the real browser

@pytest.mark.browser
def test_the_local_workday_is_signed_in_to_by_code_in_a_real_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aihawk.apply import _open_browser, _server

    monkeypatch.setenv("AIHAWK_TEST_CODE", "424242")
    monkeypatch.setattr("aihawk.signin.PAGE_WAIT_S", 10.0)
    monkeypatch.setattr("aihawk.signin.PAGE_POLL_S", 0.3)
    site = load_script("tests/sites", "workday_local")
    server = ThreadingHTTPServer(("127.0.0.1", 0), site.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    read, asked = reader("424242")

    async def go(profile: Path, account: Account) -> SignIn:
        async with _server(tmp_path, tmp_path / "browser") as (session, _):
            await _open_browser(session, profile)
            try:
                await session.call_tool("browser_navigate", {"url": f"{base}{site.JOB_PATH}/apply"})
                page = await is_workday(session, "other")
                assert page is not None
                return await workday(session, account, page)
            finally:
                await session.call_tool("browser_close", {})

    try:
        made = asyncio.run(go(tmp_path / "one", Account(EMAIL, PASSWORD, known=False, read_code=read)))
        assert made.reached and made.made_account and asked == ["workday"]
        assert site.STATE["accounts"][EMAIL]["verified"]
        # Another browser, no cookie: signed in to with the password, nothing made.
        again = asyncio.run(go(tmp_path / "two", Account(EMAIL, PASSWORD, known=True)))
        assert again.reached and not again.made_account
        wrong = asyncio.run(go(tmp_path / "three", Account(EMAIL, "Wrong1!pass", known=True)))
        assert wrong.reason == LOGIN
    finally:
        server.shutdown()


# --- before the form's model

WORKDAY_JOB = Job("w:a:1", "Acme", "Engineer", "Rome", "https://acme.wd1.myworkdayjobs.com/x/job/y", "https://acme.wd1.myworkdayjobs.com/x/job/y/apply", "Build")


def test_the_model_starts_on_the_form_signed_in_and_the_account_made_is_kept(tmp_path: Path) -> None:
    from aihawk.apply import SIGNED_IN, run_on_page
    from fakes import ScriptedModel, tool_call

    read, _ = reader("424242")
    model = ScriptedModel([tool_call("finish_form", status="blocked", blocked_by="other", summary="stopped", submit_selector="", made_account=False)])
    outcome = asyncio.run(run_on_page(
        FakeWorkday(), [], model, "m", WORKDAY_JOB, "cv", f"email: {EMAIL}\naccount_password: {PASSWORD}", Path("cv.pdf"),  # type: ignore[arg-type]
        tmp_path / "proofs" / "shot.png", sign_in=Account(EMAIL, PASSWORD, known=False, read_code=read),
    ))
    assert outcome.status == "blocked" and outcome.made_account
    assert SIGNED_IN.strip() in json.dumps(model.requests[0]["messages"])
    # The password never reaches the trace.
    assert PASSWORD not in (tmp_path / "trace.log").read_text(encoding="utf-8")


def test_a_refused_sign_in_ends_the_application_with_no_model_call(tmp_path: Path) -> None:
    from aihawk.apply import run_on_page
    from fakes import ScriptedModel

    model = ScriptedModel()
    outcome = asyncio.run(run_on_page(
        FakeWorkday({EMAIL: "Other1!pass"}), [], model, "m", WORKDAY_JOB, "cv", "a", Path("cv.pdf"), tmp_path / "proofs" / "shot.png",  # type: ignore[arg-type]
        sign_in=Account(EMAIL, PASSWORD, known=True),
    ))
    assert (outcome.status, outcome.reason) == ("blocked", LOGIN) and model.requests == []
