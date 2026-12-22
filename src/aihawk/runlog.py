"""One folder per application with everything that happened on it, to find out afterwards why it did not go through.

`data/runs/<time>-<company>-<id>/` holds:

- `events.jsonl`: one line per event, in order, written as it happens (so a run that is cut short keeps what it had): the way to
  the form, every model call with what it answered, every browser call with its arguments, its answer and its time, what the code
  told the model, each error the code went past, the send and what the page said, the outcome.
- `summary.json`: the run in one record. `diagnosis` (`aihawk --diagnose`) groups these by cause.
- for a form that was not confirmed as sent, the page where it stopped: `page.html`, `controls.json`, `snapshot.txt`,
  `network.json` (the site's refused requests and what it answered to the form's own) and `page.png`.

The folder stays on this computer. The person's details from their answers and CV, the account password, mailed codes and API
keys are taken out of every text before it is written, and a mailbox's pages are not kept at all. `page.png` is a picture, so it
shows the form as it was.

Nothing here may stop an application: a log that cannot be written is given up in silence.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import shutil
import time
import traceback
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import suppress
from contextvars import ContextVar
from datetime import datetime, timedelta
from functools import lru_cache, wraps
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import quote, urlsplit

from aihawk import __version__
from aihawk.recorder import PAGE as CONTROLS_PAGE
from aihawk.recorder import VALUE_ATTRIBUTE, personal_values

FOLDER = "runs"
EVENTS = "events.jsonl"
SUMMARY = "summary.json"
REPORT = "diagnosis.md"
# The latest runs are kept whole up to this size in all; an older one keeps its summary alone, and past RUNS_KEPT nothing.
WHOLE_BYTES = 500_000_000
RUNS_KEPT = 3000
# The most characters kept of a page reading, of any other answer, of an error, and of a script sent to the page.
READING, ANSWER, ERROR, SCRIPT = 6000, 1500, 4000, 400
READING_TOOLS = frozenset({"browser_snapshot", "browser_read_html", "browser_read_text"})
PAGE_BYTES = 1_500_000
# How long the page of a form that stopped is given to be read.
CAPTURE_S = 30.0
LAST_CALLS = 8
# How a run that the process did not live to end is told: its summary still says so.
RUNNING = "running"

HIDDEN = "(hidden)"
REDACTED = "[redacted]"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+(?:@|%40)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
PROFILE_LINK = re.compile(r"(?:linkedin\.com/in|github\.com)/[A-Za-z0-9_%.-]+", re.IGNORECASE)
PHONE = re.compile(r"(?<![\w.])\+?\(?\d[\d ().-]{7,}\d(?!\w)")
# A provider's key. Narrower than llm.KEY_SHAPE, which takes "skills" and "task-list" for one: here a page's words must stay.
KEY = re.compile(r"\b(?:sk-|AIza|gsk_|xai-)[-_A-Za-z0-9]{12,}")
# What a site's answers and addresses carry to say who is signed in.
TOKEN = re.compile(r"eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+){1,2}")
TOKEN_FIELD = re.compile(
    r"""((?:\\?["'])?[\w-]*(?:token|secret|passw(?:or)?d|csrf|xsrf|session_?id|api_?key|signature)[\w-]*(?:\\?["'])?\s*[:=]\s*(?:\\?["'])?)[^\s"'&,;<>\\}]{6,}""",
    re.IGNORECASE,
)
# Answers that say nothing about who the person is: taking them out would take words out of every line.
PLAIN_ANSWERS = frozenset({"yes", "no", "none", "n/a", "true", "false", "null", "not applicable", "remote"})
# A code as a site mails it: digits, or capitals and digits together.
MAILED_CODE = re.compile(r"\b(?:\d{4,8}|(?=[A-Z]*\d)(?=\d*[A-Z])[A-Z0-9]{5,10})\b")
YEAR = re.compile(r"(?:19|20)\d\d")
NOT_READ = re.compile(r"<(script|style|noscript)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)

F = TypeVar("F", bound=Callable[..., Any])


def _quiet(method: F) -> F:
    """A log's own failure is never the application's."""

    @wraps(method)
    def safe(*args: Any, **kwargs: Any) -> Any:
        try:
            return method(*args, **kwargs)
        except Exception:  # noqa: BLE001
            return None

    return safe  # type: ignore[return-value]


@lru_cache(maxsize=1)
def build() -> str:
    """Which code ran: the commit when it runs from a clone, and a mark of the source files, the same for the same code. The
    version alone does not change between fixes, and a cause that ended with a fix is told by this."""
    here = Path(__file__).resolve().parent
    mark = hashlib.sha256()
    with suppress(OSError):
        for path in sorted(here.rglob("*")):
            if path.suffix in (".py", ".md", ".sql"):
                mark.update(path.read_bytes())
    commit = ""
    with suppress(OSError, IndexError):
        git = here.parents[1] / ".git"
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        commit = head if not head.startswith("ref: ") else (git / head[5:]).read_text(encoding="utf-8").strip()
    return f"{commit[:8]}+{mark.hexdigest()[:8]}" if commit else mark.hexdigest()[:8]


class Cleaner:
    """Takes the person's details and the secrets out of a text."""

    def __init__(self, answers: dict[str, str] | None = None, cv_text: str = "", secrets: Iterable[str] = ()) -> None:
        self.secrets: list[str] = []
        self.words: list[re.Pattern[str]] = []
        for secret in secrets:
            self.hide(secret)
        answers = answers or {}
        values = [value for value in personal_values(answers) if value.lower() not in PLAIN_ANSWERS]
        first_line = next((line.strip("# *\t") for line in cv_text.splitlines() if line.strip("# *\t")), "")
        if 1 < len(first_line.split()) <= 4 and not re.search(r"[\d@:/]", first_line):
            values += [first_line, *(part for part in first_line.split() if len(part) >= 3)]
        phones = [value for value in values if sum(char.isdigit() for char in value) >= 9 and not re.search(r"[A-Za-z]", value)]
        phones += PHONE.findall(cv_text[:1500])
        for phone in dict.fromkeys(phones):
            # However a form writes it: the last ten digits, with anything a phone number is written with between them.
            digits = re.sub(r"\D", "", phone)[-10:]
            if len(digits) >= 9:
                self.words.append(re.compile(r"(?:\+?\d{1,3}[\s().-]*)?\(?" + r"[\s().-]*".join(digits)))
        for value in sorted(dict.fromkeys(values), key=len, reverse=True):
            bare = re.sub(r"^(?:https?://)?(?:www\.)?", "", value).rstrip("/")
            for form in dict.fromkeys((value, bare, quote(value), quote(value, safe=""), value.replace(" ", "+"))):
                if len(form) >= 3:
                    self.words.append(re.compile(rf"(?<!\w){re.escape(form)}(?!\w)", re.IGNORECASE))

    def hide(self, secret: str) -> None:
        """One more value never to be written, as it is and as JSON and an address write it."""
        secret = str(secret or "").strip()
        for form in (secret, json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1], quote(secret, safe="")):
            if len(form) >= 4 and form not in self.secrets:
                self.secrets.append(form)
        self.secrets.sort(key=len, reverse=True)

    def text(self, text: str) -> str:
        from aihawk import errors  # Here: errors imports the model layer, which writes to this log.

        for secret in (*self.secrets, *errors.secrets):
            text = text.replace(secret, HIDDEN)
        text = KEY.sub(HIDDEN, text)
        text = TOKEN_FIELD.sub(lambda found: found.group(1) + HIDDEN, TOKEN.sub(HIDDEN, text))
        text = PROFILE_LINK.sub(REDACTED, EMAIL.sub(REDACTED, text))
        for word in self.words:
            text = word.sub(REDACTED, text)
        return text

    def value(self, value: Any) -> Any:
        """The same for whatever goes in an event: every text in it, before it is written as JSON."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {str(key): self.value(item) for key, item in value.items()}
        if isinstance(value, list | tuple | set | frozenset):
            return [self.value(item) for item in value]
        return value if value is None or isinstance(value, bool | int | float) else self.text(str(value))


def cut(text: str, most: int) -> str:
    """The start of a text, saying how much of it is not there."""
    return text if len(text) <= most else f"{text[:most]}… ({len(text):,} characters)"


def _shape(text: str) -> str:
    """An error's message without what differs each time, so that the same error counts as one."""
    text = re.sub(r"'[^']*'|\"[^\"]*\"|`[^`]*`", "'…'", " ".join(text.split()))
    return re.sub(r"\d+", "N", text)[:160]


class RunLog:
    """The log of one application."""

    def __init__(self, folder: Path, cleaner: Cleaner, **about: Any) -> None:
        self.folder = folder
        self.cleaner = cleaner
        self.started = time.monotonic()
        # Whether the browser is on the person's mailbox, whose pages are not kept.
        self.in_mailbox = False
        self.mail_read = False
        self.turns = 0
        self.tokens_in = self.tokens_out = self.cached = 0
        self.model_s = self.waited_s = 0.0
        self.tools: dict[str, list[float]] = {}
        self.tool_errors: Counter[str] = Counter()
        self.model_errors: Counter[str] = Counter()
        self.problems: list[str] = []
        self.last_calls: list[str] = []
        # The scripts the model asked to run on the page, to tell its readings from the many the code makes.
        self.asked: set[str] = set()
        self.http: list[str] = []
        self.empty: list[str] = []
        self.invalid = ""
        self.kept: list[str] = []
        self.about: dict[str, Any] = {"id": folder.name, "at": datetime.now().astimezone().isoformat(timespec="seconds"), "version": __version__, "build": build(), **about}
        self._start()

    @_quiet
    def _start(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self._summary({"status": RUNNING})
        self.event("start", **self.about)

    def _summary(self, more: dict[str, Any]) -> None:
        text = json.dumps(self.cleaner.value({**self.about, **more}), ensure_ascii=False, indent=1)
        (self.folder / SUMMARY).write_text(text, encoding="utf-8")

    @_quiet
    def event(self, kind: str, **data: Any) -> None:
        """One line of events.jsonl: the seconds since the start, what happened, and its details with nothing of the person."""
        line = {"t": round(time.monotonic() - self.started, 1), "event": kind, **({"turn": self.turns} if self.turns else {}), **self.cleaner.value(data)}
        with (self.folder / EVENTS).open("a", encoding="utf-8") as out:
            out.write(json.dumps(line, ensure_ascii=False) + "\n")

    @_quiet
    def know(self, **about: Any) -> None:
        """What is learned about the run on its way (the form's address, its vendor, the settings), for its summary."""
        self.about.update(about)
        self.event("known", **about)
        self._summary({"status": RUNNING})

    @_quiet
    def model(self, request: dict[str, Any], response: Any, seconds: float) -> None:
        """One answered model call: what for, how large, how long, and what it said and asked the browser to do."""
        usage = getattr(response, "usage", None)
        choice = response.choices[0]
        message = choice.message
        calls = [
            {"name": call.function.name, "arguments": cut(self.cleaner.text(str(call.function.arguments or "")), ANSWER)}
            for call in getattr(message, "tool_calls", None) or []
        ]
        if request.get("tools"):
            self.turns += 1
            for call in getattr(message, "tool_calls", None) or []:
                with suppress(ValueError, AttributeError):
                    self.asked.add(str(json.loads(call.function.arguments or "{}").get("expression") or ""))
        taken, given = int(getattr(usage, "prompt_tokens", 0) or 0), int(getattr(usage, "completion_tokens", 0) or 0)
        cached = int(getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0) or 0)
        self.tokens_in += taken
        self.tokens_out += given
        self.cached += cached
        self.model_s += seconds
        thought = cut(self.cleaner.text(str(getattr(message, "reasoning_content", None) or "")), ANSWER)
        self.event(
            "model", purpose=_purpose(request), model=request.get("model"), seconds=round(seconds, 1), tokens_in=taken, cached=cached, tokens_out=given,
            messages=len(request.get("messages") or ()), finish=getattr(choice, "finish_reason", None),
            said=cut(self.cleaner.text(str(message.content or "")), READING), **({"thought": thought} if thought else {}), **({"calls": calls} if calls else {}),
        )

    @_quiet
    def model_failed(self, request: dict[str, Any], error: BaseException, seconds: float) -> None:
        """One model call that ended in an error, retried or not."""
        from aihawk.llm import error_name

        name = error_name(error)
        self.model_errors[name] += 1
        self.model_s += seconds
        self.event("model_error", purpose=_purpose(request), model=request.get("model"), seconds=round(seconds, 1), error=name, said=cut(self.cleaner.text(str(error)), ANSWER))

    @_quiet
    def call(self, name: str, arguments: dict[str, Any], answer: str, failed: bool, seconds: float, mailbox: bool) -> None:
        """One browser call. `mailbox` says whether an address it goes to is the person's mailbox: from then on the answers are
        left out, and the codes in them hidden wherever they are typed, until the browser goes elsewhere."""
        if name == "browser_navigate":
            self.in_mailbox = mailbox
        count, total = self.tools.get(name, [0, 0.0])
        self.tools[name] = [count + 1, total + seconds]
        shown = dict(arguments)
        if self.in_mailbox:
            self.mail_read = True
            for code in MAILED_CODE.findall(answer):
                if not YEAR.fullmatch(code):
                    self.cleaner.hide(code)
            answer = "(the mailbox: not kept)"
        elif self.mail_read:
            # A code typed a box at a time is no longer the code the cleaner knows.
            shown = {key: HIDDEN if key in ("text", "key") and len(str(value)) == 1 and str(value).isalnum() else value for key, value in shown.items()}
        by_code = name == "browser_evaluate" and str(arguments.get("expression")) not in self.asked
        if isinstance(shown.get("expression"), str):
            shown["expression"] = cut(" ".join(shown["expression"].split()), SCRIPT)
        answer = self.cleaner.text(answer)
        if failed:
            self.tool_errors[f"{name}: {_shape(answer)}"] += 1
        most = ERROR if failed else READING if name in READING_TOOLS else ANSWER
        shown = self.cleaner.value(shown)
        if name not in ("browser_evaluate", "browser_take_screenshot"):
            line = f"{name} {json.dumps(shown, ensure_ascii=False)[:200]} -> {'ERROR ' if failed else ''}{' '.join(answer.split())[:160]}"
            self.last_calls = [*self.last_calls[1 - LAST_CALLS :], line]
        self.event("call", name=name, arguments=shown, seconds=round(seconds, 2), **({"failed": True} if failed else {}), **({"by_code": True} if by_code else {}), answer=cut(answer, most))

    @_quiet
    def problem(self, where: str, error: BaseException) -> None:
        """An error the code went past, or that ended the application, with where it came from: the screen only says that one did."""
        while isinstance(error, BaseExceptionGroup) and error.exceptions:
            error = error.exceptions[0]
        last = traceback.extract_tb(error.__traceback__)[-1:] if error.__traceback__ else []
        at = f" at {Path(last[0].filename).name}:{last[0].lineno}" if last else ""
        self.problems.append(self.cleaner.text(f"{where}: {type(error).__name__}{at}: {cut(' '.join(str(error).split()), 200)}"))
        self.event("problem", where=where, error=type(error).__name__, traceback=cut(self.cleaner.text("".join(traceback.format_exception(error))), 3 * ERROR))

    @_quiet
    def fields(self, when: str, fields: list[dict[str, Any]], invalid: str = "") -> None:
        """The form's fields as they stand: each one's label, kind, and whether it is required and filled, never its value."""
        self.empty = [str(item.get("label") or "(no label)")[:120] for item in fields if item.get("required") and not item.get("now")]
        self.invalid = invalid
        rows = [
            {"label": str(item.get("label") or "")[:160], "kind": str(item.get("kind") or ""), "required": bool(item.get("required")), "filled": bool(item.get("now"))}
            for item in fields
        ]
        self.event("fields", when=when, required_empty=self.empty, invalid=invalid, fields=rows)

    async def capture(self, session: Any) -> None:
        """The page where a form stopped, each part on its own: one that cannot be read leaves the others."""
        if self.in_mailbox:
            self.event("capture", kept=[], why="the browser was on the mailbox")
            return
        started = time.monotonic()
        with suppress(Exception):
            async with asyncio.timeout(CAPTURE_S):
                for part in (self._keep_page, self._keep_fields, self._keep_snapshot, self._keep_network, self._keep_picture):
                    try:
                        await part(session)
                    except Exception as error:  # noqa: BLE001
                        self.event("not_captured", part=part.__name__, error=type(error).__name__, said=cut(str(error), 300))
        self.event("capture", kept=self.kept, seconds=round(time.monotonic() - started, 1))

    def _write(self, name: str, content: str | bytes) -> None:
        path = self.folder / name
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        self.kept.append(name)

    async def _keep_page(self, session: Any) -> None:
        page = json.loads(_text(await session.call_tool("browser_evaluate", {"expression": CONTROLS_PAGE})))
        html = VALUE_ATTRIBUTE.sub(' value=""', NOT_READ.sub("", str(page.pop("html", ""))))
        self._write("page.html", self.cleaner.text(html)[:PAGE_BYTES])
        self._write("controls.json", json.dumps(self.cleaner.value(page), ensure_ascii=False, indent=1))

    async def _keep_fields(self, session: Any) -> None:
        from aihawk.apply import _invalid_fields
        from aihawk.replay import fields_now

        self.fields("the end", await fields_now(session), await _invalid_fields(session))

    async def _keep_snapshot(self, session: Any) -> None:
        # A form in an iframe is not in the page's own HTML: the snapshot reads those too.
        self._write("snapshot.txt", self.cleaner.text(_text(await session.call_tool("browser_snapshot", {}))))

    async def _keep_network(self, session: Any) -> None:
        """The requests the site refused or that failed, and what it answered to what the page sent it: a form that says nothing
        on the page often says it there. The browser never gives what was sent, only its size."""
        every = json.loads(_text(await session.call_tool("browser_network", {"strip_query": True, "max_entries": 500})))
        failed = [row for row in _entries(every) if (row.get("status") or 0) >= 400 or row.get("failure")]
        asked = {"methods": ["POST", "PUT", "PATCH"], "resource_types": ["xhr", "fetch", "document"], "include_bodies": True, "strip_query": True}
        sent, since = [], None
        for _ in range(4):
            part = json.loads(_text(await session.call_tool("browser_network", {**asked, **({"since_id": since} if since else {})})))
            sent += _entries(part)
            since = part.get("next_since_id")
            if not part.get("more") or not since:
                break
        rows, seen = [], {row.get("id") for row in sent[-40:]}
        for row in [*(row for row in failed[-60:] if row.get("id") not in seen), *sent[-40:]]:
            # Only what shows how the request went: an answer's text is the site's, cut to where its errors are.
            row = {key: row.get(key) for key in ("id", "method", "url", "resource_type", "status", "failure", "duration_ms", "response_body") if row.get(key) not in (None, "")}
            if "response_body" in row:
                row["response_body"] = cut(self.cleaner.text(str(row["response_body"])), ERROR)
            rows.append(row)
        # Refusals of the form's own site first in the summary: a tracker that fails says nothing.
        host = urlsplit(str(self.about.get("url") or "")).hostname or ""
        site = ".".join(host.split(".")[-2:])
        own = [row for row in failed if site and site in (urlsplit(str(row.get("url"))).hostname or "")]
        self.http = list(dict.fromkeys(f"{row.get('method')} {str(row.get('url'))[:140]} -> {row.get('status') or row.get('failure')}" for row in own))[-10:]
        self._write("network.json", json.dumps(self.cleaner.value(rows), ensure_ascii=False, indent=1))

    async def _keep_picture(self, session: Any) -> None:
        picture = await session.call_tool("browser_take_screenshot")
        data = next(part.data for part in picture.content if getattr(part, "type", "") == "image")
        self._write("page.png", base64.b64decode(data))

    @_quiet
    def end(self, status: str, reason: str = "", summary: str = "", cause: str = "", steps: int = 0, invalid: str = "", stuck: Any = None, cost: float | None = None) -> None:
        """The run's outcome, and its summary written for good."""
        ended = {
            "status": status, "reason": reason, "cause": cause or reason, "summary": cut(self.cleaner.text(summary), ANSWER), "steps": steps,
            "seconds": round(time.monotonic() - self.started, 1), "tokens_in": self.tokens_in, "cached": self.cached, "tokens_out": self.tokens_out,
            "cost": round(cost, 5) if cost is not None else None, "model_seconds": round(self.model_s, 1), "waited_seconds": round(self.waited_s, 1),
            "tools": {name: [int(count), round(seconds, 1)] for name, (count, seconds) in sorted(self.tools.items(), key=lambda item: -item[1][1])},
            "tool_errors": dict(self.tool_errors.most_common(20)), "model_errors": dict(self.model_errors), "problems": self.problems[-20:],
            "required_empty": self.empty[:20], "invalid": invalid or self.invalid, "stuck": stuck, "refused_requests": self.http,
            "last_calls": self.last_calls, "kept": self.kept,
        }
        self.event("end", **{key: ended[key] for key in ("status", "reason", "cause", "summary", "steps", "seconds", "cost")})
        self._summary(ended)


def _text(result: Any) -> str:
    return "\n".join(getattr(part, "text", "") for part in result.content if getattr(part, "text", ""))


def _entries(answer: Any) -> list[dict[str, Any]]:
    rows = answer.get("entries") if isinstance(answer, dict) else answer
    return [row for row in rows or [] if isinstance(row, dict)]


def _purpose(request: dict[str, Any]) -> str:
    """What a model call was for: the form's agent, or the name of the answer asked for."""
    if request.get("tools"):
        return "agent"
    shape = request.get("response_format") or {}
    return str((shape.get("json_schema") or {}).get("name") or shape.get("type") or "text")


# The application being logged, in its own task: None outside one, and in a test that opened none.
RUN: ContextVar[RunLog | None] = ContextVar("aihawk_run", default=None)


def event(kind: str, **data: Any) -> None:
    if run := RUN.get():
        run.event(kind, **data)


def problem(where: str, error: BaseException) -> None:
    if run := RUN.get():
        run.problem(where, error)


def mailed(code: str) -> None:
    """A code or a link the code read in the mailbox, never to be written in the log of its application."""
    if (run := RUN.get()) and code:
        run.mail_read = True
        run.cleaner.hide(code)


async def note_fields(session: Any, when: str, extra: str = "") -> None:
    """The form's fields at a moment that matters, when a run is being logged."""
    if run := RUN.get():
        from aihawk.replay import fields_now

        with suppress(Exception):
            run.fields(when, await fields_now(session, extra))


async def capture(session: Any) -> None:
    if run := RUN.get():
        await run.capture(session)


def begin(data_dir: Path, company: str, job_id: str, cleaner: Cleaner, **about: Any) -> RunLog:
    """A new run's log, in a folder of its own that sorts by time."""
    runs = data_dir / FOLDER
    _prune(runs)
    slug = re.sub(r"[^a-z0-9]+", "-", company.lower()).strip("-")[:30] or "job"
    name = f"{datetime.now():%Y%m%d-%H%M%S}-{slug}-{hashlib.sha256(job_id.encode()).hexdigest()[:6]}"
    folder, again = runs / name, 1
    while folder.exists():
        again += 1
        folder = runs / f"{name}-{again}"
    return RunLog(folder, cleaner, company=company, job_id=job_id, **about)


@_quiet
def _prune(runs: Path) -> None:
    """The latest WHOLE_BYTES of logs kept whole, the ones before cut to their summary, and nothing past RUNS_KEPT."""
    folders = sorted((path for path in runs.iterdir() if path.is_dir()), reverse=True) if runs.is_dir() else []
    total = 0
    for at, folder in enumerate(folders):
        if at >= RUNS_KEPT:
            shutil.rmtree(folder, ignore_errors=True)
            continue
        files = {path: path.stat().st_size for path in folder.iterdir() if path.name != SUMMARY}
        total += sum(files.values())
        if total > WHOLE_BYTES:
            for path in files:
                with suppress(OSError):
                    path.unlink()


# Reading the logs back.


def summaries(data_dir: Path, days: int | None = None) -> list[dict[str, Any]]:
    """The runs' summaries, the latest first."""
    runs = data_dir / FOLDER
    since = f"{datetime.now() - timedelta(days=days):%Y%m%d-%H%M%S}" if days is not None else ""
    out = []
    for folder in sorted((path for path in runs.iterdir() if path.name >= since), reverse=True) if runs.is_dir() else []:
        with suppress(OSError, ValueError):
            kept = json.loads((folder / SUMMARY).read_text(encoding="utf-8"))
            if isinstance(kept, dict):
                out.append(kept)
    return out


SENT = ("submitted", "unconfirmed")
# Ends that no change to the form filling would mend: listed apart, so that they do not hide the ones it would.
NOT_FAULTS = frozenset({
    "dry_run", "skipped_at_review", "review_timed_out", "closed", "needs_you", "no_form", "no_credit", "no_access", "no_model",
})


def _when(run: dict[str, Any]) -> str:
    return str(run.get("at", ""))[:16].replace("T", " ")


def _counted(counter: Counter[str], most: int) -> list[str]:
    return [f"- {count}x {what}" for what, count in counter.most_common(most)]


def diagnosis(data_dir: Path, days: int = 14, groups_shown: int = 15) -> str:
    """The runs of the last `days`, read for what to fix: the rate by build, each cause with what its runs have in common and
    where their logs are, the errors the code went past, and where the time went."""
    every = summaries(data_dir, days)
    if not every:
        return f"No run logged in the last {days} days, in {data_dir / FOLDER}. Every application is logged from now on."
    runs = [run for run in every if not run.get("dry_run")]
    failed = [run for run in runs if run.get("status") not in ("submitted", RUNNING) and run.get("reason") not in NOT_FAULTS]
    out = [
        f"# Applications of the last {days} days",
        "",
        (
            f"{len(runs)} tried ({len(every) - len(runs)} dry runs beside them), {sum(run.get('status') == 'submitted' for run in runs)} sent, "
            f"{len(failed)} not sent or not confirmed for a cause worth fixing. Logs: {data_dir / FOLDER}"
        ),
        "",
        "## By build, the latest first",
        "",
    ]
    builds: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        builds.setdefault(str(run.get("build")), []).append(run)
    for name, mine in builds.items():
        sent = sum(run.get("status") == "submitted" for run in mine)
        out.append(f"- {name}: {sent} of {len(mine)} sent ({100 * sent / len(mine):.0f}%), {_when(mine[-1])} to {_when(mine[0])}")
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for run in failed:
        site = str(run.get("vendor") or "other")
        groups.setdefault((site if site != "other" else str(run.get("site") or "other"), str(run.get("cause") or run.get("status"))), []).append(run)
    out += ["", "## What stopped them, the costliest first", ""]
    ranked = sorted(groups.items(), key=lambda item: (-len(item[1]), -sum(run.get("steps") or 0 for run in item[1])))
    for (site, cause), mine in ranked[:groups_shown]:
        cost = sum(run.get("cost") or 0 for run in mine)
        out.append(f"### {len(mine)}x {site}: {cause}")
        out.append("")
        out.append(f"{sum(run.get('steps') or 0 for run in mine)} turns, {sum(run.get('seconds') or 0 for run in mine) / 60:.0f} minutes, ${cost:.2f} spent.")
        for title, key in (("Required and empty", "required_empty"), ("Refused by the site", "refused_requests"), ("Errors gone past", "problems")):
            if common := Counter(str(what) for run in mine for what in dict.fromkeys(run.get(key) or ())):
                out.append(f"- {title}: " + "; ".join(f"{what} ({count})" for what, count in common.most_common(4)))
        if said := next((run["invalid"] for run in mine if run.get("invalid")), ""):
            out.append(f"- The page said: {said}")
        slips: Counter[str] = Counter()
        for run in mine:
            slips.update(run.get("tool_errors") or {})
        if slips:
            out.append("- Browser calls that failed: " + "; ".join(f"{what} ({count})" for what, count in slips.most_common(3)))
        out.append(f"- Latest, {_when(mine[0])}: {cut(' '.join(str(mine[0].get('summary') or '').split()), 300)}")
        if mine[0].get("last_calls"):
            out.append(f"- Its last call: {mine[0]['last_calls'][-1]}")
        out.append("- Logs: " + ", ".join(str(run.get("id")) for run in mine[:5]) + (f" and {len(mine) - 5} more" if len(mine) > 5 else ""))
        out.append("")
    if not ranked:
        out += ["Nothing.", ""]
    elif len(ranked) > groups_shown:
        out += [f"And {len(ranked) - groups_shown} smaller causes.", ""]
    if cut_short := [run for run in runs if run.get("status") == RUNNING]:
        out += ["## Never ended (still running, or AIHawk was closed or crashed)", "", *(f"- {_when(run)} {run.get('id')}" for run in cut_short[:10]), ""]
    if others := Counter(str(run.get("reason")) for run in runs if run.get("reason") in NOT_FAULTS):
        out += ["## Ended for another reason", "", *_counted(others, 10), ""]
    problems = Counter(_shape(str(what)) for run in every for what in run.get("problems") or ())
    slips = Counter()
    refusals: Counter[str] = Counter()
    for run in every:
        slips.update(run.get("tool_errors") or {})
        refusals.update(run.get("model_errors") or {})
    for title, counter in (
        ("Errors the code went past, every run", problems), ("Browser calls that failed, every run", slips), ("AI calls that failed, every run", refusals),
    ):
        if counter:
            out += [f"## {title}", "", *_counted(counter, 12), ""]
    timed = [run for run in runs if run.get("tools")]
    if timed:
        browser: Counter[str] = Counter()
        for run in timed:
            for name, (_, seconds) in run["tools"].items():
                browser[name] += seconds
        whole = sum(run.get("seconds") or 0 for run in timed)
        parts = [("AI", sum(run.get("model_seconds") or 0 for run in timed)), ("waiting for the AI service", sum(run.get("waited_seconds") or 0 for run in timed)), *browser.most_common(6)]
        out += ["## Where the time went", "", f"{whole / 60 / len(timed):.1f} minutes a form: " + ", ".join(f"{name} {100 * seconds / (whole or 1):.0f}%" for name, seconds in parts if seconds), ""]
    out.append("Read one run with `aihawk --run ID` (or `last`, or `last-failed`); its folder has every event and the page where it stopped.")
    return "\n".join(out)


def write_diagnosis(data_dir: Path, days: int = 14) -> str:
    """The diagnosis, kept in `data/diagnosis.md` too."""
    text = diagnosis(data_dir, days)
    with suppress(OSError):
        (data_dir / REPORT).write_text(text + "\n", encoding="utf-8")
    return text


def timeline(data_dir: Path, wanted: str) -> str:
    """One run as a person reads it: its summary, then a line for each event, but for the readings the code makes of the page
    all the time, which are in events.jsonl. `wanted` is its id, the start or a part of it,
    `last` or `last-failed`."""
    every = summaries(data_dir)
    if wanted == "last":
        found = every[:1]
    elif wanted == "last-failed":
        found = [run for run in every if run.get("status") not in ("submitted", RUNNING)][:1]
    else:
        found = [run for run in every if wanted and wanted.lower() in str(run.get("id"))]
    if not found:
        return f"No run logged as {wanted!r} in {data_dir / FOLDER}."
    if len(found) > 1:
        return "Several runs match:\n" + "\n".join(f"  {run['id']}  {run.get('status')} {run.get('cause') or ''}".rstrip() for run in found[:30])
    run = found[0]
    folder = data_dir / FOLDER / str(run["id"])
    out = [
        f"{run.get('company')}: {run.get('title')}, {run.get('status')}{', ' + str(run['cause']) if run.get('cause') else ''}",
        f"{run.get('url')}", f"{folder}", "",
    ]
    try:
        lines = (folder / EVENTS).read_text(encoding="utf-8").splitlines()
    except OSError:
        return "\n".join([*out, "Only its summary is left (it is an old run):", json.dumps(run, ensure_ascii=False, indent=1)])
    for line in lines:
        with suppress(ValueError):
            item = json.loads(line)
            if not item.get("by_code") or item.get("failed"):
                out.append(_told(item))
    return "\n".join(out)


def _told(item: dict[str, Any]) -> str:
    """One event in one line."""
    kind = item.pop("event", "")
    head = f"[{item.pop('t', 0):7.1f}s{' turn ' + str(turn) if (turn := item.pop('turn', 0)) else ''}] "
    if kind == "call":
        said = " ".join(str(item.get("answer") or "").split())
        failed = "ERROR " if item.get("failed") else ""
        return f"{head}{item.get('name')} {json.dumps(item.get('arguments'), ensure_ascii=False)[:200]} -> {failed}{said[: 500 if failed else 160]} ({item.get('seconds')}s)"
    if kind == "model":
        calls = ", ".join(str(call.get("name")) for call in item.get("calls") or [])
        said = " ".join(str(item.get("said") or "").split())[:300]
        return f"{head}AI ({item.get('purpose')}) {item.get('seconds')}s, {item.get('tokens_in'):,} in, {item.get('tokens_out'):,} out: {said}{' | ' if said and calls else ''}{calls}"
    if kind == "fields":
        return f"{head}fields at {item.get('when')}: {len(item.get('fields') or [])}, required and empty: {', '.join(item.get('required_empty') or []) or 'none'}{'; the page says: ' + item['invalid'] if item.get('invalid') else ''}"
    if kind == "problem":
        return f"{head}PROBLEM in {item.get('where')}:\n{item.get('traceback')}"
    if kind == "note":
        return f"{head}{item.get('line')}"
    return f"{head}{kind}: {json.dumps(item, ensure_ascii=False)[:600]}"
