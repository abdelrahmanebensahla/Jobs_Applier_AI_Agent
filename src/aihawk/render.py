"""A resume as a PDF: the resume's parts in a LaTeX template, typeset by tectonic, always on exactly one page.

The template uses \\VAR{} for a value, \\BLOCK{} and lines that start with %% for the logic, and %# for a comment, so that it
stays readable as LaTeX. Every value is escaped on its way into the template, whoever wrote it: a resume's text, the model's
included, can never run a LaTeX command.

A resume that goes with an application is one page with nothing past its margins. Each PDF is checked after it is typeset: its
page count, and whether any line ran past the right margin. One that does not fit is typeset again tighter, through LAYOUTS
(smaller type, narrower margins, less space between parts, within sane limits), and then, at the tightest, with the least
relevant lines left out (see `cut`) until it fits. One that cannot fit even then is refused, never sent."""

from __future__ import annotations

import copy
import math
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import jinja2
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from aihawk.config import ConfigError
from aihawk.text import plain_everywhere

TEMPLATE_FILE = "resume.tex"
TECTONIC_PAGE = "https://tectonic-typesetting.github.io/en-US/install.html"
# The first run fetches the LaTeX packages the template uses, once; the next ones take seconds.
TIMEOUT = 300

_SPECIAL = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    # An \item followed by [ would read it as the item's label.
    "[": "{[}",
    "]": "{]}",
}
_SPECIALS = re.compile("|".join(re.escape(char) for char in _SPECIAL))
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# A place where a long word may break, marked before escaping and written as \allowbreak after it.
_BREAK = ""
_LONG_WORD = re.compile(r"\S{24,}")
_BREAK_AFTER = re.compile(r"([/._@?=&-])(?=\S)")
_UNBROKEN_RUN = re.compile(r"[^\s]{20}(?=[^\s])")


def _breakable(word: str) -> str:
    """A long word (a link, a path) with places it may break, so that it wraps instead of running past the margin."""
    word = _BREAK_AFTER.sub(lambda match: match.group(1) + _BREAK, word.group())
    return _UNBROKEN_RUN.sub(lambda match: match.group() + _BREAK, word)


class Address(str):
    """A link's address, written as it is: made only from text that has no LaTeX special character (see contact_items)."""


def escape(value: Any) -> str:
    """Any value as LaTeX text: each special character written as itself, control characters dropped, lines joined, and long
    words given places to break. An Address is written as it is."""
    if isinstance(value, Address) and _URL_SAFE.match(value):
        return str(value)
    text = "" if value is None else str(value)
    text = _CONTROL.sub("", text).replace(_BREAK, "").replace("\r", " ").replace("\n", " ")
    text = _LONG_WORD.sub(_breakable, text)
    return _SPECIALS.sub(lambda match: _SPECIAL[match.group()], text).replace(_BREAK, r"\allowbreak{}")


def environment() -> jinja2.Environment:
    return jinja2.Environment(
        block_start_string=r"\BLOCK{",
        block_end_string="}",
        variable_start_string=r"\VAR{",
        variable_end_string="}",
        comment_start_string=r"\#{",
        comment_end_string="}",
        line_statement_prefix="%%",
        line_comment_prefix="%#",
        trim_blocks=True,
        autoescape=False,
        undefined=jinja2.StrictUndefined,
        finalize=escape,
    )


def template_text(workspace: Path) -> str:
    """The person's own resume.tex beside the settings, else the plain one that comes with AIHawk."""
    own = workspace / TEMPLATE_FILE
    if own.is_file():
        return own.read_text(encoding="utf-8-sig")
    return resources.files("aihawk").joinpath("templates", TEMPLATE_FILE).read_text(encoding="utf-8")


# The layout.


@dataclass(frozen=True)
class Layout:
    """How tight a resume is set: the body type in points, the margins in inches, and the space between parts, 1 the roomiest."""

    size: float
    margin: float
    space: float

    def values(self) -> dict[str, str]:
        """What the template reads, each a number as text."""

        def pt(number: float) -> str:
            return f"{number:.2f}"

        return {
            "size": pt(self.size),
            "lead": pt(self.size * 1.22),
            "name": pt(self.size * 2.1),
            "name_lead": pt(self.size * 2.5),
            "headline": pt(self.size * 1.15),
            "heading": pt(self.size * 1.05),
            "small": pt(self.size * 0.92),
            "margin": f"{self.margin:.2f}",
            "before_heading": pt(9 * self.space + 2),
            "after_heading": pt(3 * self.space + 1),
            "between": pt(5 * self.space + 1),
            "gap": pt(1.2 * self.space),
        }


# Roomiest first. The last is the tightest a resume is set: 10pt type and half-inch margins still read well printed.
LAYOUTS = (
    Layout(11, 0.75, 1.0),
    Layout(10.5, 0.7, 0.85),
    Layout(10.5, 0.6, 0.7),
    Layout(10, 0.55, 0.55),
    Layout(10, 0.5, 0.4),
)


# The resume, tidied for the page.

_LABELLED = re.compile(r"^\s*([^:,]{1,32}):\s*(.+)$")
_URL_SAFE = re.compile(r"^[A-Za-z0-9:/.?=@+-]+$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _texts(values: Any) -> list[str]:
    seen: dict[str, None] = {}
    for value in values or []:
        text = _text(value)
        if text and text.lower() not in {key.lower() for key in seen}:
            seen[text] = None
    return list(seen)


def _entries(entries: Any, keys: tuple[str, ...], lists: str) -> list[dict[str, Any]]:
    """Each entry once: one that repeats another (the same title, company and dates) adds its lines to it."""
    kept: dict[tuple[str, ...], dict[str, Any]] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        clean = {key: _text(value) for key, value in entry.items() if key != lists}
        clean[lists] = _texts(entry.get(lists))
        key = tuple(clean.get(name, "").lower() for name in keys)
        if not any(key):
            continue
        if key in kept:
            kept[key][lists] = _texts(kept[key][lists] + clean[lists])
        else:
            kept[key] = clean
    return list(kept.values())


def _stack(bullet: str) -> bool:
    """Whether a project's line only lists what it was built with: 'Next.js, TypeScript, Stripe, Vercel'."""
    parts = [part.strip() for part in bullet.split(",")]
    return len(parts) >= 3 and not bullet.rstrip().endswith(".") and all(0 < len(part.split()) <= 3 for part in parts)


def tidy(resume: dict[str, Any]) -> dict[str, Any]:
    """The resume as the page shows it: no em or en dash, no blank or repeated line, each job and school once, and a project's
    list of tools taken out of its bullets."""
    resume = plain_everywhere(copy.deepcopy(resume))
    contact = resume.get("contact") or {}
    projects = []
    for project in _entries(resume.get("projects"), ("name",), "bullets"):
        bullets = project["bullets"]
        stack = project.get("stack", "")
        if not stack and bullets and _stack(bullets[0]):
            stack, bullets = bullets[0], bullets[1:]
        projects.append({**project, "stack": stack, "bullets": bullets})
    return {
        **resume,
        "name": _text(resume.get("name")),
        "headline": _text(resume.get("headline")).rstrip("."),
        "contact": {
            "email": _text(contact.get("email")),
            "phone": _text(contact.get("phone")),
            "location": _text(contact.get("location")),
            "links": _texts(contact.get("links")),
        },
        "summary": _text(resume.get("summary")),
        "skills": _texts(resume.get("skills")),
        "experience": _entries(resume.get("experience"), ("title", "company", "dates"), "bullets"),
        "projects": projects,
        "education": _entries(resume.get("education"), ("degree", "school", "dates"), "details"),
        "other": [part for part in _entries(resume.get("other"), ("heading",), "items") if part["items"]],
    }


def skill_groups(skills: list[str]) -> list[dict[str, Any]]:
    """The skills in lines: 'Languages: Python' starts a line called Languages, and the skills after it join it until the next
    label. Skills with no label at all make one line with no label."""
    groups: list[dict[str, Any]] = []
    for skill in skills:
        labelled = _LABELLED.match(skill)
        if labelled:
            groups.append({"label": labelled.group(1).strip(), "items": [labelled.group(2).strip()]})
        elif groups:
            groups[-1]["items"].append(skill)
        else:
            groups.append({"label": "", "items": [skill]})
    return groups


def contact_items(contact: dict[str, Any]) -> list[dict[str, str]]:
    """Each contact detail, and where it links to: the email and the links are clickable when their address is plain."""
    items = []
    email = contact.get("email", "")
    if email:
        items.append({"text": email, "url": Address(f"mailto:{email}") if _EMAIL.match(email) and _URL_SAFE.match(email) else ""})
    items += [{"text": text, "url": ""} for text in (contact.get("phone", ""), contact.get("location", "")) if text]
    for link in contact.get("links", []):
        url = link if re.match(r"^[a-z]+://", link) else f"https://{link}"
        items.append({"text": re.sub(r"^https?://(www\.)?", "", link).rstrip("/"), "url": Address(url) if _URL_SAFE.match(url) else ""})
    return items


def latex(resume: dict[str, Any], template: str, layout: Layout = LAYOUTS[0]) -> str:
    """The resume's LaTeX source, set at `layout`."""
    resume = tidy(resume)
    contact = resume["contact"]
    values = {
        "name": resume["name"],
        "headline": resume["headline"],
        "contact": contact,
        "contact_items": contact_items(contact),
        "contact_line": " · ".join(filter(None, [contact["email"], contact["phone"], contact["location"], *contact["links"]])),
        "summary": resume["summary"],
        "skills": resume["skills"],
        "skill_groups": skill_groups(resume["skills"]),
        "experience": resume["experience"],
        "projects": resume["projects"],
        "education": resume["education"],
        "other": resume["other"],
        "layout": layout.values(),
    }
    try:
        return environment().from_string(template).render(**values)
    except jinja2.TemplateError as error:
        raise ConfigError(f"The resume template could not be used: {error}. Fix {TEMPLATE_FILE}, or delete it to use the plain one.") from error


# Leaving lines out.


def _bullets(resume: dict[str, Any]) -> list[tuple[str, int, str]]:
    """Each list of lines that may be shortened: its part, the entry's place, and the key of its lines."""
    return [(part, index, key) for part, key in (("projects", "bullets"), ("experience", "bullets")) for index in range(len(resume[part]))]


def cut(resume: dict[str, Any]) -> str | None:
    """Leaves out the least relevant line still on the resume, and says what it was; None when nothing more can go.

    The tailoring puts what matters most to the posting first, so a line goes from the end of its list. In order: a line from the
    longest list of bullets past three (a project's before a job's, a later entry's before an earlier one's), then past two, the
    last project, a school's last detail, the last item of the longest other part, a job's bullets down to one (the latest job
    keeps two), the summary's last sentence, skills past twelve, and last the older jobs' only bullets. Jobs and schools stay."""
    for floor in (3, 2):
        longest = max(
            (
                (len(resume[part][index][key]), part == "projects", index, part, key)
                for part, index, key in _bullets(resume)
                if len(resume[part][index][key]) > floor
            ),
            default=None,
        )
        if longest:
            _, _, index, part, key = longest
            line = resume[part][index][key].pop()
            return f"a bullet: {line}"
    if resume["projects"]:
        return f"the project {resume['projects'].pop()['name']}"
    for school in reversed(resume["education"]):
        if school["details"]:
            return f"a detail: {school['details'].pop()}"
    if resume["other"]:
        part = max(reversed(resume["other"]), key=lambda part: len(part["items"]))
        item = part["items"].pop()
        if not part["items"]:
            resume["other"].remove(part)
        return f"{part['heading']}: {item}"
    for index in reversed(range(len(resume["experience"]))):
        if len(resume["experience"][index]["bullets"]) > (2 if index == 0 else 1):
            return f"a bullet: {resume['experience'][index]['bullets'].pop()}"
    if resume["summary"]:
        sentences = re.split(r"(?<=[.!?])\s+", resume["summary"])
        resume["summary"] = " ".join(sentences[:-1])
        return f"the summary's sentence: {sentences[-1]}"
    if len(resume["skills"]) > 12:
        return f"the skill {resume['skills'].pop()}"
    for job in reversed(resume["experience"][1:]):
        if job["bullets"]:
            return f"a bullet: {job['bullets'].pop()}"
    return None


# Typesetting, and the check.

_MEASURE = (
    "\\par\\message{AIHAWK-FIT used=\\the\\pagetotal\\space goal=\\the\\pagegoal\\space lead=\\the\\baselineskip"
    "\\space width=\\the\\linewidth\\space size=\\the\\fontdimen6\\font}"
)
_MEASURED = re.compile(r"AIHAWK-FIT used=([\d.]+)pt goal=([\d.]+)pt lead=([\d.]+)pt width=([\d.]+)pt size=([\d.]+)pt")
_OVERFULL = re.compile(r"Overfull \\hbox \(([\d.]+)pt too wide\)")
# A line past the margin by less than this is not seen on the page.
OVERFLOW_PT = 1.0


@dataclass(frozen=True)
class Check:
    """What one typesetting made: its pages, how far its widest line ran past the margin, and how full its last page is."""

    pages: int
    overflow: float = 0.0
    used: float = 0.0
    goal: float = 0.0
    lead: float = 0.0
    width: float = 0.0
    size: float = 0.0

    @property
    def fits(self) -> bool:
        return self.pages == 1 and self.overflow < OVERFLOW_PT


@dataclass(frozen=True)
class Rendered:
    """A resume typeset to one page: the PDF, the resume as it is on the page, the layout it fit at, and what was left out."""

    pdf: Path
    resume: dict[str, Any]
    layout: Layout
    left_out: tuple[str, ...] = field(default_factory=tuple)


def tectonic() -> str:
    found = shutil.which("tectonic")
    if not found:
        raise ConfigError(f"Making the PDF needs tectonic, a small LaTeX program. Install it ({TECTONIC_PAGE}), then try again.")
    return found


def measured(source: str) -> str:
    """The source with a line that writes how full its last page is into the log, just before it ends."""
    end = source.rfind("\\end{document}")
    return source if end < 0 else source[:end] + _MEASURE + "\n" + source[end:]


def page_count(pdf: Path) -> int:
    try:
        return len(PdfReader(pdf).pages)
    except (PyPdfError, OSError, ValueError) as error:
        raise ConfigError(f"The PDF that was made could not be read: {error}.") from error


def check(pdf: Path) -> Check:
    """The PDF's page count, and from its log how far any line ran past the margin and how full its last page is."""
    log = pdf.with_suffix(".log")
    said = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    overflow = max((float(amount) for amount in _OVERFULL.findall(said)), default=0.0)
    # TeX breaks its log's lines at 79 characters, the measure's included.
    found = _MEASURED.findall(said.replace("\n", ""))
    numbers = [float(number) for number in found[-1]] if found else [0.0] * 5
    return Check(page_count(pdf), overflow, *numbers)


def typeset(source: str, folder: Path, name: str) -> Path:
    """`source` typeset into `folder`/`name`.pdf, beside its .tex and its log. What tectonic said is raised when it makes no PDF."""
    folder.mkdir(parents=True, exist_ok=True)
    tex = folder / f"{name}.tex"
    tex.write_text(source, encoding="utf-8")
    pdf = tex.with_suffix(".pdf")
    pdf.unlink(missing_ok=True)
    try:
        done = subprocess.run(
            [tectonic(), "--chatter", "minimal", "--keep-logs", "--outdir", str(folder), str(tex)],
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ConfigError("Making the PDF took too long. Check your internet connection: the first one fetches the LaTeX packages.") from error
    if done.returncode != 0 or not pdf.is_file():
        said = (done.stderr or done.stdout).strip().splitlines()
        said = [line for line in said if "Fontconfig" not in line]
        raise ConfigError("The PDF could not be made: " + (" ".join(said[-3:]) if said else f"tectonic ended with {done.returncode}") + ".")
    return pdf


def _lines_over(made: Check) -> int:
    """About how many lines the page is over by."""
    if not made.lead or not made.goal:
        return 1
    over = (made.pages - 2) * made.goal + min(made.used, made.goal) if made.pages > 1 else 0.0
    return max(1, math.ceil(over / made.lead) + 1)


def _lines_of(text: str, made: Check) -> int:
    """About how many lines `text` takes."""
    if not text:
        return 0
    if not made.width or not made.size:
        return 1
    # An average letter is about half the type's size wide; a bit more, so that a cut is never thought to free more than it does.
    per_line = made.width / (made.size * 0.55)
    return max(1, math.ceil(len(text) / per_line))


def _lines(resume: dict[str, Any], made: Check) -> int:
    """About how many lines the resume takes on the page."""
    count = _lines_of(resume["summary"], made) + len(skill_groups(resume["skills"])) + 3 * len(resume["other"])
    for part, key, head in (("experience", "bullets", 2), ("projects", "bullets", 2), ("education", "details", 2)):
        for entry in resume[part]:
            count += head + sum(_lines_of(line, made) for line in entry[key])
    count += sum(_lines_of(", ".join(part["items"]), made) for part in resume["other"])
    return count


def fit(resume: dict[str, Any], folder: Path, name: str, template: str, layouts: tuple[Layout, ...] = LAYOUTS) -> Rendered:
    """The resume typeset on exactly one page with nothing past its margins: at the roomiest layout it fits, else at the tightest
    with the least relevant lines left out. ConfigError when even that cannot fit."""
    resume = tidy(resume)
    # A template of the person's own that sets its own layout gets nothing from the layouts: only lines are left out.
    if "layout" not in template:
        layouts = layouts[:1]
    made = Check(0)
    at = 0
    while at < len(layouts):
        pdf = typeset(measured(latex(resume, template, layouts[at])), folder, name)
        made = check(pdf)
        if made.fits:
            return Rendered(pdf, resume, layouts[at])
        # Three pages or more will not come to one by layout alone: straight to the tightest.
        at = len(layouts) - 1 if made.pages >= 3 and at < len(layouts) - 1 else at + 1
    left_out: list[str] = []
    # The resume before each line left out, so that lines can come back when the page turns out to have room for them.
    before: list[dict[str, Any]] = []
    while not made.fits:
        if made.pages == 1:
            # On one page, but a line runs past the margin at every layout: leaving lines out would not wrap it.
            raise ConfigError(
                f"A line of your resume runs past the page's margin ({made.overflow:.0f}pt), whatever its size. Check "
                f"{TEMPLATE_FILE} if you use your own, or shorten the longest word or link in your CV."
            )
        # About as many lines as the page is over by go, then it is typeset again.
        need, start, cuts = _lines_over(made), _lines(resume, made), len(left_out)
        while start - _lines(resume, made) < need:
            before.append(copy.deepcopy(resume))
            gone = cut(resume)
            if gone is None:
                before.pop()
                break
            left_out.append(gone)
        if len(left_out) == cuts:
            raise ConfigError(
                "Your resume could not fit on one page, even set tight with the least relevant lines left out. Shorten "
                f"your CV (fewer jobs or shorter bullets), or put a {TEMPLATE_FILE} of your own beside your settings."
            )
        pdf = typeset(measured(latex(resume, template, layouts[-1])), folder, name)
        made = check(pdf)
    # What was left out is a guess from line counts: once, as many of the last lines out as the room left seems to hold come back.
    room = math.floor((made.goal - made.used) / made.lead) - 1 if made.lead and made.goal else 0
    back = next((at for at in range(len(before)) if _lines(before[at], made) - _lines(resume, made) <= room), len(before))
    if back < len(before):
        pdf = typeset(measured(latex(before[back], template, layouts[-1])), folder, name)
        if check(pdf).fits:
            resume, left_out = before[back], left_out[:back]
        else:
            # It did not: the one that fit, again.
            pdf = typeset(measured(latex(resume, template, layouts[-1])), folder, name)
    return Rendered(pdf, resume, layouts[-1], tuple(left_out))


def render_pdf(resume: dict[str, Any], folder: Path, name: str, template: str) -> Path:
    """The resume typeset on one page into `folder`/`name`.pdf, beside its .tex (see `fit`)."""
    return fit(resume, folder, name, template).pdf
