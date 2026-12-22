"""A Workday account signed in to, or made, by code before the form's model starts: no model turn, no token.

A model reaching a Workday form spent its turns on the way in: Apply Manually, Sign in with email, the sign-in form, Create
Account, the code mailed to verify the address. Each of those pages has fixed `data-automation-id` values (plugins/workday.md),
so the way in is a short script: some ten browser calls where the model took dozens of turns.

The script reads which page is showing, does that page's one thing, and waits for the next. It stops, with the form for the
model, on the first step of the application ("My Information" and after). It ends the application as blocked, and never
guesses, where the person is needed: a password Workday refuses (never tried twice: a few wrong ones lock the account, the
person's only way back to that company), a code that never came. Any page it does not know is left as it is, for the model to
go on from, as before.

The code a site mails is read in a second browser, opened on a copy of the person's profile and its mailbox sign-in, so the
form's page is never left: going back to it would mean signing in again, and Workday mails a new code each time.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

# The pages of the way in, by the control only that page shows; "form" is the application's own steps.
STAGE = r"""(() => {
  const one = (name) => document.querySelector(`[data-automation-id="${name}"]`);
  const shown = (el) => !!el && !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  // Workday marks a field it refuses, and may write no message for it: the field is named then.
  const messages = Array.from(document.querySelectorAll('[data-automation-id="errorMessage"], [role="alert"]'))
    .filter(shown).map((el) => el.innerText.trim()).filter(Boolean);
  const refused = Array.from(document.querySelectorAll('[aria-invalid="true"]')).filter(shown)
    .map((el) => el.getAttribute('data-automation-id') || el.name || '').filter(Boolean);
  const errors = [...messages, ...(refused.length ? [`refused: ${refused.join(', ')}`] : [])].join(' | ').slice(0, 400);
  // Workday lays an empty click_filter over its account buttons: the button under it takes no click, the cover does.
  const covered = Array.from(document.querySelectorAll('[data-automation-id="click_filter"] + [data-automation-id]'))
    .map((el) => el.getAttribute('data-automation-id'));
  const checked = !!(one('createAccountCheckbox') && one('createAccountCheckbox').checked);
  // Some sites' Create Account form has no terms box (eBay's, recorded on 2026-12-05).
  const box = !!one('createAccountCheckbox');
  let stage = 'unknown';
  if (shown(one('verificationCode'))) stage = 'verify';
  else if (shown(one('createAccountSubmitButton'))) stage = 'create';
  else if (shown(one('signInSubmitButton'))) stage = 'email';
  else if (shown(one('SignInWithEmailButton'))) stage = 'options';
  else if (shown(one('applyManually'))) stage = 'start';
  else if (shown(one('bottom-navigation-next-button')) || shown(one('pageFooterNextButton'))) stage = 'form';
  else if (shown(one('adventureButton'))) stage = 'posting';
  return {stage, errors, checked, box, covered, url: location.href};
})()"""
WAY_IN = ("posting", "start", "options", "email", "create", "verify")

# The longest a page is waited for after a click, and how often it is read meanwhile.
PAGE_WAIT_S = 20.0
PAGE_POLL_S = 0.5
# How long a Workday page is waited for when the browser lands on it: the app draws its page after the address loads.
FIRST_WAIT_S = 15.0
# The most pages the way in may go through: start, options, sign in, create, verify, a second code and some to spare.
MOST_PAGES = 14
# The most codes tried on one form: a second when the first was an older message's.
MOST_CODES = 2

# What a blocked way in ends with, as apply.py's reasons: the person signs in or reads the mail themselves.
LOGIN = "login"
NO_CODE = "no_code"
MAILBOX_SIGNED_OUT = "mailbox_signed_out"
MAILBOX_SIGNED_OUT_WORDS = "The mailbox is not signed in."
UNCONFIRMED = (
    "Workday made the account for {email}, then refused to sign in to it. A new account is refused until its address is confirmed "
    "with a link Workday mails (\"Verify your candidate account\"), and {why}. Click that link, or sign in yourself, then send the "
    "application again."
)

# Words in Workday's error that say there is no account for the email, or that one exists already.
NO_ACCOUNT = re.compile(r"does not exist|no account|not registered|create an account", re.IGNORECASE)
EXISTS = re.compile(r"already exists|already registered|already in use|sign in instead", re.IGNORECASE)

# Reads the code a site mailed: the vendor whose mail it is, and the codes already tried; "" when none came. With link=True it
# reads the confirmation link instead, one on `host`'s site or one whose words say it confirms.
CodeReader = Callable[..., Awaitable[str]]


class MailboxSignedOut(Exception):
    """The mailbox sent its browser to a sign-in page: the person signs in to it once, and the application is sent again."""


@dataclass(frozen=True)
class SignIn:
    """How the way in went: on the form (reached), stopped for the person (reason), or neither, a page left for the model."""

    reached: bool
    made_account: bool = False
    reason: str = ""
    summary: str = ""
    steps: int = 0


@dataclass(frozen=True)
class Account:
    """What signing in needs: the candidate's email, the account password from the answers, whether this site has an account of
    theirs already, and how to read a code the site mails."""

    email: str
    password: str
    known: bool
    read_code: CodeReader | None = None


async def _page(session: Any) -> dict[str, Any]:
    result = await session.call_tool("browser_evaluate", {"expression": STAGE})
    text = "".join(getattr(part, "text", "") for part in getattr(result, "content", []) or [])
    try:
        page = json.loads(text) if not getattr(result, "isError", False) else {}
    except ValueError:
        page = {}
    return page if isinstance(page, dict) and page.get("stage") else {"stage": "unknown", "errors": "", "checked": False, "url": ""}


async def _next(session: Any, before: dict[str, Any]) -> dict[str, Any]:
    """The page once it differs from `before` (another page, a new error), or as it is when PAGE_WAIT_S is over. A page that
    shows none of the way in's controls is one still drawing, waited past: once an account is made, Workday goes on by itself
    to the form's first step, through a blank page and sometimes its sign-in page."""
    deadline = time.monotonic() + PAGE_WAIT_S
    while True:
        page = await _page(session)
        moved = (page["stage"], page.get("errors"), page.get("url")) != (before["stage"], before.get("errors"), before.get("url"))
        if (moved and page["stage"] != "unknown") or time.monotonic() >= deadline:
            return page
        await asyncio.sleep(PAGE_POLL_S)


async def _first(session: Any, wait_s: float) -> dict[str, Any]:
    """The page the browser landed on, given `wait_s` to draw a page of the way in."""
    deadline = time.monotonic() + wait_s
    while True:
        page = await _page(session)
        if page["stage"] != "unknown" or time.monotonic() >= deadline:
            return page
        await asyncio.sleep(PAGE_POLL_S)


def _control(name: str) -> str:
    return f'[data-automation-id="{name}"]'


def _button(page: dict[str, Any], name: str) -> str:
    """What takes the click for the button `name`: the cover Workday lays over it, where the page has one, else the button."""
    if name in (page.get("covered") or []):
        return f'[data-automation-id="click_filter"]:has(+ {_control(name)})'
    return _control(name)


async def is_workday(session: Any, vendor: str) -> dict[str, Any] | None:
    """The page, when it is a Workday page of the way in or Workday's form: on a Workday host it is given time to draw. None
    on any other page."""
    page = await _first(session, FIRST_WAIT_S if vendor == "workday" else 0.0)
    if page["stage"] in WAY_IN or (vendor == "workday" and page["stage"] == "form"):
        return page
    return None


async def workday(session: Any, account: Account, page: dict[str, Any] | None = None) -> SignIn:
    """Through Workday's way in to the form's first step: signed in when the site has an account of the candidate's, made when
    it has none. See the module's docstring for where it stops."""
    page = page or await _page(session)
    want_create = not account.known
    signed, created, made = False, False, False
    # Set when the create form was just sent: the next page says whether the account was made.
    sent_create = False
    tried: set[str] = set()
    confirmed = False
    # The form ("create" or "email") whose button was pressed last, and whether one was pressed a second time.
    sent, pressed_again = "", False
    # Where the way in began: come back to once the address is confirmed by a mailed link.
    began = str(page.get("url") or "")
    steps = 0

    async def act(name: str, arguments: dict[str, Any]) -> bool:
        nonlocal steps
        steps += 1
        return not getattr(await session.call_tool(name, arguments), "isError", True)

    def stop(reason: str, summary: str) -> SignIn:
        return SignIn(False, made, reason, summary, steps)

    for _ in range(MOST_PAGES):
        stage, errors = page["stage"], page.get("errors", "")
        if sent_create:
            sent_create = False
            # Made when Workday moves on: to the code it mailed, to its sign-in page (which may ask to confirm the address), or
            # straight to the form. A refusal stays on the create form.
            made = made or (stage in ("verify", "form", "email", "options") and not EXISTS.search(errors))
        if stage == "form":
            return SignIn(True, made, steps=steps)
        if stage == sent and not errors and not pressed_again:
            # Still the form just sent, and nothing said: the page was not listening yet, seen on real sites when a click comes
            # as soon as the form is drawn. Nothing left for Workday, so the button is pressed once more. A refusal says why.
            pressed_again = True
            await act("browser_click", {"selector": _button(page, "createAccountSubmitButton" if stage == "create" else "signInSubmitButton")})
            sent_create = stage == "create"
            page = await _next(session, page)
            continue
        sent = ""
        if stage == "posting":
            await act("browser_click", {"selector": _control("adventureButton")})
        elif stage == "start":
            await act("browser_click", {"selector": _control("applyManually")})
        elif stage == "options":
            await act("browser_click", {"selector": _control("SignInWithEmailButton")})
        elif stage == "email":
            if signed and NO_ACCOUNT.search(errors) and not created:
                want_create = True
            elif signed and made and not confirmed:
                # A new account whose address is not confirmed yet may be refused with the words of a wrong password: seen on a
                # real site, a minute after the account was made with that same password. The mailed link confirms it, once.
                confirmed = True
                if account.read_code is None or not began:
                    return stop(NO_CODE, UNCONFIRMED.format(email=account.email, why="no mailbox is set up to read it"))
                try:
                    link = await account.read_code("workday", tried, link=True, host=urlsplit(began).hostname or "")
                except MailboxSignedOut:
                    return stop(MAILBOX_SIGNED_OUT, MAILBOX_SIGNED_OUT_WORDS)
                if not link:
                    return stop(NO_CODE, UNCONFIRMED.format(email=account.email, why="none came to the mailbox"))
                tried.add(link)
                await act("browser_navigate", {"url": link})
                await _first(session, PAGE_WAIT_S)
                await act("browser_navigate", {"url": began})
                signed = False
                page = await _first(session, PAGE_WAIT_S)
                continue
            elif signed:
                return stop(LOGIN, f"Workday refused the sign-in for {account.email}: {errors or 'no reason shown'}. The password was not "
                            "tried again, since a few wrong ones lock the account: sign in yourself, or reset the password to the "
                            "account_password from your answers.")
            if want_create and not created:
                await act("browser_click", {"selector": _control("createAccountLink")})
            else:
                await act("browser_type", {"selector": _control("email"), "text": account.email})
                await act("browser_type", {"selector": _control("password"), "text": account.password})
                if not await act("browser_click", {"selector": _button(page, "signInSubmitButton")}):
                    return SignIn(False, made, steps=steps, summary="the Sign In button took no click")
                signed, sent = True, stage
        elif stage == "create":
            if created:
                if EXISTS.search(errors) and not signed:
                    # An account made before AIHawk knew of it: signed in to with the account password, once.
                    want_create = False
                    await act("browser_click", {"selector": _control("signInLink")})
                else:
                    return stop(LOGIN, f"Workday did not make the account for {account.email}: {errors or 'no reason shown'}.")
            elif not want_create:
                # Some sites open on Create Account: one with an account already is signed in to.
                await act("browser_click", {"selector": _control("signInLink")})
            else:
                await act("browser_type", {"selector": _control("email"), "text": account.email})
                await act("browser_type", {"selector": _control("password"), "text": account.password})
                await act("browser_type", {"selector": _control("verifyPassword"), "text": account.password})
                if page.get("box", True) and not page.get("checked"):
                    await act("browser_click", {"selector": _control("createAccountCheckbox")})
                if not await act("browser_click", {"selector": _button(page, "createAccountSubmitButton")}):
                    return SignIn(False, made, steps=steps, summary="the Create Account button took no click")
                created = sent_create = True
                sent = stage
        elif stage == "verify":
            if len(tried) >= MOST_CODES or account.read_code is None:
                why = "the code it mailed was refused" if tried else "no mailbox is set up to read the code it mailed"
                return stop(NO_CODE, f"Workday asked to verify {account.email} and {why}.")
            try:
                code = await account.read_code("workday", tried)
            except MailboxSignedOut:
                return stop(MAILBOX_SIGNED_OUT, MAILBOX_SIGNED_OUT_WORDS)
            if not code:
                return stop(NO_CODE, f"Workday asked to verify {account.email} with a code, and none came to the mailbox.")
            tried.add(code)
            await act("browser_type", {"selector": _control("verificationCode"), "text": code})
            await act("browser_click", {"selector": _control("verifyButton")})
        else:
            # A page of its own: the model goes on from it, told nothing of what was done (the account, if any, is kept).
            return SignIn(False, made, steps=steps, summary=f"the way in stopped at a page it does not know: {page.get('url', '')}")
        page = await _next(session, page)
    return SignIn(False, made, steps=steps, summary="the way in went through too many pages")


# --- the code, read in the mailbox in a browser of its own

# The host a signed-in mailbox stays on: anywhere else is its sign-in page.
MAIL_HOSTS = {"gmail": "mail.google.com", "outlook": "outlook.live.com"}
# The mailboxes as the reader opens them: where a search for recent mail goes, by the words searched.
SEARCH = {
    "gmail": lambda words: "https://mail.google.com/mail/u/0/#search/" + quote(f"newer_than:1h {words}", safe=""),
    "outlook": lambda words: "https://outlook.live.com/mail/0/",
}
# The words a site's mail is searched by: its sender's domain, else what its message says.
SENDERS = {
    "workday": "{from:myworkday.com verification code}",
    "greenhouse": 'from:greenhouse-mail.io "security code"',
    "oracle": "{from:oraclecloud.com from:cloud.oracle.com}",
}
# Any other site's mail: a recent message that names a code or a confirmation.
ANY_SENDER = "{code verification verify passcode confirm activate}"
# A confirmation link in a message: its address or its words say it verifies, confirms or activates.
CONFIRMS = re.compile(r"verif|confirm|activat|validat", re.IGNORECASE)
# The links of the first message a search shows, opened: Gmail's and Outlook's message bodies.
OPEN_FIRST = {
    "gmail": "(() => { const row = document.querySelector('tr.zA'); if (row) row.click(); return !!row; })()",
    "outlook": "(() => { const row = document.querySelector('[role=option]'); if (row) row.click(); return !!row; })()",
}
LINKS = {
    "gmail": "Array.from(document.querySelectorAll('.a3s a[href]')).map(a => [a.href, (a.innerText || '').trim().slice(0, 60)])",
    "outlook": "Array.from(document.querySelectorAll('[aria-label=\"Message body\"] a[href]')).map(a => [a.href, (a.innerText || '').trim().slice(0, 60)])",
}
# A code: four to eight digits, written within some words after a word that names it.
CODE = re.compile(r"(?:code|verif\w*|passcode|one[- ]time)[^0-9]{0,60}?\b(\d{4,8})\b", re.IGNORECASE | re.DOTALL)
# Domains whose hosts are each another company's site.
SHARED_SITES = frozenset({"myworkdayjobs.com", "myworkdaysite.com"})
# How long a code is waited for, and how often the mailbox is read again meanwhile.
MAIL_WAIT_S = 150.0
MAIL_POLL_S = 15.0
# One reader at a time: every reader opens the same copy of the profile.
MAIL_LOCK = asyncio.Lock()


def link_in(links: list[Any], host: str, tried: set[str]) -> str:
    """The confirmation link among a message's links ([address, words] each): one on the site's own domain first, then any whose
    address or words say it confirms; never one tried already; "" when there is none."""
    site = ".".join((host or "").lower().split(".")[-2:])
    found = [(str(pair[0]), str(pair[1])) for pair in links if isinstance(pair, list) and len(pair) == 2 and str(pair[0]).startswith("https://")]
    fresh = [(href, words) for href, words in found if href not in tried]
    if site in SHARED_SITES:
        # Every company is a host of its own on Workday, and four forms may wait for mail at once: only this company's link,
        # whichever of Workday's data centres (wd3, wd103) it names.
        company = host.lower().split(".")[0]
        fresh = [(href, words) for href, words in fresh if (urlsplit(href).hostname or "").lower().split(".")[0] == company]
    ours = [href for href, words in fresh if site and (urlsplit(href).hostname or "").endswith(site) and CONFIRMS.search(href + " " + words)]
    confirming = [href for href, words in fresh if CONFIRMS.search(href + " " + words)]
    return next(iter(ours or confirming), "")


def codes_in(text: str) -> list[str]:
    """The codes a mailbox's page shows, the newest message first as the page lists it."""
    return [match.group(1) for match in CODE.finditer(text)]


def mailbox_reader(profile: Path, copy: Path, home: Path, provider: str) -> CodeReader | None:
    """A reader of codes in the person's mailbox (gmail or outlook), in a browser of its own on a copy of `profile`; None for
    any other mailbox."""
    if provider not in SEARCH:
        return None

    async def read(vendor: str, tried: set[str], link: bool = False, host: str = "") -> str:
        # Imported here: apply.py imports this module, and the browser server is its.
        from aihawk.apply import _address_now, _open_browser, _server, tool_text

        url = SEARCH[provider](SENDERS.get(vendor, ANY_SENDER))
        async with MAIL_LOCK:
            shutil.rmtree(copy, ignore_errors=True)
            if profile.is_dir():
                shutil.copytree(profile, copy, ignore=shutil.ignore_patterns(*PROFILE_SKIPPED), dirs_exist_ok=True)
            async with _server(home, home) as (session, _):
                await _open_browser(session, copy)
                try:
                    deadline = time.monotonic() + MAIL_WAIT_S
                    while True:
                        await session.call_tool("browser_navigate", {"url": url})
                        await asyncio.sleep(3)
                        if urlsplit(await _address_now(session)).hostname != MAIL_HOSTS[provider]:
                            raise MailboxSignedOut(provider)
                        if link:
                            opened = tool_text(await session.call_tool("browser_evaluate", {"expression": OPEN_FIRST[provider]}))
                            if opened.strip() == "true":
                                await asyncio.sleep(2)
                                with contextlib.suppress(ValueError):
                                    links = json.loads(tool_text(await session.call_tool("browser_evaluate", {"expression": LINKS[provider]})))
                                    if isinstance(links, list) and (found := link_in(links, host, tried)):
                                        return found
                        else:
                            text = tool_text(await session.call_tool("browser_read_text", {"selector": "body"}))
                            fresh = [code for code in codes_in(text) if code not in tried]
                            if fresh:
                                return fresh[0]
                        if time.monotonic() >= deadline:
                            return ""
                        await asyncio.sleep(MAIL_POLL_S)
                finally:
                    await session.call_tool("browser_close", {})

    return read


# What a profile's copy leaves out: what one browser holds while it runs, and caches.
PROFILE_SKIPPED = ("parent.lock", "lock", ".parentlock", "cache2", "startupCache", "crashes", "minidumps")
