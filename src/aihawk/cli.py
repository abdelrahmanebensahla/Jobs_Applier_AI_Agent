"""aihawk [your resume]: one command, the rest happens on the screen it opens."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import click

from aihawk import __version__
from aihawk.config import ConfigError, default_home
from aihawk.database import DatabaseError
from aihawk.plugins import PluginError


@click.command()
@click.version_option(__version__)
@click.option("--usage", is_flag=True, help="Print the tokens and the cost of the model calls so far, and exit.")
@click.option("--failures", is_flag=True, help="Print the forms that were not sent, by site and cause, and exit.")
@click.option("--bench", is_flag=True, help="Print how each vendor's forms go (sent rate, turns, tokens) and what is learned, and exit.")
@click.option("--improve", is_flag=True, help="Rank the week's failures and write a fix brief for a coding agent for the top ones, and exit.")
@click.option("--diagnose", is_flag=True, help="Read the logs of the latest applications and print what stopped them, with where each log is, and exit.")
@click.option("--days", default=14, show_default=True, type=click.IntRange(min=1), help="How many days --diagnose reads.")
@click.option("--run", "run_id", metavar="ID", help="Print one application's log, step by step: its id from --diagnose, or last, or last-failed.")
@click.option("--forget", "forget_site", metavar="SITE", help="Wipe what was learned for a site or vendor (scripts, lessons, traces), and exit.")
@click.option(
    "--profile", "master", metavar="FILE", type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Keep FILE as your master profile (every skill, role, project and achievement; .md, .txt, .yaml, .json, .docx or .pdf), "
    "which tailored resumes draw from beside your CV, and exit.",
)
@click.option("--record", "record_url", metavar="URL", help="Open URL in the browser and save each page as you fill the form yourself (no AI). Stop before Submit.")
@click.argument("resume", required=False, type=click.Path(exists=True, dir_okay=False, path_type=Path))
def main(
    resume: Path | None, usage: bool, record_url: str | None, failures: bool = False, bench: bool = False, improve: bool = False,
    forget_site: str | None = None, master: Path | None = None, diagnose: bool = False, days: int = 14, run_id: str | None = None,
) -> None:
    """Give it your resume, get the jobs that fit, select them and apply."""
    if master:
        _import_master(master)
        return
    if record_url:
        _record(record_url)
        return
    if diagnose or run_id:
        from aihawk import runlog
        from aihawk.config import load_config

        data_dir = load_config(default_home().resolve()).data_dir
        click.echo(runlog.timeline(data_dir, run_id) if run_id else runlog.write_diagnosis(data_dir, days))
        return
    if failures or bench or improve or forget_site:
        _learning(failures, bench, improve, forget_site)
        return
    if usage:
        from aihawk.config import load_config
        from aihawk.store import Store
        from aihawk.usage import report

        store = Store(load_config(default_home().resolve()).store_file)
        try:
            click.echo(report(store))
        finally:
            store.close()
        return
    # Imported here: the interface takes a moment to load, and --help should not wait for it.
    from aihawk.tui import AIHawk

    AIHawk(default_home().resolve(), resume.resolve() if resume else None).run()


def _learning(failures: bool, bench: bool, improve: bool, forget_site: str | None) -> None:
    """What the system has learned from its forms, printed (aihawk.improve)."""
    from aihawk import improve as learn
    from aihawk.config import load_config
    from aihawk.store import Store

    config = load_config(default_home().resolve())
    store = Store(config.store_file)
    try:
        if forget_site:
            click.echo(f"{store.forget_site(forget_site)} learned rows for {forget_site} wiped.")
        if failures:
            click.echo(learn.failures(store))
        if bench:
            click.echo(learn.scorecard(store))
        if improve:
            click.echo(learn.improve(store, config.data_dir / "improve"))
    finally:
        store.close()


def _import_master(path: Path) -> None:
    from aihawk.config import load_config
    from aihawk.master import import_master

    kept, found = import_master(load_config(default_home().resolve()), path.resolve())
    sections = len({item.section for item in found if item.section})
    click.echo(f"Master profile kept: {len(found)} lines under {sections} headings, in {kept}. Tailored resumes draw from it from now on.")


def _record(url: str) -> None:
    """Pages of a form saved as the person clicks through it (aihawk.recorder), with the terminal as the control: Enter, q."""
    import asyncio

    from aihawk.config import load_config
    from aihawk.recorder import record
    from aihawk.store import Store

    config = load_config(default_home().resolve())
    store = Store(config.store_file)
    try:
        answers = store.answers()
    finally:
        store.close()
    out = config.data_dir / "recorded"

    async def next_step() -> bool:
        answer = await asyncio.to_thread(input, "Enter saves this page, q ends: ")
        return answer.strip().lower() not in ("q", "quit", "exit")

    click.echo(f"Opening {url}. Fill the form yourself and stop before Submit. AIHawk must be closed while this runs.")
    saved = asyncio.run(record(config.browser_profile, config.data_dir / "browser", out, url, answers, next_step, click.echo))
    click.echo(f"{len(saved)} pages saved in {out}, with your details taken out." if saved else "No page saved.")


def run() -> None:
    # A Windows console's code page cannot print every company's name.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        main()
    except (ConfigError, DatabaseError, PluginError) as error:
        raise SystemExit(f"aihawk: {error}") from error
