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

Only a clear answer changes anything. A timeout, an error or any other answer leaves the posting as it was, and the browser is
tried as before.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from aihawk.liveness import TIMEOUT, USER_AGENT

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
)
# Boards that list other companies' jobs, whose posting answers 404 or 410 once it is gone.
BOARDS = ("builtin.com", "welcometothejungle.com")
# A Built In address that goes where the posting's Apply button goes.
BUILTIN_APPLY = "handler=ApplyRedirect"
# Words in an address that is a sign-in page.
SIGN_IN = ("login", "log-in", "signin", "sign-in", "signup", "sign-up", "auth")


@dataclass(frozen=True)
class Route:
    """Where a posting's form is, and why the browser is not to open it, if it is not: closed, needs_you or no_form."""

    url: str
    stop: str = ""
    words: str = ""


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


def left_for_you(url: str, walled_sites: str | Mapping[str, str]) -> bool:
    """Whether the form at `url` wants its own sign-in and walled_sites leaves that site for the person: a single setting for
    every site, or one by the site's name, "*" standing for every site not named."""
    _, key = _walled_site(url)
    if not key:
        return False
    if isinstance(walled_sites, str):
        return walled_sites == NEEDS_YOU
    return walled_sites.get(key, walled_sites.get("*", NEEDS_YOU)) == NEEDS_YOU


def needs_you(url: str) -> Route:
    name = walled(url) or "This site"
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


async def _resolve(client: httpx.AsyncClient, url: str) -> Route:
    host = _host(url)
    if _on(host, "builtin.com"):
        answer = await client.get(_builtin_apply(url), follow_redirects=False)
        if answer.status_code in (404, 410):
            return Route(url, CLOSED, "The posting is gone from Built In: it was not opened.")
        if answer.is_redirect and (location := answer.headers.get("location")):
            target = urljoin(url, location)
            if _on(_host(target), "builtin.com"):
                if any(word in urlsplit(target).path.lower() for word in SIGN_IN):
                    return Route(url, NEEDS_YOU, "Built In wants you to sign in to apply to this one. Press o on the job to open it yourself.")
                return Route(url, NO_FORM, "This employer takes no online form: the posting on Built In says how to apply. Press o on the job to read it.")
            return Route(await _final(client, target))
        return Route(url)
    if any(_on(host, board) for board in BOARDS):
        answer = await client.get(url, follow_redirects=True)
        if answer.status_code in (404, 410):
            return Route(url, CLOSED, "The posting is gone from the board: it was not opened.")
    return Route(url)


async def route(url: str, walled_sites: str | Mapping[str, str] = NEEDS_YOU, client: httpx.AsyncClient | None = None) -> Route:
    """Where the posting at `url` is to be applied to, or why it is not to be opened. Never raises: anything unclear is the
    posting as it was."""
    if left_for_you(url, walled_sites):
        return needs_you(url)
    if not any(_on(_host(url), board) for board in BOARDS):
        return Route(url)
    try:
        if client is not None:
            found = await asyncio.wait_for(_resolve(client, url), TIMEOUT * 2)
        else:
            headers = {"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.5", "Accept-Language": "en-US,en;q=0.9"}
            async with httpx.AsyncClient(timeout=TIMEOUT, headers=headers, max_redirects=8) as own:
                found = await asyncio.wait_for(_resolve(own, url), TIMEOUT * 2)
    except Exception:  # noqa: BLE001  A check that fails is not an answer: the posting is tried as before.
        return Route(url)
    if not found.stop and left_for_you(found.url, walled_sites):
        return needs_you(found.url)
    return found
