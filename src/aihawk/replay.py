"""Forms the agent filled on a site with no fill script, kept so that the next form there is filled again with no model.

A site with a driver (drivers.py) is filled by code from the start. On any other site the agent drives the whole form, turn
by turn. When such a form is sent, what was done on it is kept as a script for the site: page after page, the fields by
their labels with where each answer came from, the control that went on to the next page by its words, and the send
control by its words. Never a page position or an employer's own selector, which change from one employer to the next.

A script is found by its site first: the vendor's name for a vendor's site, the host for a company's own. A site with none
borrows one: from another site of the same family (the vendor whose code the page loads, so a company's own careers site that
runs on Phenom or iCIMS borrows from the others that do), else from any site whose first page has the same layout, by most of
its labels (LAYOUT_MATCH, LAYOUT_LABELS at least). A borrowed script that fills the form is learned for this site too.

On the next form there, the script whose first page looks most like the page shown is replayed first: each field the page
shows under a label the script knows is filled as it was, each page is left by the control with the same words, and the
form goes to the agent only for what the script did not cover, named. A form the replay filled to the end, with nothing
required left and the send control found, needs no agent at all.

What an answer is, is never kept where it can be had again: a standard field (name, email, work authorization) is answered
by rule from the person's answers on every form, a question met before from the answers kept for it (known.py). The script
keeps a value only for what the agent worked out itself, and only where the same label asks the same question again:

- never for work authorization, visas or sponsorship, which come only from the person's answers;
- never for a question written for one company ("why us?"), a text that names the company, or an answer that goes stale
  (a salary, a start date);
- a file only when it is the CV, never a photo or any other file.

The way in is learned the same way: the pages before the form where the agent signed in or made an account (a page with a
password field or a mailed code) are kept apart, as a "signin" or a "create" script for the site. A password is never kept,
nor read off the page: its field is filled from the account password in the person's answers each time, and a mailed code
is read from the mailbox by code (signin.mailbox_reader). The next form there goes through the way in with no model, and the
agent starts on the form, signed in. A way-in script is kept once its form was filled, sent or not: the way in worked.

A script is kept when its application was sent and confirmed (session.py settles it like the answers). A script replayed
on a form that then failed for the form's sake counts a failure; at two in a row it is set aside, and the agent's next sent
form there makes a new one. The scripts live in the person's store, beside their answers, never in the repository.
"""

from __future__ import annotations

import asyncio
import json
import re
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from aihawk.known import LOOKS_LIKE_DATE, PERISHABLE, Known, Learned, words
from aihawk.quickfill import CSS_PATH, FORM_FIELDS, _fill_one, _json, _settled, read_fields

# How alike the first page must be to a script's first page, by the labels the two share, for the script to be replayed.
SAME_FORM = 0.6
# How alike a first page must be to another site's script's first page, with no family in common, to borrow it; and the
# fewest labels the two must share, so that a two-field page is never taken for another site's.
LAYOUT_MATCH = 0.8
LAYOUT_LABELS = 4
# How long a page is given to draw the next one after the replay clicks its way on.
PAGE_SETTLE_S = 1.5
# A text longer than this is not kept as an answer to replay.
LONGEST_KEPT = 1000
# The outcomes that say the form itself went wrong, which count against a script that was replayed on it. A captcha, a
# login, a closed posting, a busy site or the person's skip says nothing about the script.
FORM_FAULTS = frozenset({"refused_by_form", "stuck", "too_long", "other", "never_clicked", "broken_page"})

# A question about the right to work, a visa or sponsorship: answered only from the person's answers, never from a script.
WORK_RIGHTS = re.compile(
    r"\b(sponsor\w*|visas?|authori[sz]\w*|eligib\w* to work|right to work|legally (able|permitted|allowed)|work permit|"
    r"citizen\w*|immigration|green card|h ?1 ?b)\b"
)

# A field that takes a code the site mailed or texted: its value is read anew each time, never kept.
CODE_FIELD = re.compile(
    r"\b(verification|verify|security|confirmation|one time|access|sms|email|login|sign in|\d digit)\s+(code|pin)\b|\b(passcode|otp)\b|^(enter\s+)?(the\s+|your\s+)?code$"
)
# What a way-in script is, by what it does: sign in to an account the site has, or make one.
SIGN_IN, CREATE = "signin", "create"

# The browser tools that change the page: a click that went on to another page is settled before the next of them.
ACTIONS = frozenset({"browser_click", "browser_click_at", "browser_type", "browser_select_option", "browser_upload_files", "browser_press_key", "browser_navigate"})

# What a selector names, when it is a control a person clicks to go somewhere (a button or a link, not a field, an option or
# a choice in a list): its words and its role. null when nothing is found.
DESCRIBE = r"""(selector => {
  let el = null;
  try { el = document.querySelector(selector); } catch (error) { return null; }
  if (!el) return null;
  const clean = t => String(t || '').replace(/\s+/g, ' ').trim();
  const control = el.closest('button, a[href], [role=button], [role=link], input[type=submit], input[type=button]');
  if (!control || control.closest('[role=listbox], [role=option], [role=radiogroup], [role=menu], [role=combobox], label')) return { control: false };
  const text = clean(control.innerText || control.value || control.getAttribute('aria-label') || control.title).slice(0, 80);
  const tag = control.tagName.toLowerCase();
  return { control: !!text, text, role: control.getAttribute('role') || (tag === 'a' ? 'link' : 'button') };
})"""

# The one control shown with these words, by its selector; the first when there are several ("Apply" at the top of a posting
# and at its foot); "" when none is.
FIND_CONTROL = (
    "((text, role) => {"
    + CSS_PATH
    + r"""
  const clean = t => String(t || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const shown = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const wanted = clean(text);
  const all = Array.from(document.querySelectorAll('button, a[href], [role=button], [role=link], input[type=submit], input[type=button]'))
    .filter(el => shown(el) && !el.disabled && clean(el.innerText || el.value || el.getAttribute('aria-label') || el.title).slice(0, 80) === wanted);
  const same = all.filter(el => (el.getAttribute('role') || (el.tagName === 'A' ? 'link' : 'button')) === role);
  const found = same.length ? same : all;
  return found.length ? cssPath(found[0]) : '';
})"""
)

ADDRESS = "location.href"


@dataclass(frozen=True)
class Entry:
    """One field as the script fills it: its label and kind, where its answer comes from ("rule" and "memory" from the
    person's answers and the answers kept, "cv" the CV file, "agent" the value kept here, "password" the account password
    and "mail_code" a code read from the mailbox, neither ever kept), and that value."""

    label: str
    kind: str
    source: str
    value: str = ""


@dataclass(frozen=True)
class Control:
    """A control the script clicks, by its words and its role."""

    text: str
    role: str = "button"


@dataclass(frozen=True)
class Page:
    """One page of a form: the labels of every field it showed, the fields the script fills, and the control that went on."""

    labels: tuple[str, ...] = ()
    entries: tuple[Entry, ...] = ()
    go: Control | None = None


@dataclass(frozen=True)
class Script:
    """A form as it was filled on one site, page by page, and its send control."""

    site: str
    pages: tuple[Page, ...]
    submit: Control
    id: int = 0
    successes: int = 0
    failures: int = 0
    # "form", or for the pages before it, SIGN_IN or CREATE.
    kind: str = "form"
    # The vendor whose code runs the site (family_of), "" when none is known.
    family: str = ""

    @property
    def partial(self) -> bool:
        """Whether this is only the pages a form got through before it failed (improve.py): no send control was reached, and
        the agent takes the form on from where it ends."""
        return not self.submit.text

    @property
    def shape(self) -> str:
        """What tells one form on the site from another: the labels of its first page."""
        return "|".join(sorted(set(self.pages[0].labels))) if self.pages else ""

    def to_json(self) -> str:
        return json.dumps({"pages": [asdict(page) for page in self.pages], "submit": asdict(self.submit)}, ensure_ascii=False)

    @classmethod
    def from_json(
        cls, site: str, text: str, id: int = 0, successes: int = 0, failures: int = 0, kind: str = "form", family: str = ""
    ) -> Script | None:
        try:
            body = json.loads(text)
            pages = tuple(
                Page(
                    tuple(str(label) for label in page.get("labels") or ()),
                    tuple(Entry(**entry) for entry in page.get("entries") or ()),
                    Control(**page["go"]) if page.get("go") else None,
                )
                for page in body["pages"]
            )
            return cls(site, pages, Control(**body["submit"]), id, successes, failures, kind, family)
        except (ValueError, KeyError, TypeError):
            return None


class Book(Protocol):
    """Where the scripts are kept (the store): read before a form, written once it is filled, settled when it ends."""

    def scripts(self, site: str, kind: str = "form") -> list[Script]: ...

    def keep_script(self, job_id: str, script: Script) -> None: ...

    def used_script(self, job_id: str, script_id: int, borrowed: bool = False) -> None: ...

    def way_in_went(self, script_id: int, went: bool) -> None: ...

    def scripts_like(self, kind: str = "form", family: str = "") -> list[Script]: ...


# The scripts of the application running in this task, set by the session; None where nothing is kept (tests, a trial).
BOOK: ContextVar[Book | None] = ContextVar("BOOK", default=None)


def _labels(fields: list[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(words(str(item.get("label") or "")) for item in fields if item.get("label")))


def _names_company(value: str, company: str) -> bool:
    return len(words(company)) >= 3 and words(company) in words(value)


def entry_of(item: dict[str, Any], known: Known, cv_file: Path) -> Entry | None:
    """How a filled field is kept in a script; None for one the script leaves to the agent next time (see the module)."""
    label, kind, now = str(item.get("label") or "").strip(), str(item.get("kind") or ""), str(item.get("now") or "").strip()
    if not label or not now or not kind:
        return None
    if item.get("secret"):
        return Entry(label, kind, "password")
    question = words(label)
    if kind == "text" and CODE_FIELD.search(question):
        return Entry(label, kind, "mail_code")
    if kind == "file":
        return Entry(label, kind, "cv") if cv_file.name in now else None
    if WORK_RIGHTS.search(question):
        # Answered by rule from the person's answers, or not at all.
        return Entry(label, kind, "rule") if known.standard(item) is not None else None
    if known.standard(item) is not None:
        return Entry(label, kind, "rule")
    if known.recalled(item) is not None:
        return Entry(label, kind, "memory")
    if kind == "checkbox":
        # A box ticked: its label is what it agrees to, and "notice" there is a privacy notice, not a notice period.
        return Entry(label, kind, "agent", "yes")
    if PERISHABLE.search(question) or LOOKS_LIKE_DATE.search(now) or len(now) > LONGEST_KEPT:
        return None
    if kind in ("text", "textarea") and (known.tailored(label) or _names_company(now, known.company)):
        return None
    return Entry(label, kind, "agent", now)


def learned_from(fields: list[dict[str, Any]], known: Known) -> list[Learned]:
    """The answers on a filled form that no rule and no kept answer gave: the agent's own, to keep as the quick pass keeps the
    model's (known.keeps), pending until the form is sent. Work authorization and sponsorship are never kept."""
    kept = []
    for item in fields:
        now = str(item.get("now") or "").strip()
        if not now or item.get("kind") not in ("text", "textarea", "select", "radio", "checkboxes"):
            continue
        if WORK_RIGHTS.search(words(str(item.get("label") or ""))) or item.get("secret") or CODE_FIELD.search(words(str(item.get("label") or ""))):
            continue
        if known.standard(item) is not None or known.recalled(item) is not None:
            continue
        if (learned := known.keeps(item, now)) is not None:
            kept.append(learned)
    return kept


async def _address(session: Any) -> str:
    found = await _json(session, ADDRESS)
    return found if isinstance(found, str) else ""


async def _fields_now(session: Any) -> list[dict[str, Any]]:
    """The page's fields as they are, read with no dropdown opened."""
    fields = await _json(session, FORM_FIELDS)
    return [item for item in fields if isinstance(item, dict) and item.get("kind")] if isinstance(fields, list) else []


async def fields_now(session: Any, extra: str = "") -> list[dict[str, Any]]:
    """The fields of a filled form as they stand, a vendor's own controls read too (`extra`, drivers.py): nothing is clicked."""
    return await read_fields(session, extra, open_lists=False)


async def _describe(session: Any, selector: str) -> Control | None:
    found = await _json(session, f"{DESCRIBE}({json.dumps(selector)})")
    if isinstance(found, dict) and found.get("control") and found.get("text"):
        return Control(str(found["text"]), str(found.get("role") or "button"))
    return None


async def find(session: Any, control: Control) -> str:
    found = await _json(session, f"{FIND_CONTROL}({json.dumps(control.text)}, {json.dumps(control.role)})")
    return found if isinstance(found, str) else ""


class Recorder:
    """The browser, with each page the form went through noted: before a click on a control that leads on, the fields as
    the page held them; after it, whether another page came (the address or the fields changed). The script is made from
    those pages and the last one when the form is ready to send."""

    def __init__(self, session: Any) -> None:
        self.session = session
        self.pages: list[tuple[list[dict[str, Any]], Control]] = []
        self._pending: tuple[Control, list[dict[str, Any]], str] | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self.session, name)

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        if name in ACTIONS:
            await self._settle()
        selector = str((arguments or {}).get("selector") or "")
        clicked = name == "browser_click" and selector and not (arguments or {}).get("frame")
        if clicked and (control := await _describe(self.session, selector)) is not None:
            before, address = await _fields_now(self.session), await _address(self.session)
            result = await self.session.call_tool(name, arguments)
            if not getattr(result, "isError", True):
                self._pending = (control, before, address)
            return result
        return await self.session.call_tool(name, arguments)

    async def _settle(self) -> None:
        """The click noted last, kept as the way off its page when another page came after it."""
        if self._pending is None:
            return
        control, before, address = self._pending
        self._pending = None
        after = await _fields_now(self.session)
        if await _address(self.session) != address or set(_labels(after)) != set(_labels(before)):
            self.pages.append((before, control))

    async def script(self, site: str, known: Known, cv_file: Path, submit_selector: str) -> Script | None:
        """The form as it stands now, ready to send, as a script; None when its send control has no words to find it by."""
        return (await self.scripts(site, known, cv_file, submit_selector))[1]

    async def scripts(
        self, site: str, known: Known, cv_file: Path, submit_selector: str, family: str = ""
    ) -> tuple[Script | None, Script | None]:
        """The way in, when the agent went through one (see way_in_split), and the form from where it starts, as scripts."""
        await self._settle()
        submit = await _describe(self.session, submit_selector)
        final = await _fields_now(self.session)
        pages = [
            Page(_labels(fields), tuple(entry for item in fields if (entry := entry_of(item, known, cv_file)) is not None), go)
            for fields, go in [*self.pages, (final, None)]
        ]
        cut = way_in_split(pages)
        way_in = None
        if cut and (last := pages[cut - 1].go) is not None:
            kind = CREATE if any(sum(entry.source == "password" for entry in page.entries) >= 2 for page in pages[:cut]) else SIGN_IN
            way_in = Script(site, tuple(pages[:cut]), last, kind=kind, family=family)
        form = Script(site, tuple(pages[cut:]), submit, family=family) if submit is not None else None
        return way_in, form


    async def left(self) -> list[tuple[list[dict[str, Any]], Control]]:
        """The pages the form went through and left, the last click counted once the page after it is read."""
        await self._settle()
        return self.pages

    async def partial(self, site: str, known: Known, cv_file: Path, family: str = "") -> Script | None:
        """The pages of the form this run got through and left, with no send control, when it did not reach the send: the next
        form there is filled through them by replay and the agent starts where this one stopped (improve.py). None when it
        left no page of the form, or only the way in."""
        await self._settle()
        pages = [
            Page(_labels(fields), tuple(entry for item in fields if (entry := entry_of(item, known, cv_file)) is not None), go)
            for fields, go in self.pages
        ]
        cut = way_in_split([*pages, Page()])
        form = pages[cut:]
        if not form or not any(page.entries for page in form):
            return None
        return Script(site, tuple(form), Control(""), family=family)


def way_in_split(pages: list[Page]) -> int:
    """How many of the first pages are the way in: up to the last page, before the form's own, that asked for a password or a
    mailed code; 0 when none did."""
    asked = [number for number, page in enumerate(pages[:-1]) if any(entry.source in ("password", "mail_code") for entry in page.entries)]
    return asked[-1] + 1 if asked else 0


@dataclass(frozen=True)
class Secrets:
    """What a way in is filled with that is never kept: the account password, and a reader of the code the site mails."""

    password: str
    code: Any = None  # async () -> str: the code, "" when none came


def _alike(one: set[str], other: set[str]) -> float:
    if not one and not other:
        return 1.0
    return len(one & other) / len(one | other)


async def choose(session: Any, scripts: list[Script], same: float = SAME_FORM, least: int = 0) -> Script | None:
    """The script whose first page is most like the page shown, when it is alike enough (`same`) and shares `least` labels
    with it; a page with no fields (a posting with its Apply button) matches a script that starts on such a page when that
    script's control is shown."""
    if not scripts:
        return None
    shown = set(_labels(await _fields_now(session)))
    best, score = None, 0.0
    for script in scripts:
        if not script.pages:
            continue
        if least and len(shown & set(script.pages[0].labels)) < least:
            continue
        alike = _alike(shown, set(script.pages[0].labels))
        if not shown and not script.pages[0].labels and not (script.pages[0].go and await find(session, script.pages[0].go)):
            alike = 0.0
        if alike > score:
            best, score = script, alike
    return best if score >= same else None


async def find_script(session: Any, book: Book, site: str, family: str = "", kind: str = "form") -> tuple[Script | None, bool]:
    """The script to replay on the page shown, and whether it is borrowed from another site: the site's own first, then one
    of its family's, then one of any site whose first page has the same layout (see the module)."""
    if (own := await choose(session, book.scripts(site, kind))) is not None:
        return own, False
    if family and (kin := await choose(session, [script for script in book.scripts_like(kind, family) if script.site != site])) is not None:
        return kin, True
    others = [script for script in book.scripts_like(kind) if script.site != site]
    return await choose(session, others, LAYOUT_MATCH, LAYOUT_LABELS), True


# The hosts a page loads its code and frames from, and the marks a vendor leaves in it: what tells a vendor's app on a
# company's own address. Read once per form; the hosts go no further than family_of.
FAMILY = r"""(() => {
  const urls = new Set();
  try { for (const entry of performance.getEntriesByType('resource')) urls.add(entry.name); } catch (error) {}
  for (const el of document.querySelectorAll('script[src], iframe[src], link[href], form[action]')) urls.add(el.src || el.href || el.action);
  const hosts = {};
  for (const url of urls) { try { const host = new URL(url, location.href).hostname; hosts[host] = (hosts[host] || 0) + 1; } catch (error) {} }
  const meta = document.querySelector('meta[name=generator]');
  return {hosts, generator: meta ? meta.content : '', workday: !!document.querySelector('[data-automation-id]')};
})()"""


async def family_of(session: Any) -> str:
    """The vendor whose app the page is (telemetry.vendor_of on the hosts its code comes from, or the vendor its markup names);
    "" when none is."""
    from aihawk.telemetry import KNOWN_SITES, vendor_of

    found = await _json(session, FAMILY)
    if not isinstance(found, dict):
        return ""
    if found.get("workday"):
        return "workday"
    counts: dict[str, int] = {}
    for host, many in (found.get("hosts") or {}).items():
        if (vendor := vendor_of(str(host))) != "other":
            counts[vendor] = counts.get(vendor, 0) + int(many or 1)
    generator = str(found.get("generator") or "").lower()
    for _, vendor in KNOWN_SITES:
        if vendor in generator:
            counts[vendor] = counts.get(vendor, 0) + 100
    return max(counts, key=lambda vendor: counts[vendor]) if counts else ""


@dataclass
class Replayed:
    """What a replay did: the fields it filled, the required ones still empty, how many pages it went through, and the send
    control when it reached the last page with nothing required left."""

    done: list[tuple[str, str]] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    pages: int = 0
    submit: str = ""
    stopped: str = ""

    @property
    def ready(self) -> bool:
        return bool(self.submit) and not self.left and not self.stopped

    def summary(self) -> str:
        shown = "; ".join(f"{label}: {value}" for label, value in self.done)
        return f"Filled {len(self.done)} fields from a form filled before on this site, over {self.pages} page(s). {shown}".rstrip()

    def handover(self) -> str:
        done = "\n".join(f"- {label}: {value}" for label, value in self.done) or "- nothing"
        left = "\n".join(f"- {label}" for label in self.left) or "- nothing that AIHawk could see"
        stopped = f"\n\nAIHawk stopped where {self.stopped}." if self.stopped else ""
        return (
            "\n\nAIHawk has already filled part of this form, as it filled one like it on this site before. These fields are "
            f"done: leave them as they are.\n{done}\n\nStill to do:\n{left}{stopped}\n\nRead the page once, do only what is still "
            "to do (every field the page still wants, and every page after this one), then call finish_form."
        )


def _value(entry: Entry) -> str | None:
    if entry.source == "cv":
        return "resume"
    return entry.value if entry.source == "agent" and entry.value else None


async def replay(session: Any, script: Script, known: Known, cv_file: Path, typed_limit: int = 0, secrets: Secrets | None = None) -> Replayed:
    """Fill the open form as `script` did (see the module). Each field is answered by rule or from the answers kept first,
    as the quick pass does, and from the script only where neither answers it and its label and kind are the script's. A
    password and a mailed code come from `secrets` alone."""
    done = Replayed()
    for number, page in enumerate(script.pages):
        done.pages = number + 1
        fields = await read_fields(session)
        if number and not fields and page.labels:
            done.stopped = "the next page showed none of the fields expected"
            break
        known_here = {(words(entry.label), entry.kind): entry for entry in page.entries}
        for item in fields:
            if _settled(item):
                continue
            entry = known_here.get((words(str(item.get("label") or "")), item["kind"]))
            secret = item.get("secret") or (entry is not None and entry.source in ("password", "mail_code"))
            value = None if secret else known.standard(item)
            if value is None and not secret:
                value = known.recalled(item)
            if value is None and entry is not None:
                if entry.source == "password" or (item.get("secret") and entry.source != "mail_code"):
                    value = secrets.password if secrets and secrets.password else None
                elif entry.source == "mail_code":
                    value = (await secrets.code()) if secrets and secrets.code else None
                    if not value:
                        done.stopped = "no code came by mail"
                        break
                else:
                    value = _value(entry)
            if value is None:
                continue
            filled, _ = await _fill_one(session, item, value, cv_file, typed_limit)
            if filled:
                done.done.append((str(item.get("label") or item["key"]), "(the account password)" if secret and entry and entry.source != "mail_code" else filled))
        if done.stopped:
            break
        if page.go is None:
            break
        if not (onward := await find(session, page.go)):
            done.stopped = f'no "{page.go.text}" control was shown to go on'
            break
        if getattr(await session.call_tool("browser_click", {"selector": onward}), "isError", True):
            done.stopped = f'the "{page.go.text}" control did not take the click'
            break
        await asyncio.sleep(PAGE_SETTLE_S)
    done.left = [str(item.get("label") or "a field with no label") for item in await _fields_now(session) if item.get("required") and not item.get("now")]
    if not done.stopped and done.pages == len(script.pages) and not script.partial:
        done.submit = await find(session, script.submit)
    return done


async def went_in(session: Any, script: Script) -> bool:
    """Whether the way in replayed is behind the browser: the page shows no password field and is not the way in's last page."""
    await asyncio.sleep(PAGE_SETTLE_S)
    fields = await _fields_now(session)
    if any(item.get("secret") for item in fields):
        return False
    last = set(script.pages[-1].labels) if script.pages else set()
    return not last or _alike(set(_labels(fields)), last) < SAME_FORM
