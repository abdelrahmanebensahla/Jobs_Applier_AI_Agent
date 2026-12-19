"""The person's master profile: every skill, tool, role, project, achievement and school they have, in one file they give once.

A one-page CV leaves things out. The master profile holds the rest, so that a resume tailored to a posting can bring in what
matters for it. It is a fact source like the CV and nothing more: a tailored resume may use what the CV or the master profile
states, never anything else (see tailor.py). It is kept on this computer only, under the data folder beside the CV, never in the
code's folder.

It can be Markdown or plain text (headings and bullets), YAML or JSON (any shape: keys become headings, lists become bullets),
a .docx or a PDF with text. Whatever it was, it is kept as Markdown. For a posting, the items that share most words with it are
chosen by counting words, with no model call, and only those go into the request that tailors the resume."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from aihawk.config import Config, ConfigError
from aihawk.text import plain_dashes

MASTER_FILE = "master-profile.md"
MASTER_NAME_FILE = "master-profile-name.txt"
# The most of the master profile one tailoring request carries, in characters: the most relevant items, up to this.
MASTER_CHARS = 6000
# Keys whose values name an entry of a list in YAML or JSON (a job, a school, a project), joined into its heading.
_NAMING_KEYS = ("title", "role", "position", "name", "degree", "company", "employer", "organization", "school", "institution", "location", "dates", "date", "period", "start", "end")

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^\s*(?:[-*+•·▪◦]|\d{1,2}[.)])\s+")
_TOKEN = re.compile(r"[a-z0-9][a-z0-9+#.]*[a-z0-9+#]|[a-z0-9]")
# Words too common to say whether an item fits a posting.
_COMMON = frozenset(
    ["a", "an", "and", "are", "as", "at", "be", "by", "can", "for", "from", "has", "have", "in", "into", "is", "it", "its", "of", "on", "or", "our", "that", "the", "their", "this", "to", "we", "will", "with", "you", "your", "work", "working", "team", "teams", "role", "roles", "experience", "years", "year", "strong", "ability", "able", "skills", "skill", "including", "include", "across", "within", "using", "use", "used", "about", "other", "more", "new", "all", "any", "who", "what", "when", "where", "how", "etc", "e.g", "i.e", "plus"]
)


@dataclass(frozen=True)
class Item:
    """One fact of the master profile: a bullet or a line, and the headings it is under."""

    section: str
    text: str


def master_path(config: Config) -> Path:
    return config.data_dir / "profile" / MASTER_FILE


def master_text(config: Config) -> str:
    """The master profile as kept, or empty when the person has not given one."""
    path = master_path(config)
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _scalar(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _entry_heading(entry: dict[str, Any]) -> str:
    named = [_scalar(entry[key]) for key in _NAMING_KEYS if key in entry and not isinstance(entry[key], (dict, list)) and _scalar(entry[key])]
    return " · ".join(named)


def _flatten(value: Any, depth: int = 1) -> list[str]:
    """Structured data as Markdown: a mapping's keys become headings, its lists bullets, and an entry of a list that names
    something (a job with a title and a company) a heading of its own."""
    lines: list[str] = []
    level = "#" * min(depth, 6)
    if isinstance(value, dict):
        for key, inner in value.items():
            if isinstance(inner, (dict, list)):
                lines += ["", f"{level} {key}", *_flatten(inner, depth + 1)]
            elif _scalar(inner):
                lines.append(f"- {key}: {_scalar(inner)}")
    elif isinstance(value, list):
        for inner in value:
            if isinstance(inner, dict):
                heading = _entry_heading(inner)
                rest = {key: item for key, item in inner.items() if not (heading and key in _NAMING_KEYS and not isinstance(item, (dict, list)))}
                if heading:
                    lines += ["", f"{level} {heading}"]
                for key, item in rest.items():
                    if isinstance(item, list) and all(not isinstance(each, (dict, list)) for each in item):
                        lines += [f"- {_scalar(each)}" for each in item if _scalar(each)]
                    elif isinstance(item, (dict, list)):
                        lines += ["", f"{'#' * min(depth + 1, 6)} {key}", *_flatten(item, depth + 2)]
                    elif _scalar(item):
                        lines.append(f"- {key}: {_scalar(item)}")
            elif isinstance(inner, list):
                lines += _flatten(inner, depth)
            elif _scalar(inner):
                lines.append(f"- {_scalar(inner)}")
    elif _scalar(value):
        lines.append(_scalar(value))
    return lines


def read_master(path: Path) -> str:
    """The master profile in `path` as Markdown. YAML and JSON are turned into headings and bullets; a PDF, a .docx and text are
    read as the resume is."""
    from aihawk.profile import read_resume

    suffix = path.suffix.lower()
    if suffix in (".yaml", ".yml", ".json"):
        if not path.is_file():
            raise ConfigError(f"There is no file at {path}.")
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
        try:
            data = json.loads(raw) if suffix == ".json" else yaml.safe_load(raw)
        except (ValueError, yaml.YAMLError) as error:
            raise ConfigError(f"{path.name} could not be read: {str(error).splitlines()[0]}") from error
        text = "\n".join(_flatten(data)).strip()
        if not text:
            raise ConfigError(f"{path.name} holds nothing to read.")
    elif suffix in (".pdf", ".docx", ".doc"):
        text = read_resume(path)
    else:
        if not path.is_file():
            raise ConfigError(f"There is no file at {path}.")
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    # Kept as the person would write it: no em dash or en dash.
    return plain_dashes(re.sub(r"\n\s*\n+", "\n\n", text)).strip() + "\n"


def import_master(config: Config, path: Path) -> tuple[Path, list[Item]]:
    """Reads the master profile in `path` and keeps it, in place of any before it; where it is kept and what it holds."""
    text = read_master(path)
    found = items(text)
    if not found:
        raise ConfigError(f"{path.name} has no lines to read as skills or experience.")
    kept = master_path(config)
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(text, encoding="utf-8")
    (kept.parent / MASTER_NAME_FILE).write_text(path.name, encoding="utf-8")
    return kept, found


def items(text: str) -> list[Item]:
    """Each bullet or line of the master profile, under the headings it is in."""
    found: list[Item] = []
    headings: list[tuple[int, str]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        heading = _HEADING.match(line)
        if heading:
            level = len(heading.group(1))
            headings = [*[kept for kept in headings if kept[0] < level], (level, heading.group(2).strip())]
            continue
        body = _BULLET.sub("", line).strip()
        if body:
            found.append(Item(" > ".join(name for _, name in headings), body))
    return found


def _tokens(text: str) -> set[str]:
    return {token.rstrip(".") for token in _TOKEN.findall(text.lower())} - _COMMON


def relevant(text: str, posting: str, keywords: tuple[str, ...] = (), budget: int = MASTER_CHARS) -> str:
    """The items of the master profile that matter most to `posting`, as Markdown under their headings, in the profile's own
    order, at most `budget` characters. A profile that fits whole is given whole. An item scores one for each word it shares
    with the posting, and three for each of `keywords` (what the posting asks for, as the fit named it) that it holds."""
    if len(text) <= budget:
        return text.strip()
    asked = _tokens(posting)
    wanted = [" ".join(keyword.lower().split()) for keyword in keywords if keyword.strip()]
    scored: list[tuple[float, int, Item]] = []
    for number, item in enumerate(items(text)):
        words = _tokens(item.text)
        body = " ".join(item.text.lower().split())
        score = len(words & asked) + 0.5 * len(_tokens(item.section) & asked) + 3 * sum(1 for keyword in wanted if keyword in body)
        if score > 0:
            scored.append((score, number, item))
    chosen: list[tuple[int, Item]] = []
    used = 0
    for _, number, item in sorted(scored, key=lambda each: (-each[0], each[1])):
        size = len(item.text) + 3 + (len(item.section) + 4 if all(kept.section != item.section for _, kept in chosen) else 0)
        if used + size > budget:
            continue
        chosen.append((number, item))
        used += size
    lines: list[str] = []
    section = None
    for _, item in sorted(chosen, key=lambda each: each[0]):
        if item.section != section:
            section = item.section
            lines += ["", f"## {section}"] if section else [""]
        lines.append(f"- {item.text}")
    return "\n".join(lines).strip()
