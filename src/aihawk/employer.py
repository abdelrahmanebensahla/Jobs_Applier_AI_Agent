"""The employer's own application site for a posting found somewhere else, from plain requests, before any browser opens.

A run of 123 applications on 2026-12-05 ended 83 times without a sent form, and most of the waste was in front of the form,
not in it:

- A company's own careers page (Phenom's for PwC and Merck, Booz Allen's, bill.com's) was opened in the browser and its
  Apply button followed for up to 60 model turns and 1.5 million tokens, when the page says in its own HTML where the button
  goes: a JSON `applyUrl` on the employer's Workday, a Greenhouse board embedded with `?gh_jid=`, an Apply link that answers
  a redirect to Workday.
- A job board that hides the employer's link behind its own sign-up (Jobicy) took 30 turns and 1.5 million tokens each time
  and never reached a form, when the same posting is listed on the employer's Greenhouse, Lever, Ashby or Workable board, which
  answer anyone in one request.

Only a clear answer changes anything: a board posting is matched by its exact title, and then by its description or by the
board's own company name, never by a title alone. Anything unclear leaves the posting as it was.
"""

from __future__ import annotations

import asyncio
import html as markup
import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

from aihawk.telemetry import vendor_of

# Hosts that serve no application form though a vendor's name is in them: a careers-page vendor's own files.
NOT_A_FORM = ("phenom", "other")
# Keys a careers page's own data gives its Apply button's address under (Phenom: applyUrl, applyUrlEN).
APPLY_KEYS = re.compile(r'"(?:applyUrl(?:EN)?|apply_url|applicationUrl|externalApplyUrl)"\s*:\s*"([^"]+)"')
IFRAME = re.compile(r"<iframe\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
ANCHOR = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.IGNORECASE | re.DOTALL)
HREF = re.compile(r"\bhref\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
TAG = re.compile(r"<[^>]+>")
# Greenhouse's and Ashby's boards embedded in a company's own page, by the board's name.
GREENHOUSE_EMBED = re.compile(r"greenhouse\.io/embed/job_(?:board|app)(?:/js)?\?(?:[^\"'\s]*&(?:amp;)?)?for=([\w-]+)", re.IGNORECASE)
ASHBY_EMBED = re.compile(r"jobs\.ashbyhq\.com/([\w.-]+)/embed", re.IGNORECASE)
# SAP SuccessFactors' careers sites (careers.<company>.com/job/<title>/<id>/): their Apply wants an account of the site's own.
SUCCESSFACTORS = re.compile(r"successfactors\.(?:com|eu)|sapsf\.", re.IGNORECASE)
SUCCESSFACTORS_APPLY = re.compile(r"/talentcommunity/apply/\d+|career_ns=job_(?:listing|apply)", re.IGNORECASE)

# Words a company's name carries that its board's address usually leaves out.
NAME_FILLER = {
    "inc", "llc", "ltd", "corp", "corporation", "co", "company", "the", "group", "holdings", "technologies", "technology", "labs",
    "hq", "io", "gmbh", "sa", "plc", "pbc", "limited", "incorporated",
}  # fmt: skip
# How much of the shorter description's words the other must share for two postings with one title to be one posting.
SAME_DESCRIPTION = 0.4


def is_form_site(url: str) -> bool:
    """Whether `url` is on an application-site vendor's host (Greenhouse, Workday, iCIMS...), not a company's own."""
    return vendor_of(urlsplit(url).hostname or "") not in NOT_A_FORM


def is_successfactors_page(html: str) -> bool:
    """Whether a careers page is SAP SuccessFactors' (its Apply goes to a sign-up of the site's own)."""
    return bool(SUCCESSFACTORS.search(html) and SUCCESSFACTORS_APPLY.search(html))


def _text(fragment: str) -> str:
    return " ".join(markup.unescape(TAG.sub(" ", fragment)).split())


def _unescape(value: str) -> str:
    try:
        return json.loads(f'"{value}"')
    except ValueError:
        return value.replace("\\/", "/")


def apply_links(page_url: str, html: str) -> list[str]:
    """Where a company's careers page sends its Apply button, as its HTML says it, best first: an application site's address
    (an embedded board's job, the page's own data, an iframe, an Apply link) and then the page's own Apply links on its host,
    to be followed for where they redirect. Empty when the page says nothing of it."""
    found: list[str] = []

    def add(url: str) -> None:
        url = markup.unescape(url.strip())
        if url.startswith(("http://", "https://", "/")) and (url := urljoin(page_url, url)) not in found:
            found.append(url)

    query = parse_qs(urlsplit(page_url).query)
    if (job := query.get("gh_jid", [""])[0]).isdigit() and (board := GREENHOUSE_EMBED.search(html)):
        add(f"https://job-boards.greenhouse.io/{board.group(1)}/jobs/{job}")
    if (job := query.get("ashby_jid", [""])[0]) and (board := ASHBY_EMBED.search(html)):
        add(f"https://jobs.ashbyhq.com/{board.group(1)}/{job}")
    for match in APPLY_KEYS.finditer(html):
        if is_form_site(url := _unescape(match.group(1))):
            add(url)
    for match in IFRAME.finditer(html):
        if is_form_site(urljoin(page_url, markup.unescape(match.group(1)))):
            add(match.group(1))
    own: list[str] = []
    for attributes, inner in ANCHOR.findall(html):
        if not (href := HREF.search(attributes)) or "apply" not in f"{_text(inner)} {attributes}".lower():
            continue
        url = urljoin(page_url, markup.unescape(href.group(1)))
        if is_form_site(url):
            add(url)
        elif urlsplit(url).hostname == urlsplit(page_url).hostname and url.split("#")[0] != page_url.split("#")[0]:
            own.append(url)
    for url in own:
        add(url)
    return found


def name_slugs(company: str) -> list[str]:
    """The names a company's board is likely kept under on Greenhouse, Lever, Ashby and Workable, likeliest first."""
    words = re.findall(r"[a-z0-9]+", re.sub(r"\(.*?\)", " ", company.lower().replace("&", " and ")))
    core = [word for word in words if word not in NAME_FILLER] or words
    slugs: list[str] = []
    for slug in ("".join(words), "".join(core), "-".join(words), "-".join(core)):
        if slug and slug not in slugs:
            slugs.append(slug)
    return slugs


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _content(text: str) -> set[str]:
    return {word for word in _words(_text(text)).split() if len(word) > 3}


def same_description(one: str, other: str) -> bool:
    """Whether two descriptions are one posting's: most of the shorter one's words are in the other."""
    first, second = _content(one), _content(other)
    if min(len(first), len(second)) < 20:
        return False
    return len(first & second) / min(len(first), len(second)) >= SAME_DESCRIPTION


async def _json(client: httpx.AsyncClient, url: str) -> object:
    try:
        answer = await client.get(url, follow_redirects=True)
    except httpx.HTTPError:
        return None
    if answer.status_code != 200:
        return None
    try:
        return answer.json()
    except ValueError:
        return None


# Each board: its listing's address for a name, and the postings in what it answers, as (title, address, description), with
# the company name the board itself gives, if it gives one.
async def _greenhouse(client: httpx.AsyncClient, slug: str) -> tuple[str, list[tuple[str, str, str]]]:
    data = await _json(client, f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
    if not isinstance(data, dict):
        return "", []
    # The board's own address for the job: absolute_url is the company's page when the board is embedded in it.
    jobs = [
        (job.get("title", ""), f"https://job-boards.greenhouse.io/{slug}/jobs/{job['id']}", job.get("content", ""))
        for job in data.get("jobs", []) if isinstance(job, dict) and str(job.get("id", "")).isdigit()
    ]
    name = ""
    if jobs:
        board = await _json(client, f"https://boards-api.greenhouse.io/v1/boards/{slug}")
        name = board.get("name", "") if isinstance(board, dict) else ""
    return name, jobs


async def _lever(client: httpx.AsyncClient, slug: str) -> tuple[str, list[tuple[str, str, str]]]:
    data = await _json(client, f"https://api.lever.co/v0/postings/{slug}?mode=json")
    if not isinstance(data, list):
        return "", []
    return "", [(job.get("text", ""), job.get("hostedUrl", ""), job.get("descriptionPlain", "")) for job in data if isinstance(job, dict)]


async def _ashby(client: httpx.AsyncClient, slug: str) -> tuple[str, list[tuple[str, str, str]]]:
    data = await _json(client, f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
    if not isinstance(data, dict):
        return "", []
    jobs = data.get("jobs", [])
    return "", [(job.get("title", ""), job.get("jobUrl", ""), job.get("descriptionPlain", "")) for job in jobs if isinstance(job, dict)]


async def _workable(client: httpx.AsyncClient, slug: str) -> tuple[str, list[tuple[str, str, str]]]:
    data = await _json(client, f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
    if not isinstance(data, dict):
        return "", []
    jobs = data.get("jobs", [])
    return data.get("name", ""), [(job.get("title", ""), job.get("url", ""), "") for job in jobs if isinstance(job, dict)]


BOARDS = (_greenhouse, _lever, _ashby, _workable)


async def on_employer_board(client: httpx.AsyncClient, company: str, title: str, description: str = "") -> str:
    """The posting's address on the employer's own Greenhouse, Lever, Ashby or Workable board, when one of the boards its
    name gives lists a posting of the same title that is clearly this one: its description is mostly the same, or the board
    names the same company. Empty when none is found."""
    if not company.strip() or not title.strip():
        return ""
    wanted, company_words = _words(title), _words(company)
    for slug in name_slugs(company)[:3]:
        answers = await asyncio.gather(*(board(client, slug) for board in BOARDS), return_exceptions=True)
        for answer in answers:
            if isinstance(answer, BaseException):
                continue
            name, jobs = answer
            for job_title, url, text in jobs:
                if _words(job_title) != wanted or not url.startswith("https://"):
                    continue
                if (description and text and same_description(description, text)) or (name and _words(name) == company_words):
                    return url
    return ""
