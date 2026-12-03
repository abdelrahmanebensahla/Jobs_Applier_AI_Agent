"""Pages of an application form saved as the person clicks through it themselves: no model, no token.

    aihawk --record https://acme.wd1.myworkdayjobs.com/en-US/Careers/job/NYC/Engineer_R1/apply

The browser opens on the person's own profile at the address. They fill and move through the form as they would by hand; each
Enter in the terminal saves the page showing, and q ends it. Stop before Submit: nothing is sent by this command.

Each page is kept twice in `data/recorded/<host>/`: its HTML (`NN-<step>.html`) and the list of its controls
(`NN-<step>.json`), each with its `data-automation-id`, tag, type, role, label and options. They are what the code that fills
Workday's steps is written and tested against.

The person's details are taken out before anything is written: every `value` attribute, and the email, name, phone, address,
links and password from their answers, wherever they show. The pages can then be shared to have the code written.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# The page as it is now, and its controls with what tells each apart.
PAGE = r"""(() => {
  const label = (el) => {
    const by = el.getAttribute('aria-labelledby');
    if (by) return by.split(/\s+/).map((id) => (document.getElementById(id) || {}).innerText || '').join(' ').trim();
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return l.innerText.trim(); }
    const wrap = el.closest('label, [data-automation-id^="formField"], fieldset');
    return ((el.getAttribute('aria-label') || '') || (wrap ? (wrap.querySelector('label, legend') || wrap).innerText : '')).trim().slice(0, 200);
  };
  const shown = (el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const controls = Array.from(document.querySelectorAll(
    'input, select, textarea, button, [role="button"], [role="combobox"], [role="listbox"], [role="option"], [role="radio"], [role="checkbox"], [data-automation-id]'
  )).filter(shown).slice(0, 600).map((el) => ({
    automation_id: el.getAttribute('data-automation-id') || '',
    tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || '', role: el.getAttribute('role') || '',
    id: el.id || '', name: el.getAttribute('name') || '', label: label(el),
    text: (el.children.length ? '' : (el.innerText || '').trim()).slice(0, 120),
    required: el.required || el.getAttribute('aria-required') === 'true',
    haspopup: el.getAttribute('aria-haspopup') || '',
    options: el.tagName === 'SELECT' ? Array.from(el.options).map((o) => o.text.trim()).slice(0, 80) : [],
  }));
  const step = document.querySelector('[data-automation-id="progressBarActiveStep"]');
  return {url: location.href, title: document.title, step: step ? step.innerText.trim() : '', controls,
          html: '<!doctype html>\n' + document.documentElement.outerHTML};
})()"""

# The answers whose values are the person's own details, by a word in their name.
PERSONAL = re.compile(r"name|email|phone|mobile|address|street|city|zip|postal|linkedin|github|website|url|portfolio|password", re.IGNORECASE)
VALUE_ATTRIBUTE = re.compile(r'\svalue="[^"]*"')


def personal_values(answers: dict[str, str]) -> list[str]:
    """The person's details among the answers, longest first, so that a full address goes before the city it holds."""
    values = {value.strip() for name, value in answers.items() if PERSONAL.search(name) and len(value.strip()) >= 3}
    return sorted(values, key=len, reverse=True)


def scrub(text: str, personal: list[str]) -> str:
    """`text` with every value attribute emptied and each of the person's details replaced by a placeholder."""
    text = VALUE_ATTRIBUTE.sub(' value=""', text)
    for value in personal:
        text = re.sub(re.escape(value), "[redacted]", text, flags=re.IGNORECASE)
    return text


def _slug(words: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", words.lower()).strip("-")[:40] or "page"


async def save_page(session: Any, folder: Path, number: int, personal: list[str]) -> Path:
    """The page showing, written as `NN-<step>.html` and `NN-<step>.json` in `folder`; the HTML file's path."""
    from aihawk.apply import tool_text

    page = json.loads(tool_text(await session.call_tool("browser_evaluate", {"expression": PAGE})))
    name = f"{number:02d}-{_slug(page.get('step') or page.get('title') or '')}"
    folder.mkdir(parents=True, exist_ok=True)
    html = folder / f"{name}.html"
    html.write_text(scrub(page.pop("html", ""), personal), encoding="utf-8")
    (folder / f"{name}.json").write_text(scrub(json.dumps(page, ensure_ascii=False, indent=1), personal), encoding="utf-8")
    return html


async def record(
    profile: Path, home: Path, out: Path, url: str, answers: dict[str, str], next_step: Callable[[], Awaitable[bool]],
    say: Callable[[str], None] = print,
) -> list[Path]:
    """Open the browser on `profile` at `url`, then save the page each time `next_step` answers True, until it answers False.
    The files written, in order."""
    from aihawk.apply import _open_browser, _server

    folder = out / (urlsplit(url).hostname or "site")
    personal = personal_values(answers)
    saved: list[Path] = []
    async with _server(home, home) as (session, _):
        await _open_browser(session, profile)
        try:
            await session.call_tool("browser_navigate", {"url": url})
            while await next_step():
                saved.append(await save_page(session, folder, len(saved) + 1, personal))
                say(f"Saved {saved[-1].name}. Move to the next step in the browser, then press Enter again (q ends).")
        finally:
            await session.call_tool("browser_close", {})
    return saved
