"""What is known about a posting before a browser opens for it, from its address and a plain request or two.

A trace of one evening's batch showed where the browser's time went to waste:

- A job board that lists other companies' jobs (Built In, Welcome to the Jungle) was opened, read, and its Apply button
  followed in the browser, for minutes, to reach the company's own form. Built In says where its button goes in one plain
  request: the posting's address with `?handler=ApplyRedirect` answers a redirect to the form, or back to the posting itself
  when the employer takes applications some other way (by email, in the posting's text).
- A posting gone from such a board answered 404, which the browser read after 90 seconds.
- A site that wants its own account before its form (Workday, Oracle's, Y Combinator's Work at a Startup, Wellfound, LinkedIn,
  Indeed) took up to 189 model turns and 8 million tokens in sign-in pages and redirects. Those are left for the person by
  default (walled_sites), with the link to open; Workday is tried, its sign-in done by code (signin.py).

- A job board that hides the employer's link (Jobicy's sign-up, Built In's name-and-email step, Wellfound's and Y Combinator's
  accounts) is looked up on the employer's own Greenhouse, Lever, Ashby or Workable board first (employer.py), and a company's
  own careers page is read for where its Apply button goes; the form is opened there.

Only a clear answer changes anything. A timeout, an error or any other answer leaves the posting as it was, and the browser is
tried as before.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from aihawk.employer import apply_links, is_form_site, is_successfactors_page, on_employer_board
from aihawk.liveness import TIMEOUT, USER_AGENT

if TYPE_CHECKING:
    from aihawk.database import Job

CLOSED = "closed"
NEEDS_YOU = "needs_you"
NO_FORM = "no_form"

# The sites that want their own sign-in before a form, by the end of the host, with a part of the path when only some of the
# host's pages do, and the name a person knows the site by.
WALLED = (
    ("myworkdayjobs.com", "", "Workday", "workday"),
    ("myworkdaysite.com", "", "Workday", "workday"),
    ("oraclecloud.com", "/hcmui/", "Oracle", "oracle"),
    ("workatastartup.com", "", "Work at a Startup", "ycombinator"),
    ("account.ycombinator.com", "", "Y Combinator", "ycombinator"),
    ("ycombinator.com", "/companies/", "Y Combinator", "ycombinator"),
    ("wellfound.com", "", "Wellfound", "wellfound"),
    ("angel.co", "", "Wellfound", "wellfound"),
    ("linkedin.com", "", "LinkedIn", "linkedin"),
    ("indeed.com", "", "Indeed", "indeed"),
    ("jobicy.com", "/jobs/", "Jobicy", "jobicy"),
    ("successfactors.com", "", "SuccessFactors", "successfactors"),
    ("successfactors.eu", "", "SuccessFactors", "successfactors"),
    # Eightfold's own apply flow (Microsoft's, Micron's, Qualcomm's, Northrop Grumman's careers sites): an account first, then
    # steps no try got through. On 2026-12-05, 25 tries: 11 stopped at its sign-in, 14 ran to 0.9 to 1.5 million tokens each.
    ("eightfold.ai", "", "Eightfold", "eightfold"),
)
# Boards that list other companies' jobs, whose posting answers 404 or 410 once it is gone.
BOARDS = ("builtin.com", "welcometothejungle.com", "himalayas.app", "getonbrd.com")
# A Built In address that goes where the posting's Apply button goes.
BUILTIN_APPLY = "handler=ApplyRedirect"
# Built In's answer when it wants a name and an email before it says where its Apply button goes, and the request that gives them.
BUILTIN_IDENTITY = "applyRequired"
BUILTIN_SAVE = "handler=HandleSaveNewUser"
# An address a posting's page redirects to once the posting is gone: GoFasti's "/?message=page-not-found", Himalayas'
# "/jobs?from=missing-job".
GONE = re.compile(r"(?:page|job|posting)[-_]?not[-_]?found|missing[-_]job|jobnotfound|/404(?:\.html?)?(?:$|[/?])|error=404", re.IGNORECASE)
# Words in an address that is a sign-in page.
SIGN_IN = ("login", "log-in", "signin", "sign-in", "signup", "sign-up", "auth")
# An Eightfold posting's address, and its public answer about it: `apply_redirect_url` when the employer's form is elsewhere
# (Morgan Stanley's on Workday), 404 once the posting is gone.
EIGHTFOLD_JOB = re.compile(r"/careers/job/(\d+)")
EIGHTFOLD_API = "https://{host}/api/apply/v2/jobs/{id}"


@dataclass(frozen=True)
class Route:
    """Where a posting's form is, and why the browser is not to open it, if it is not: closed, needs_you or no_form."""

    url: str
    stop: str = ""
    words: str = ""


@dataclass(frozen=True)
class Person:
    """The name and email a job board asks for before it says where its Apply button goes (Built In)."""

    first: str
    last: str
    email: str


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _on(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _walled_site(url: str) -> tuple[str, str]:
    host, path = _host(url), urlsplit(url).path.lower()
    return next(((name, key) for domain, part, name, key in WALLED if _on(host, domain) and part in path), ("", ""))


def walled(url: str) -> str:
    """The name of the site, when its form wants an account of its own first; empty for any other."""
    return _walled_site(url)[0]


def left_for_you(url: str, walled_sites: str | Mapping[str, str], key: str = "") -> bool:
    """Whether the form at `url` wants its own sign-in and walled_sites leaves that site for the person: a single setting for
    every site, or one by the site's name, "*" standing for every site not named. `key` names the site when its address does
    not (a company's own SuccessFactors careers page)."""
    key = key or _walled_site(url)[1]
    if not key:
        return False
    if isinstance(walled_sites, str):
        return walled_sites == NEEDS_YOU
    return walled_sites.get(key, walled_sites.get("*", NEEDS_YOU)) == NEEDS_YOU


def needs_you(url: str, name: str = "") -> Route:
    name = name or walled(url) or "This site"
    return Route(url, NEEDS_YOU, f"{name} wants you to sign in before its form, so it was not opened. Press o on the job to open it yourself.")


def _builtin_apply(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme or "https", parts.netloc, parts.path, BUILTIN_APPLY, ""))


async def _final(client: httpx.AsyncClient, url: str) -> str:
    """Where `url` lands after its redirects (a tracking link's), or `url` itself when that cannot be told."""
    try:
        answer = await client.get(url, follow_redirects=True)
    except httpx.HTTPError:
        return url
    return str(answer.url) if answer.status_code < 400 else url


async def _builtin(client: httpx.AsyncClient, url: str, job: Job | None, person: Person | None) -> Route:
    answer = await client.get(_builtin_apply(url), follow_redirects=False)
    if answer.status_code in (404, 410):
        return Route(url, CLOSED, "The posting is gone from Built In: it was not opened.")
    if not (answer.is_redirect and (location := answer.headers.get("location"))):
        return Route(url)
    target = urljoin(url, location)
    if not _on(_host(target), "builtin.com"):
        return Route(await _final(client, target))
    if any(word in urlsplit(target).path.lower() for word in SIGN_IN):
        return Route(url, NEEDS_YOU, "Built In wants you to sign in to apply to this one. Press o on the job to open it yourself.")
    if BUILTIN_IDENTITY not in urlsplit(target).query:
        return Route(url, NO_FORM, "This employer takes no online form: the posting on Built In says how to apply. Press o on the job to read it.")
    # Built In wants a name and an email before it says where the button goes: the employer's own board first, which asks
    # for nothing, then the name and email the form would be given anyway.
    if job is not None and (found := await on_employer_board(client, job.company, job.title, job.description)):
        return Route(found)
    if person is not None and person.first and person.last and "@" in person.email:
        await client.get(target, follow_redirects=True)
        parts = urlsplit(url)
        saved = await client.post(
            urlunsplit((parts.scheme or "https", parts.netloc, parts.path, BUILTIN_SAVE, "")),
            json={"firstName": person.first, "lastName": person.last, "email": person.email},
        )
        if saved.status_code == 200:
            again = await client.get(_builtin_apply(url), follow_redirects=False)
            if again.is_redirect and (location := again.headers.get("location")) and not _on(_host(found := urljoin(url, location)), "builtin.com"):
                return Route(await _final(client, found))
    return Route(url, NEEDS_YOU, "Built In wants your name and email before it shows the employer's form, and it did not take them. Press o on the job to open it yourself.")


async def _careers_page(client: httpx.AsyncClient, url: str, walled_sites: str | Mapping[str, str]) -> Route:
    """A company's own careers page, read for where its Apply button goes: an application site's address in the page, or one
    of its own Apply links that answers a redirect to one."""
    answer = await client.get(url, follow_redirects=True)
    kind = answer.headers.get("content-type", "text/html")
    if answer.status_code != 200 or not ("html" in kind or "text" in kind):
        return Route(url)
    page, final = answer.text, str(answer.url)
    if final != url and GONE.search(final) and not GONE.search(url):
        return Route(url, CLOSED, "The posting is gone from the company's site: its page sends to one that says so. It was not opened.")
    if is_successfactors_page(page):
        if left_for_you(url, walled_sites, "successfactors"):
            return needs_you(url, "SuccessFactors")
        return Route(url)
    if is_form_site(final):
        return Route(final)
    links = apply_links(final, page)
    for link in links:
        if is_form_site(link):
            return Route(link)
    for link in links[:2]:
        if is_form_site(landed := await _final(client, link)):
            return Route(landed)
    return Route(url)


async def _eightfold(client: httpx.AsyncClient, url: str) -> Route | None:
    """An Eightfold posting, by its public answer: the employer's form where Eightfold sends its Apply button, or closed once it
    is gone; None when the answer says neither."""
    host = _host(url)
    if not (_on(host, "eightfold.ai") and (found := EIGHTFOLD_JOB.search(urlsplit(url).path))):
        return None
    answer = await client.get(EIGHTFOLD_API.format(host=host, id=found.group(1)), headers={"Accept": "application/json"})
    if answer.status_code in (404, 410):
        return Route(url, CLOSED, "The posting is gone from the company's site: it was not opened.")
    if answer.status_code != 200:
        return None
    try:
        target = answer.json().get("apply_redirect_url")
    except ValueError:
        return None
    if isinstance(target, str) and target.startswith("https://") and not _on(_host(target), "eightfold.ai"):
        return Route(target)
    return None


async def _resolve(
    client: httpx.AsyncClient, url: str, walled_sites: str | Mapping[str, str], job: Job | None, person: Person | None,
) -> Route:
    host = _host(url)
    if (found := await _eightfold(client, url)) is not None:
        return found
    if left_for_you(url, walled_sites):
        # A site with an account of its own: the same posting on the employer's own board needs none.
        if job is not None and (found := await on_employer_board(client, job.company, job.title, job.description)):
            return Route(found)
        return needs_you(url)
    if _on(host, "builtin.com"):
        return await _builtin(client, url, job, person)
    if any(_on(host, board) for board in BOARDS):
        if job is not None and (found := await on_employer_board(client, job.company, job.title, job.description)):
            return Route(found)
        answer = await client.get(url, follow_redirects=True)
        if answer.status_code in (404, 410) or (str(answer.url) != url and GONE.search(str(answer.url)) and not GONE.search(url)):
            return Route(url, CLOSED, "The posting is gone from the board: it was not opened.")
        return Route(url)
    if not is_form_site(url):
        return await _careers_page(client, url, walled_sites)
    return Route(url)


def _asks(url: str, walled_sites: str | Mapping[str, str], job: Job | None) -> bool:
    """Whether anything is to be asked of the network before the browser opens for `url`: a board, a company's own careers
    page, or a walled site whose posting may be on the employer's own board."""
    host = _host(url)
    if _on(host, "eightfold.ai"):
        return True
    if left_for_you(url, walled_sites):
        return job is not None
    if any(_on(host, board) for board in BOARDS):
        return True
    return job is not None and not is_form_site(url) and not walled(url)


async def route(
    url: str, walled_sites: str | Mapping[str, str] = NEEDS_YOU, client: httpx.AsyncClient | None = None, job: Job | None = None,
    person: Person | None = None,
) -> Route:
    """Where the posting at `url` is to be applied to, or why it is not to be opened. `job` lets a board's posting be looked
    up on the employer's own board and a company's careers page be read; `person` gives Built In the name and email it asks
    for. Never raises: anything unclear is the posting as it was."""
    if not _asks(url, walled_sites, job):
        return needs_you(url) if left_for_you(url, walled_sites) else Route(url)
    try:
        if client is not None:
            found = await asyncio.wait_for(_resolve(client, url, walled_sites, job, person), TIMEOUT * 4)
        else:
            headers = {"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.5", "Accept-Language": "en-US,en;q=0.9"}
            async with httpx.AsyncClient(timeout=TIMEOUT, headers=headers, max_redirects=8) as own:
                found = await asyncio.wait_for(_resolve(own, url, walled_sites, job, person), TIMEOUT * 4)
    except Exception:  # noqa: BLE001  A check that fails is not an answer: the posting is tried as before.
        return needs_you(url) if left_for_you(url, walled_sites) else Route(url)
    if not found.stop and left_for_you(found.url, walled_sites):
        return needs_you(found.url)
    return found
