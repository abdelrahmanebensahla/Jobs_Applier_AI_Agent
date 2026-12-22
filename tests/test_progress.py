"""A form that acts and changes nothing is told to change tactic, then stopped; a mailed code is read by code, not by turns."""

from __future__ import annotations

import asyncio
from typing import Any

from aihawk import apply as apply_module
from aihawk.apply import MAIL, NO_PROGRESS_STOP, NO_PROGRESS_WARN, Limits, fill_form, limits_for
from aihawk.signin import MailboxSignedOut, link_in
from fakes import ScriptedBrowser, ScriptedModel, tool_call


def finish() -> list[Any]:
    return [tool_call("finish_form", status="blocked", blocked_by="other", summary="gave up", submit_selector="", made_account=False)]


def user_notes(model: ScriptedModel) -> list[str]:
    return [str(m["content"]) for m in model.requests[-1]["messages"] if isinstance(m, dict) and m.get("role") == "user"]


def test_clicks_that_change_nothing_are_told_to_change_tactic_then_stopped_with_the_last_action_named() -> None:
    # Each click names another selector, so no call repeats exactly: only the page staying as it was shows the run is stuck.
    steps = [[tool_call("browser_click", selector=f"#apply-{turn}")] for turn in range(NO_PROGRESS_STOP + 1)]
    model = ScriptedModel(*steps, finish())
    report = asyncio.run(fill_form(ScriptedBrowser(), [], model, "m", "brief"))  # type: ignore[arg-type]
    assert report.status == "blocked" and report.blocked_by == apply_module.STUCK
    assert report.stuck is not None and report.stuck["by"] == "no_progress"
    assert "nothing on it changed" in report.summary and "#apply-" in report.summary
    assert sum("Change tactic" in note for note in user_notes(model)) == 1
    # The first turn sets the mark; NO_PROGRESS_STOP more that change nothing end it.
    assert report.steps == NO_PROGRESS_STOP + 1


class Changing(ScriptedBrowser):
    """A page whose text grows at every click: each one moves the form on."""

    async def call_tool(self, name: str, arguments: dict | None = None):  # type: ignore[override]
        if name == "browser_click":
            self.page = {"url": self.page["url"], "text": self.page["text"] + "x"}
        return await super().call_tool(name, arguments)


def test_clicks_that_change_the_page_are_progress() -> None:
    steps = [[tool_call("browser_click", selector=f"#next-{turn}")] for turn in range(NO_PROGRESS_STOP + 2)]
    model = ScriptedModel(*steps, finish())
    report = asyncio.run(fill_form(Changing(), [], model, "m", "brief"))  # type: ignore[arg-type]
    assert report.summary == "gave up"
    assert not any("Change tactic" in note for note in user_notes(model))


def test_the_same_action_three_times_is_told_to_try_another_way() -> None:
    steps = [[tool_call("browser_click", selector="#a"), tool_call("browser_click", selector=f"#b{turn}")] for turn in range(3)]
    model = ScriptedModel(*steps, finish())
    asyncio.run(fill_form(Changing(), [], model, "m", "brief"))  # type: ignore[arg-type]
    assert sum("the same call 3 times" in note for note in user_notes(model)) == 1


def run_with_mail(reader: Any, *steps: Any) -> tuple[Any, ScriptedModel, ScriptedBrowser]:
    browser, model = ScriptedBrowser(), ScriptedModel(*steps)
    token = MAIL.set((reader, "oracle", "acme.fa.oraclecloud.com"))
    try:
        report = asyncio.run(fill_form(browser, [], model, "m", "brief"))  # type: ignore[arg-type]
    finally:
        MAIL.reset(token)
    return report, model, browser


def test_a_mailed_code_is_read_by_code_in_one_call_and_the_mailbox_is_never_opened_on_the_form() -> None:
    asked: list[tuple[str, bool, str]] = []

    async def reader(vendor: str, tried: set[str], link: bool = False, host: str = "") -> str:
        asked.append((vendor, link, host))
        return "482913"

    steps = [
        [tool_call("browser_navigate", url="https://mail.google.com/mail/u/0/")],
        [tool_call(apply_module.EMAIL_CODE_NAME, want="code")],
        finish(),
    ]
    report, model, browser = run_with_mail(reader, *steps)
    assert report.summary == "gave up"
    assert asked == [("oracle", False, "acme.fa.oraclecloud.com")]
    answers = [m["content"] for m in model.requests[-1]["messages"] if isinstance(m, dict) and m.get("role") == "tool"]
    assert any("Not opened" in answer for answer in answers) and any("482913" in answer for answer in answers)
    assert not any(name == "browser_navigate" for name, _ in browser.calls)
    tools = {tool["function"]["name"] for tool in model.requests[0]["tools"]}
    assert apply_module.EMAIL_CODE_NAME in tools


def test_a_signed_out_mailbox_ends_the_form_for_the_person() -> None:
    async def reader(vendor: str, tried: set[str], link: bool = False, host: str = "") -> str:
        raise MailboxSignedOut("gmail")

    report, _, _ = run_with_mail(reader, [tool_call(apply_module.EMAIL_CODE_NAME, want="code")])
    assert report.status == "blocked" and report.blocked_by == apply_module.MAILBOX_SIGNED_OUT


def test_the_mailbox_is_read_at_most_three_times_on_one_form() -> None:
    async def reader(vendor: str, tried: set[str], link: bool = False, host: str = "") -> str:
        return ""

    steps = [[tool_call(apply_module.EMAIL_CODE_NAME, want="code", call_id=f"c{turn}")] for turn in range(4)]
    report, _, _ = run_with_mail(reader, *steps)
    assert report.blocked_by == apply_module.NO_CODE_REASON


def test_no_mail_tool_without_a_mailbox() -> None:
    model = ScriptedModel(finish())
    asyncio.run(fill_form(ScriptedBrowser(), [], model, "m", "brief"))  # type: ignore[arg-type]
    assert apply_module.EMAIL_CODE_NAME not in {tool["function"]["name"] for tool in model.requests[0]["tools"]}


def test_the_confirmation_link_is_the_sites_own_first_then_any_that_confirms() -> None:
    links = [
        ["https://tracking.example.net/click?x=1", "Unsubscribe"],
        ["https://other.example.org/verify?t=9", "Verify your email"],
        ["https://acme.fa.oraclecloud.com/hcmUI/verify?t=7", "Confirm"],
    ]
    assert link_in(links, "acme.fa.oraclecloud.com", set()) == "https://acme.fa.oraclecloud.com/hcmUI/verify?t=7"
    assert link_in(links, "acme.fa.oraclecloud.com", {"https://acme.fa.oraclecloud.com/hcmUI/verify?t=7"}) == "https://other.example.org/verify?t=9"
    assert link_in([["https://example.com/news", "News"]], "example.com", set()) == ""
    # Every company is a host of its own on Workday: another company's link is not this one's.
    other = [["https://other.wd1.myworkdayjobs.com/x/activate/1", "Verify"]]
    assert link_in(other, "acme.wd5.myworkdayjobs.com", set()) == ""
    assert link_in([*other, ["https://acme.wd5.myworkdayjobs.com/x/activate/2", "Verify"]], "acme.wd5.myworkdayjobs.com", set()).endswith("/2")


def test_every_form_has_a_cap_and_the_sites_behind_a_sign_in_have_their_readings_cut() -> None:
    assert Limits() == Limits(400, 4_000_000)
    assert limits_for("oracle", 400, 4_000_000) == Limits(400, 4_000_000, trim=True)
    assert limits_for("eightfold", 1_000, 10_000_000) == Limits(1_000, 10_000_000, trim=True)
    assert limits_for("icims", 20, 100_000) == Limits(20, 100_000, trim=True)
    assert NO_PROGRESS_WARN < NO_PROGRESS_STOP
