"""aihawk-batch: AIHawk with no screen, for a program that runs it for someone else (one AIHawk folder per person).

Each command prints one JSON object on its last line and exits non-zero on failure. The folder is AIHAWK_HOME or --home;
AIHAWK_LIBRARY lets every folder share one copy of the job database. Nothing here asks a person anything: a form that needs
an answer the CV and the answers do not give ends as missing information (strict_answers, set by `setup`), and is listed
by `blocked` for a person to answer with `answer`."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from pathlib import Path
from typing import Any

import click

from aihawk.config import ConfigError, default_home
from aihawk.store import SUBMITTED

# What `setup` writes, for applying on someone else's behalf: nothing guessed, nothing that needs their mailbox or a
# site account, no review screen (the person approved the jobs beforehand), no window on the screen.
UNATTENDED = {"strict_answers": "on", "walled_sites": "needs_you", "auto_approve": "on", "headless": "on"}


def _session(home: Path | None):
    from aihawk.session import Session

    return Session((home or default_home()).resolve())


def _out(payload: dict[str, Any]) -> None:
    click.echo(json.dumps(payload, ensure_ascii=False))


def _no_key(session) -> None:
    if provider := session.needs_key():
        raise click.ClickException(f"no key for {provider}: set its environment variable")


@click.group()
@click.option("--home", type=click.Path(file_okay=False, path_type=Path), default=None, help="The AIHawk folder (else AIHAWK_HOME, else ~/.aihawk).")
@click.pass_context
def main(ctx: click.Context, home: Path | None) -> None:
    """AIHawk with no screen."""
    ctx.obj = home


@main.command()
@click.option("--resume", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None)
@click.option("--goals", default="", help="What the person is looking for, in their words.")
@click.option("--places", default="", help="Places, comma separated.")
@click.option("--answer", "answers", multiple=True, help="name=value, kept in the person's answers. Repeat it.")
@click.pass_obj
def setup(home: Path | None, resume: Path | None, goals: str, places: str, answers: tuple[str, ...]) -> None:
    """Make or update a person's folder: resume, goals, places, answers, and the unattended settings."""
    session = _session(home)
    try:
        _no_key(session)
        if resume:
            asyncio.run(session.load_resume(resume.resolve()))
        for name, value in UNATTENDED.items():
            session.change_setting(name, value)
        if goals:
            session.change_setting("goals", goals)
        if places:
            session.change_setting("places", places)
        for pair in answers:
            name, sep, value = pair.partition("=")
            if not sep or not name.strip():
                raise click.ClickException(f"--answer takes name=value, not {pair!r}")
            session.store.set_answer(name.strip(), value.strip())
        _out({"ok": True, "home": str(session.workspace), "titles": list(session.config.filters.include)})
    finally:
        session.close()


@main.command()
@click.option("--rounds", default=3, show_default=True, help="Rounds of 100 postings scored.")
@click.pass_obj
def search(home: Path | None, rounds: int) -> None:
    """Bring the job database up to date, find the postings for this person and score the best of them."""
    from aihawk.scoring import NotAnswering

    session = _session(home)
    try:
        _no_key(session)
        if session.needs_resume():
            raise click.ClickException("no resume or titles yet: run setup --resume first")

        async def run() -> tuple[int, int]:
            await session.sync(lambda done, size: None, lambda: None)
            found = await session.find()
            scored = 0
            for _ in range(rounds):
                try:
                    got = await session.read(lambda line: click.echo(line, err=True))
                except NotAnswering:
                    break
                if not got:
                    break
                scored += got
            return found, scored

        found, scored = asyncio.run(run())
        _out({"ok": True, "new": found, "scored": scored})
    finally:
        session.close()


@main.command()
@click.argument("job_ids", nargs=-1, required=True)
@click.option("--tailor/--no-tailor", default=True, help="Tailor the resume to each job first (needs tectonic); a job whose tailoring fails goes with the CV as given.")
@click.pass_obj
def apply(home: Path | None, job_ids: tuple[str, ...], tailor: bool) -> None:
    """Send the applications for these jobs, each once. Prints what came of each."""
    session = _session(home)
    try:
        _no_key(session)
        if not session.config.strict_answers or not session.config.auto_approve:
            raise click.ClickException("this folder is not set up to run unattended: run setup first")
        items, unknown = [], []
        for job_id in dict.fromkeys(job_ids):
            item = session.store.get(job_id)
            if item is None:
                unknown.append(job_id)
            elif item.status not in SUBMITTED:
                items.append(item)

        async def run():
            if tailor:
                for item in items:
                    try:
                        await session.tailor(item, lambda line: click.echo(line, err=True))
                    except Exception as error:  # noqa: BLE001  The CV as given still goes: a tailored one is a plus.
                        click.echo(f"{item.job.company}: not tailored ({error})", err=True)
            return await session.send(items, lambda line: click.echo(line, err=True), lambda *_: None, lambda *_: None)

        results = asyncio.run(run()) if items else []
        _out({"ok": True, "unknown": unknown, "results": [
            {"id": item.job.id, "company": item.job.company, "title": item.job.title, "status": outcome.status,
             "reason": outcome.reason, "summary": outcome.summary}
            for item, outcome in results
        ]})
    finally:
        session.close()


@main.command()
@click.pass_obj
def blocked(home: Path | None) -> None:
    """Jobs that stopped for information the person has not given, with what the form asked."""
    session = _session(home)
    try:
        _out({"ok": True, "jobs": [
            {"id": item.job.id, "company": item.job.company, "title": item.job.title, "asked": item.note}
            for item in session.store.sent() if item.status == "blocked" and item.reason == "missing_info"
        ]})
    finally:
        session.close()


@main.command()
@click.argument("name")
@click.argument("value")
@click.pass_obj
def answer(home: Path | None, name: str, value: str) -> None:
    """Keep one of the person's answers, for every form after this one."""
    session = _session(home)
    try:
        session.store.set_answer(name, value)
        _out({"ok": True})
    finally:
        session.close()


def run() -> None:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except ConfigError as error:
        raise SystemExit(f"aihawk-batch: {error}") from error
