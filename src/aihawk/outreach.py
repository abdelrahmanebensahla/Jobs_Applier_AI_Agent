"""A short note to the recruiter or hiring manager for each application sent, for the person to send themselves. AIHawk never
sends it: it is kept with the job, shown in the application's details and written to applied.csv, ready to copy."""

from __future__ import annotations

import re

from aihawk.database import Job
from aihawk.llm import Gateway, structured
from aihawk.text import plain_dashes

MAX_SENTENCES = 5
# What the model reads of a posting: the contact, when there is one, is usually at the end, so the end is kept too.
DESCRIPTION_HEAD = 4000
DESCRIPTION_TAIL = 2000
GENERIC = "Hello hiring team,"

OUTREACH_SYSTEM = f"""You write a short note from a job candidate to the recruiter or hiring manager of a job they just applied to.
The candidate sends it themselves, by email or on LinkedIn.

contact: the full name of the recruiter, hiring manager or contact person, only when the posting names one as the person to
contact or the hiring manager. Copy it exactly as the posting writes it. An empty string when the posting names no one: never
guess a name, and never use the company's name.

body: 3 to {MAX_SENTENCES} sentences, plain and specific, no greeting and no sign-off. Say the candidate applied for the role at
the company, give one or two concrete reasons they fit, taken from the CV, and ask for a short conversation. Mention only skills,
tools, employers and results the CV states, in its own terms: never a skill, a number or an experience the CV does not show, even
when the posting asks for it. No em dash and no en dash. No flattery, no buzzwords, no exclamation marks."""

OUTREACH_SCHEMA = {
    "type": "object",
    "properties": {"contact": {"type": "string"}, "body": {"type": "string"}},
    "required": ["contact", "body"],
    "additionalProperties": False,
}

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def _posting(description: str) -> str:
    if len(description) <= DESCRIPTION_HEAD + DESCRIPTION_TAIL:
        return description
    return f"{description[:DESCRIPTION_HEAD]}\n[...]\n{description[-DESCRIPTION_TAIL:]}"


def named(contact: str, description: str) -> str:
    """The contact's name when the posting itself writes it, else empty: a name the model made up is never used to address anyone."""
    contact = " ".join(contact.split()).strip(" ,.;:")
    if not contact or len(contact) > 60 or contact.casefold() not in " ".join(description.split()).casefold():
        return ""
    return contact


def short(body: str) -> str:
    """The body on one paragraph, its dashes plain, and no more than MAX_SENTENCES sentences."""
    body = plain_dashes(" ".join(body.split()))
    sentences = _SENTENCE_END.split(body)
    return " ".join(sentences[:MAX_SENTENCES])


def note_text(contact: str, body: str) -> str:
    """The note as the person copies it: the greeting, by name when there is one, then the body."""
    first = contact.split()[0] if contact else ""
    # "Dr. Rossi" stays whole; "Jane Doe" is Jane.
    greeting = f"Hi {contact if first.endswith('.') else first}," if contact else GENERIC
    return f"{greeting}\n\n{body}"


async def draft(client: Gateway, model: str, cv: str, job: Job) -> tuple[str, str]:
    """The contact's name (empty when the posting names no one) and the note, for this job, from this CV."""
    asked = (
        f"Role: {job.title}\nCompany: {job.company}\nLocation: {job.location}\n\nPosting:\n{_posting(job.description) or '(no description)'}"
        f"\n\nThe candidate's CV:\n{cv}"
    )
    answer = await structured(client, model, OUTREACH_SYSTEM, asked, "outreach_note", OUTREACH_SCHEMA)
    body = short(str(answer.get("body") or ""))
    if not body:
        raise ValueError("the model gave no note")
    contact = named(str(answer.get("contact") or ""), job.description)
    return contact, note_text(contact, body)
