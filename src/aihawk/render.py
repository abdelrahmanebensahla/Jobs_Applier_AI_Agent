"""A resume as a PDF: the resume's parts in a LaTeX template, typeset by tectonic.

The template uses \\VAR{} for a value, \\BLOCK{} and lines that start with %% for the logic, and %# for a comment, so that it
stays readable as LaTeX. Every value is escaped on its way into the template, whoever wrote it: a resume's text, the model's
included, can never run a LaTeX command."""

from __future__ import annotations

import re
import shutil
import subprocess
from importlib import resources
from pathlib import Path
from typing import Any

import jinja2

from aihawk.config import ConfigError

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


def escape(value: Any) -> str:
    """Any value as LaTeX text: each special character written as itself, control characters dropped, lines joined."""
    text = "" if value is None else str(value)
    text = _CONTROL.sub("", text).replace("\r", " ").replace("\n", " ")
    return _SPECIALS.sub(lambda match: _SPECIAL[match.group()], text)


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


def latex(resume: dict[str, Any], template: str) -> str:
    """The resume's LaTeX source."""
    contact = resume.get("contact") or {}
    values = {
        "name": resume.get("name", ""),
        "headline": resume.get("headline", ""),
        "contact": contact,
        "contact_line": " · ".join(filter(None, [contact.get("email", ""), contact.get("phone", ""), contact.get("location", ""), *contact.get("links", [])])),
        "summary": resume.get("summary", ""),
        "skills": resume.get("skills", []),
        "experience": resume.get("experience", []),
        "projects": resume.get("projects", []),
        "education": resume.get("education", []),
        "other": resume.get("other", []),
    }
    try:
        return environment().from_string(template).render(**values)
    except jinja2.TemplateError as error:
        raise ConfigError(f"The resume template could not be used: {error}. Fix {TEMPLATE_FILE}, or delete it to use the plain one.") from error


def tectonic() -> str:
    found = shutil.which("tectonic")
    if not found:
        raise ConfigError(f"Making the PDF needs tectonic, a small LaTeX program. Install it ({TECTONIC_PAGE}), then try again.")
    return found


def render_pdf(resume: dict[str, Any], folder: Path, name: str, template: str) -> Path:
    """The resume typeset into `folder`/`name`.pdf, beside its .tex. What tectonic said is raised when it makes no PDF."""
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / f"{name}.tex"
    source.write_text(latex(resume, template), encoding="utf-8")
    pdf = source.with_suffix(".pdf")
    pdf.unlink(missing_ok=True)
    try:
        done = subprocess.run(
            [tectonic(), "--chatter", "minimal", "--outdir", str(folder), str(source)], capture_output=True, text=True, timeout=TIMEOUT, check=False
        )
    except subprocess.TimeoutExpired as error:
        raise ConfigError("Making the PDF took too long. Check your internet connection: the first one fetches the LaTeX packages.") from error
    if done.returncode != 0 or not pdf.is_file():
        said = (done.stderr or done.stdout).strip().splitlines()
        raise ConfigError("The PDF could not be made: " + (" ".join(said[-3:]) if said else f"tectonic ended with {done.returncode}") + ".")
    return pdf
