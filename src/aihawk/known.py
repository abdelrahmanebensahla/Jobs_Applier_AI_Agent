"""Form fields answered without a model: the standard ones from the person's answers and CV, the rest from answers given before.

A form's fields are read by code (quickfill.py). Before the model is asked anything, each field is matched here:

- Standard fields (name, email, phone, links, location, current company, work authorization, sponsorship, the voluntary
  self-identification questions, how they heard of the job, the CV upload, a required consent box) are answered by rule from
  the answers and the CV. A question that rests on a condition ("given that we sponsor your visa...") is never matched: it
  goes to the model, which answers it from the rules.
- Any other question the model answered on a form that was then sent is kept (store.learned) and reused when the same or a
  near-identical question comes again. A question written for one company ("why do you want to work at Acme?") is never
  reused as it was: the earlier answers go to the model beside the field, as a draft to rewrite for this company.

The model is called only when a required field is left that neither matched.
"""

from __future__ import annotations

import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher
from typing import Any, Protocol

# How close two questions' words must be for an earlier answer to be reused as it is.
SAME_QUESTION = 0.9
# The most earlier answers shown to the model beside one field, as drafts.
MOST_DRAFTS = 2

# A question that rests on a condition: never answered by rule, never reused.
CONDITIONAL = re.compile(r"\b(given|assuming|suppose|supposing|if (we|the company|you were|offered)|since we|would you still|in the event)\b")
# A question written for one company or role: its earlier answers are drafts, never reused as they were.
TAILORED = re.compile(
    r"\bwhy\b.*\b(us|here|join|this (role|position|job|company|team|opportunity)|interest|want to work|apply|applying)\b"
    r"|\bwhat (excites|interests|draws|attracts|motivates) you\b|\bcover letter\b|\binterest(ed)? in (this|the|our)\b"
    r"|\b(our|this) (company|mission|product|team|role)\b"
)
# A question whose answer goes stale or changes with the role: never kept.
PERISHABLE = re.compile(r"\b(salary|compensation|pay|rate|wage|start date|available|availability|notice|date|when can you|today)\b")
LOOKS_LIKE_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")

DECLINE = re.compile(r"decline|prefer not|(not|n['’]t) (wish|want)|not to (say|answer|disclose|self|identify)|choose not|rather not|not disclose")
# Words that do not change what a question asks: two questions that differ only in these are the same question.
FILLER = frozenset(
    ["a", "an", "the", "of", "in", "on", "at", "to", "for", "per", "with", "and", "or", "your", "you", "do", "does", "did", "have", "has", "are", "is", "be", "please", "our", "we", "us", "this", "that", "what", "how", "many", "much", "which", "any", "currently", "current"]
)

# Where a work authorization question may ask about, and the words the answers may use for it.
PLACES = {
    "united states": ("united states", "usa", "u.s.", "us ", " us", "america"),
    "canada": ("canada",),
    "united kingdom": ("united kingdom", "uk", "u.k.", "britain", "england"),
    "european union": ("european union", " eu", "eu ", "europe"),
    "australia": ("australia",),
    "germany": ("germany",),
    "france": ("france",),
    "india": ("india",),
}
PLACE_IN_QUESTION = {
    "united states": re.compile(r"\b(united states|u\.?s\.?a?|america)\b"),
    "canada": re.compile(r"\bcanada\b"),
    "united kingdom": re.compile(r"\b(united kingdom|u\.?k\.?|britain|england)\b"),
    "european union": re.compile(r"\b(european union|eu|europe)\b"),
    "australia": re.compile(r"\baustralia\b"),
    "germany": re.compile(r"\bgermany\b"),
    "france": re.compile(r"\bfrance\b"),
    "india": re.compile(r"\bindia\b"),
}

LISTS = ("select", "radio", "choice", "checkboxes")


class Memory(Protocol):
    """Where answers given before are kept: read when a form is filled, written once its answers are made."""

    def learned(self) -> list[Learned]: ...

    def learn(self, job_id: str, answers: list[Learned]) -> None: ...

    def forget_pending(self, job_id: str) -> None: ...


@dataclass(frozen=True)
class Learned:
    """One question and the answer it got: for which company, and whether it was written for that company alone."""

    question: str
    answer: str
    kind: str = "text"
    company: str = ""
    tailored: bool = False


# The memory of the application running in this task, set by the session; None where nothing is kept (tests, a trial).
MEMORY: ContextVar[Memory | None] = ContextVar("MEMORY", default=None)


def answers_from(text: str) -> dict[str, str]:
    """The answers as the brief gives them, one "name: value" a line, back into a mapping."""
    pairs = (line.split(":", 1) for line in text.splitlines() if ":" in line)
    return {name.strip(): value.strip() for name, value in pairs if name.strip() and value.strip()}


def words(text: str) -> str:
    """A label as compared: lower case, letters and digits, one space between words."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold().replace("’", "'").replace("'", "")).split())


def pick(options: list[Any], value: str) -> str | None:
    """The one option `value` names: the same words, else the one whose first word is it ("Yes, I am"), else the one that
    starts with or holds it. None when no option or more than one fits."""
    labels = [str(option["label"] if isinstance(option, dict) else option) for option in options]
    wanted = words(value)
    if not wanted:
        return None
    tests = (
        lambda text: text == wanted,
        lambda text: text.split(" ", 1)[0] == wanted,
        lambda text: text.startswith(wanted + " "),
        lambda text: wanted in text,
    )
    for test in tests:
        found = [label for label in labels if test(words(label))]
        if len(found) == 1:
            return found[0]
    return None


def _decline(options: list[Any]) -> str | None:
    labels = [str(option["label"] if isinstance(option, dict) else option) for option in options]
    found = [label for label in labels if DECLINE.search(label.casefold())]
    return found[0] if len(found) == 1 else None


def name_from_cv(cv_text: str) -> str:
    """The person's name, when the CV's first line is one: two to four words of letters, nothing else."""
    for line in cv_text.splitlines():
        line = line.strip().lstrip("#").strip().strip("*").strip()
        if not line:
            continue
        parts = line.split()
        if 2 <= len(parts) <= 4 and all(re.fullmatch(r"[^\W\d_](?:[^\W\d_]|['.\-])*", part) for part in parts):
            return line
        return ""
    return ""


def names(answers: dict[str, str], cv_text: str) -> tuple[str, str, str]:
    """The person's full, first and last name, from the answers and else the CV's first line; empty where neither says."""

    def answer(*keys: str) -> str:
        return next((value for key in keys if (value := answers.get(key, "").strip())), "")

    full = answer("full_name", "name", "legal_name") or name_from_cv(cv_text)
    parts = full.split()
    first = answer("first_name") or (parts[0] if parts else "")
    last = answer("last_name") or (parts[-1] if len(parts) > 1 else "")
    return full or (f"{first} {last}" if first and last else ""), first, last


def _github(text: str) -> str:
    found = re.search(r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9-]+", text)
    return found.group(0) if found else ""


@dataclass
class Known:
    """What code may answer on one form: the answers, the CV, the job, and answers given on earlier forms."""

    answers: dict[str, str]
    cv_text: str = ""
    company: str = ""
    title: str = ""
    job_id: str = ""
    memory: Memory | None = None
    _learned: list[Learned] | None = field(default=None, repr=False)

    # The answers under the names the profile and the person use.
    def _answer(self, *names: str) -> str:
        for name in names:
            if value := self.answers.get(name, "").strip():
                return value
        return ""

    def _name(self) -> tuple[str, str, str]:
        return names(self.answers, self.cv_text)

    def _from_cv(self, what: str) -> str:
        """An email, a LinkedIn or GitHub address or a phone number the CV states, where the answers have none."""
        patterns = {
            "email": r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
            "linkedin": r"(?:https?://)?(?:[a-z]{2,3}\.)?linkedin\.com/in/[\w%-]+/?",
            "phone": r"\+?\(?\d[\d\s().-]{8,}\d",
        }
        for found in re.finditer(patterns[what], self.cv_text, re.IGNORECASE):
            text = found.group(0).strip()
            if what != "phone" or len(re.sub(r"\D", "", text)) >= 10 and not re.search(r"\d{4}\s*-\s*\d{4}", text):
                return text
        return ""

    def label(self, item: dict[str, Any]) -> str:
        return words(str(item.get("label") or ""))

    def standard(self, item: dict[str, Any]) -> str | None:
        """The field's answer by rule, as it is filled (an option's own words for a list), or None when no rule settles it."""
        kind, label = item["kind"], self.label(item)
        if not label or CONDITIONAL.search(label):
            return None
        options = [option["label"] if isinstance(option, dict) else option for option in item.get("options") or []]
        listed = kind in LISTS and bool(options)

        def answer(value: str) -> str | None:
            if not value:
                return None
            if kind == "checkboxes" or (kind in ("select", "radio") and not options):
                return pick(options, value) if options else None
            return pick(options, value) if listed else value

        if kind == "file":
            return "resume" if re.search(r"\b(resume|cv|curriculum)\b", label) else None
        if kind == "checkbox":
            agreed = re.search(r"\b(agree|consent|acknowledge|certify|confirm|accept|privacy|terms|read and understood)\b", label)
            return "yes" if item.get("required") and agreed else None
        # The voluntary self-identification questions: the person's own answer, else the option that declines.
        for names, pattern in (
            (("gender",), r"\b(gender|sex)\b(?! offender)"),
            (("sexual_orientation",), r"\bsexual orientation\b"),
            (("transgender",), r"\btransgender\b"),
            (("ethnicity", "race"), r"\b(race|ethnicity|ethnic|hispanic|latino|latinx)\b"),
            (("veteran", "veteran_status"), r"\bveteran\b"),
            (("disability", "disability_status"), r"\bdisabilit(y|ies)\b"),
        ):
            if re.search(pattern, label):
                if own := self._answer(*names):
                    return answer(own)
                if listed:
                    return _decline(options)
                return "Prefer not to say" if kind in ("text", "textarea") else None
        if found := self._work_rights(label, answer):
            return found
        if re.search(r"\bsponsor", label) or re.search(r"\b(authori[sz]ed|eligible|permitted|legally able|right) to work\b", label):
            return None
        if re.search(r"\b(how|where) did you (hear|find|learn)|\bsource\b|\breferr(al|ed) source\b", label):
            if own := self._answer("how_heard", "source", "how_did_you_hear"):
                return answer(own)
            if listed:
                return next((found for wanted in ("company website", "careers page", "career site", "careers site", "company careers", "website") if (found := pick(options, wanted))), None)
            return "Company careers site" if kind in ("text", "textarea") else None
        if kind == "date":
            # The date a self-identification form is signed on: today's.
            return date.today().strftime("%m/%d/%Y") if re.fullmatch(r"(todays )?date|date signed|signed on|(signature )?date of signature|signature date", label) else None
        if re.search(r"\b(phone|device) type\b|\bphone device\b", label) and listed:
            return next((found for wanted in ("mobile", "cell") if (found := pick(options, wanted))), None)
        if kind not in ("text", "textarea", "choice", "select", "radio"):
            return None
        full, first, last = self._name()
        if re.search(r"\b(company|school|university|employer|reference|manager|referr|emergency|recruiter|parent|spouse|user ?name)\b", label):
            if re.search(r"\b(current|most recent|present) (company|employer)\b", label) or label in ("company", "current company"):
                return answer(self._answer("current_company"))
            return None
        if re.fullmatch(r"(legal |your |preferred |preferred first )?first name|given name|first|preferred name|nickname", label):
            return answer(self._answer("preferred_name") or first) if "prefer" in label or "nick" in label else answer(first)
        if re.fullmatch(r"(legal |your )?last name|surname|family name|last", label):
            return answer(last)
        if re.fullmatch(r"(your |full |legal |full legal |candidate )?name|full name.*|name first and last", label):
            return answer(full)
        if "email" in label:
            return answer(self._answer("email") or self._from_cv("email"))
        if re.search(r"\b(phone|mobile|telephone|cell)\b", label) and not re.search(r"\b(type|country|code|extension|ext)\b", label):
            return answer(self._answer("phone") or self._from_cv("phone"))
        if "linkedin" in label:
            return answer(self._answer("linkedin") or self._from_cv("linkedin"))
        if "github" in label:
            return answer(self._answer("github") or _github(self._answer("website")) or _github(self.cv_text))
        if re.search(r"\b(website|portfolio|personal site|personal url|blog)\b", label):
            return answer(self._answer("website", "portfolio"))
        if re.fullmatch(r"(current |your )?(location|city|city and state|city state)|where are you (currently )?(located|based)|current location.*|location city", label):
            return answer(self._answer("location", "city"))
        if re.fullmatch(r"(desired |expected )?(salary|compensation)( expectations?)?|salary expectations?|desired pay", label):
            return answer(self._answer("salary", "salary_expectation", "desired_salary"))
        return None

    def _work_rights(self, label: str, answer: Any) -> str | None:
        """A plain question about the right to work or sponsorship, answered from needs_sponsorship and work_authorization;
        None for one about a place the answers do not name, or when the person has not said."""
        needs = self._answer("needs_sponsorship").casefold()
        where = " " + self._answer("work_authorization").casefold() + " "
        asked = [place for place, pattern in PLACE_IN_QUESTION.items() if pattern.search(label)]
        if asked and not all(any(alias in where for alias in PLACES[place]) for place in asked):
            return None
        if re.search(r"\b(require|need|will you|now or in the future|in the future)\b.*\bsponsor", label) or re.search(r"\bsponsorship\b.*\b(require|need)", label):
            return answer("No") if needs == "no" else answer("Yes") if needs == "yes" else None
        if re.search(r"\b(authori[sz]ed|eligible|permitted|legally able|right) to work\b", label) and needs == "no":
            return answer("Yes")
        return None

    # Answers given before.
    def _memory(self) -> list[Learned]:
        if self._learned is None:
            self._learned = list(self.memory.learned()) if self.memory else []
        return self._learned

    def _key(self, question: str) -> str:
        """A question as compared with earlier ones: the company and the title said the same way whichever they are."""
        text = words(question)
        for name, mark in ((self.company, "the company"), (self.title, "the role")):
            if len(words(name)) >= 3:
                text = text.replace(words(name), mark)
        return text

    def tailored(self, question: str) -> bool:
        text = words(question)
        named = any(len(words(name)) >= 3 and words(name) in text for name in (self.company, self.title))
        return named or bool(TAILORED.search(text))

    @staticmethod
    def _same(one: str, other: str) -> bool:
        """Two questions that ask the same: their words alike, and no word that says what is asked in one and not the other."""
        def content(text: str) -> set[str]:
            return {word.rstrip("s") for word in text.split() if word not in FILLER}

        return content(one) == content(other) and SequenceMatcher(None, one.split(), other.split()).ratio() >= 0.75

    def _like(self, question: str) -> list[tuple[float, Learned]]:
        key = self._key(question)
        scored = []
        for earlier in self._memory():
            other = words(earlier.question)
            for name, mark in ((earlier.company, "the company"),):
                if len(words(name)) >= 3:
                    other = other.replace(words(name), mark)
            scored.append((1.0 if other == key or self._same(other, key) else SequenceMatcher(None, other, key).ratio() * 0.89, earlier))
        return sorted(scored, key=lambda pair: pair[0], reverse=True)

    def recalled(self, item: dict[str, Any]) -> str | None:
        """An earlier answer to the same question, as it is filled here; None for a question written for one company."""
        question = str(item.get("label") or "")
        if not question or item["kind"] in ("file", "checkbox") or self.tailored(question) or CONDITIONAL.search(words(question)):
            return None
        options = [option["label"] if isinstance(option, dict) else option for option in item.get("options") or []]
        for score, earlier in self._like(question):
            if score < SAME_QUESTION:
                break
            if earlier.tailored:
                continue
            if item["kind"] == "checkboxes":
                parts = [pick(options, part.strip()) for part in earlier.answer.split("|")]
                if parts and all(parts):
                    return " | ".join(part for part in parts if part)
                continue
            if options:
                if found := pick(options, earlier.answer):
                    return found
                continue
            if item["kind"] in ("select", "radio"):
                continue
            return earlier.answer
        return None

    def drafts(self, item: dict[str, Any]) -> list[str]:
        """Earlier answers to a question like this one written for another company: for the model to rewrite, never to copy."""
        question = str(item.get("label") or "")
        if not question or item["kind"] not in ("text", "textarea") or not self.tailored(question):
            return []
        return [earlier.answer for score, earlier in self._like(question) if score >= 0.6 and earlier.company != self.company][:MOST_DRAFTS]

    def keeps(self, item: dict[str, Any], value: str) -> Learned | None:
        """What is kept of the model's answer to a field, for later forms; None for one no later form should reuse."""
        question = str(item.get("label") or "").strip()
        label = words(question)
        if not question or not value or item["kind"] in ("file", "checkbox") or len(label) < 4:
            return None
        if CONDITIONAL.search(label) or PERISHABLE.search(label) or LOOKS_LIKE_DATE.search(value):
            return None
        return Learned(question, value, item["kind"], self.company, self.tailored(question))
