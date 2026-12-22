"""One person's search, with no screen in it: find, rank, apply. The terminal interface drives this; tests drive it too."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from aihawk import errors, runlog
from aihawk.apply import LIMITS, MAILBOXES, NOTE, BrowserDidNotOpen, Outcome, Reviewer, apply_to_job, limits_for, mail_provider, signed_in, site_of
from aihawk.apply import sign_in as sign_in_browser
from aihawk.config import DEFAULT_MAX_PER_SITE, Config, ConfigError, dry_run, key_variable, load_config, provider_name
from aihawk.database import RECALL, load_manifest, search
from aihawk.improve import lessons, notes_guidance
from aihawk.known import MEMORY, names
from aihawk.library import Library
from aihawk.liveness import posting_is_closed
from aihawk.llm import ACCOUNT_CAUSES, SPEND, Gateway, Mark, cause, make_client, no_credit, not_answering, refused, sees_pictures, staged
from aihawk.master import master_text
from aihawk.outreach import draft as draft_outreach
from aihawk.plugins import Plugin, always_plugins, load_plugins, plugin_for
from aihawk.preflight import Person, route
from aihawk.profile import CV_NAME_FILE, ensure_account_password, import_answers_file, install_resume, save_setting
from aihawk.quickfill import RECIPES, STRICT
from aihawk.readiness import INSTRUCTIONS, browser_blockers
from aihawk.render import fit as fit_page
from aihawk.render import template_text
from aihawk.replay import BOOK, FORM_FAULTS
from aihawk.scoring import NOT_JUDGED, NotAnswering, basis, estimated_cost, fits, question, score
from aihawk.signin import PROFILE_SKIPPED, Account, mailbox_reader
from aihawk.store import SUBMITTED, Fit, Store, Stored, Variant, safe_name, write_applied
from aihawk.tailor import base_resume, tailor
from aihawk.telemetry import Telemetry, vendor_of

# The decision model reads the next WIDE postings the search ranked best and scores each of them, ten to a request and six
# requests at once (scoring.py). A round of 100 is ten requests and the descriptions, read from Hugging Face; the next rounds
# are read while the person reads the first page.
WIDE = 100
# The folder of a job database shared by several AIHawk folders, when set.
LIBRARY_ENV = "AIHAWK_LIBRARY"

Log = Callable[[str], None]
# The settings that change how a form is filled, kept with each application's log.
LOGGED_SETTINGS = (
    "vision", "headless", "max_browsers", "max_per_site", "max_form_turns", "max_form_tokens", "max_typed_chars", "typing_wpm", "strict_answers", "review_wait",
)


# What a posting that is clearly closed ends with, said before any browser is opened for it. Its reason is the one a browser that
# finds the page closed gives, so a closed posting has one name however it was found out.
CLOSED_WORDS = "This posting is closed: it was not opened."
# What the person is told when a site's form was learned, or a learned one set aside (store.settle_scripts).
SCRIPT_WORDS = {
    "kept": "Learned how {host}'s form is filled: the next one there starts with no AI.",
    "demoted": "The learned way to fill {host}'s form failed twice: the AI fills it again until a new one is learned.",
}


class Session:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.config = load_config(workspace)
        self.plugins: tuple[Plugin, ...] = load_plugins(workspace)
        self.store = Store(self.config.store_file)
        # Every model call of this session goes to the store's ledger: `u` and `aihawk --usage` show it.
        SPEND.sink = self.store.add_usage
        # This start of the app, as the ledger of applications names it: one run.
        self.run = datetime.now().astimezone().isoformat(timespec="minutes")
        self.telemetry = Telemetry(self.config.data_dir)
        import_answers_file(self.config, self.store)
        ensure_account_password(self.store)
        self._client: Gateway | None = None
        # The job database on this computer, which a search reads and the chunks still coming add to.
        # AIHAWK_LIBRARY shares one copy of the job database between AIHawk folders (one per person on one computer).
        shared = os.environ.get(LIBRARY_ENV, "").strip()
        self.library = Library(Path(shared).expanduser() if shared else self.config.data_dir / "library")
        self.library.days = self.config.max_age_days
        errors.use(self.config.data_dir, *self.config.all_keys())
        # How many jobs the whole database holds, once its manifest has been read.
        self.database_jobs = 0
        # The browser's engine coming down in the background, while the person looks at the jobs.
        self.engine: subprocess.Popen[bytes] | None = None
        # How many browsers of this session are open or being opened (applications, a mailbox sign-in): while there is one, the
        # engine is not brought in the background. See bring_engine.
        self.browsers = 0
        # Whether jobs scored from an earlier CV or question keep that score rather than being scored again: the person's
        # choice, asked once (see AIHawk.settle_rescoring), never a new version's.
        self.keep_old_scores = False
        # Scores kept from before their basis was: they came from the CV and the question AIHawk starts with.
        if self.config.cv.is_file():
            self.store.stamp_scores(self.score_basis())

    def score_basis(self) -> str:
        """What the scores are asked from now: the CV and the question (scoring.basis)."""
        return basis(self.config.cv.read_text(encoding="utf-8-sig"), question(self.config.goals, _places(self.config)))

    def rescoring(self) -> tuple[int, float | None]:
        """How many jobs waiting to be read were scored from an earlier CV or question, and about what scoring them again
        costs, in dollars (None when the model has no known price)."""
        lengths = self.store.rescored(self.score_basis())
        cv = self.config.cv.read_text(encoding="utf-8-sig")
        return len(lengths), estimated_cost(self.config.decision_model, cv, question(self.config.goals, _places(self.config)), lengths)

    def close(self) -> None:
        if SPEND.sink == self.store.add_usage:
            SPEND.sink = None
        # The downloads are AIHawk's: they do not go on when AIHawk is closed.
        self.library.stopping.set()
        if self.engine is not None and self.engine.poll() is None:
            self.engine.terminate()
        self.store.close()

    @staticmethod
    def engine_here() -> bool:
        """Whether the browser's engine is on this computer. True when that cannot be told: nothing is then brought."""
        try:
            from invisible_core.download import engine_status

            return bool(engine_status()[0])
        except Exception:  # noqa: BLE001  The engine's own package says; if it cannot, the first application finds out.
            return True

    def bring_engine(self) -> None:
        """Starts bringing the browser's engine here, about 270 MB, silently and once, so that the first application does not wait
        for it. It is the engine's own `fetch`, in a process of its own that ends with AIHawk; a failure is no one's concern:
        the application that needs the engine asks for it again.

        Never while a browser is open or being opened: its server downloads the engine itself when it is not here, and a second
        download of the same engine ends by clearing the folder the first one is starting the browser from (the core removes the
        engine's folder and moves its own copy in, and on Windows it deletes what is not in use). The jobs finishing in the middle
        of the first application is how that happened on 2026-11-12. The application downloads it, so nothing is lost."""
        if self.engine is not None or self.browsers or browser_blockers() or self.engine_here():
            return
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            self.engine = subprocess.Popen(
                [sys.executable, "-m", "invisible_playwright", "fetch"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags,
            )
        except OSError:
            self.engine = None

    async def engine_coming(self, note: Callable[[str], None] | None) -> None:
        """Waits for the engine that is being brought here, saying so: an application that opened the browser now would start a
        second download of the same engine."""
        if self.engine is None or self.engine.poll() is not None:
            return
        while self.engine.poll() is None:
            if note:
                note("Getting the browser, only the first time: about 270 MB…")
            await asyncio.sleep(2)
        if note:
            note("")

    @property
    def client(self) -> Gateway:
        if self._client is None:
            self._client = make_client(self.config)
        return self._client

    def needs_key(self) -> str:
        """The provider whose key is still needed, or empty when every model in use has one (or needs none)."""
        return self.config.missing_key()

    def save_key(self, key: str, provider: str | None = None) -> None:
        self.config.save_key(key, provider)
        errors.use(self.config.data_dir, *self.config.all_keys())
        self._client = None

    def refuse_key(self, provider: str | None = None) -> str:
        """The provider refused the key. One typed in is forgotten, so the next question asks for another; one from the environment is named."""
        provider = provider or self.config.provider
        self._client = None
        if self.config.key_from_environment(provider):
            return f"{provider_name(provider)} refused the key in the {key_variable(provider)} variable. Set a valid one there, then start AIHawk again."
        self.config.forget_key(provider)
        return f"{provider_name(provider)} refused the key, so AIHawk forgot it. Paste a new one."

    def model_for(self, provider: str) -> str:
        """A model in use that this provider serves, to try a key on."""
        return next((model for model in self.config.models if model.split("/", 1)[0] == provider), self.config.model)

    async def key_accepted(self, key: str, provider: str | None = None) -> bool:
        """Whether the provider takes this key: one tiny request with it, no retries. Only a refusal of the key says no; a provider
        that cannot be reached, or refuses for something else, leaves the key to be tried for real: the check never blocks."""
        provider = provider or self.config.provider
        gateway = Gateway(self.config, retries=0, timeout=15.0, key=key)
        try:
            await gateway.complete(model=self.model_for(provider), messages=[{"role": "user", "content": "Say ok."}], max_tokens=5)
        except Exception as error:  # noqa: BLE001  Only a refusal is an answer.
            return not refused(error)
        return True

    def needs_resume(self) -> bool:
        return not self.config.cv.is_file() or not self.config.filters.include

    async def load_resume(self, path: Path) -> None:
        with staged("resume"):
            await install_resume(self.client, self.config, path, self.store)
        self.config = load_config(self.workspace)

    def change_setting(self, name: str, value: str) -> None:
        save_setting(self.config, name, value)
        self.config = load_config(self.workspace)

    def mail(self) -> tuple[str, str]:
        """The address the person applies with, and its mailbox: gmail, outlook, later (left for later) or empty (never asked)."""
        answers = self.store.answers()
        return answers.get("email", ""), answers.get("mail_provider", "")

    def set_mail(self, email: str, provider: str) -> None:
        if email:
            self.store.set_answer("email", email)
        self.store.set_answer("mail_provider", provider)

    async def sign_in_mail(self, provider: str, wait: Callable[[], Awaitable[None]]) -> bool:
        """The mailbox open in the browser for the person to sign in, until `wait` returns; whether the inbox was reached."""
        url, _ = MAILBOXES[provider]
        self.browsers += 1
        try:
            await self.engine_coming(NOTE.get())
            where = await sign_in_browser(self.config.browser_profile, self.config.data_dir / "browser", wait, url)
        finally:
            self.browsers -= 1
        return signed_in(provider, where)

    async def sync(self, progress: Callable[[int, int], None], arrived: Callable[[], None], on_bytes: Callable[[int, int], None] = lambda done, total: None) -> None:
        """The job database on this computer brought to the newest build: what is new since the last time, then the chunks
        still missing, one by one. `arrived` is told after each that changes what a search finds, `progress` how many chunks
        are here of how many. Both are told on the loop, which alone touches the screen."""
        loop = asyncio.get_running_loop()
        # The days of this search, which may have changed in the settings since the last time.
        self.library.days = self.config.max_age_days
        manifest = await asyncio.to_thread(load_manifest, self.config.database)
        self.database_jobs = int(manifest.get("rows_out") or 0)
        # The index and the description files read in place, before 2026-11-09: nothing reads them any more.
        await asyncio.to_thread(shutil.rmtree, self.config.data_dir / "index", True)
        await asyncio.to_thread(
            self.library.sync, manifest, self.config.database,
            lambda done, size: loop.call_soon_threadsafe(progress, done, size), lambda: loop.call_soon_threadsafe(arrived),
            lambda done, total: loop.call_soon_threadsafe(on_bytes, done, total),
        )

    async def find(self) -> int:
        """Bring the postings for this search, of those on this computer, into the store; how many are new."""
        if self.library.complete():
            # Every match, and the best RECALL of those not in the list yet: the jobs already seen, applied to or passed
            # over must not fill the window and hide the new ones ranked below them. That was "No new jobs" on a refresh
            # while thousands of matching postings had never been shown.
            jobs = await asyncio.to_thread(search, self.library, self.config.filters, self.config.max_age_days, None)
            new = self.store.add_all(jobs, RECALL)
        else:
            # While the chunks still come, every job found is scored at once: only the best RECALL, as each round ranks them.
            jobs = await asyncio.to_thread(search, self.library, self.config.filters, self.config.max_age_days)
            new = self.store.add_all(jobs)
        self.telemetry.search(found=len(jobs), new=new)
        return new

    async def read(self, log: Log) -> int:
        """The decision model reads the next WIDE postings the search ranked best and scores each one by how sure it is that the
        job is in line with the candidate. A posting it gave no answer for is set aside, not asked again and again. A request that got
        no answer at all leaves its postings as they were and raises NotAnswering once the others are kept. Returns how many
        were scored."""
        # A job scored before from the same CV and question takes its score back, with no model asked; with the person's
        # leave, so does one scored from an earlier CV or question.
        now = self.score_basis()
        self.store.reuse_scores(now, score)
        if self.keep_old_scores:
            self.store.reuse_scores(None, score)
        batch = self.store.with_status("new")[:WIDE]
        if not batch:
            return 0
        started = time.monotonic()
        # From this computer, by the posting's address: a job kept from an earlier build has its text there too.
        texts = await asyncio.to_thread(self.library.descriptions, [item.job.url for item in batch])
        for item, text in zip(batch, texts, strict=True):
            self.store.set_description(item.job.id, text)
        jobs = [replace(item.job, description=text) for item, text in zip(batch, texts, strict=True)]
        cv = self.config.cv.read_text(encoding="utf-8-sig")
        asked = question(self.config.goals, _places(self.config))
        reasons: list[str] = []
        try:
            with staged("scoring"):
                values = await fits(self.client, self.config.decision_model, cv, jobs, asked, reasons.append)
        except Exception as error:
            # Only the client can fail here; a batch that fails is a failed verdict inside fits. A key it refuses is for the
            # screen; one it cannot reach is asked about again, not set aside.
            if not not_answering(error):
                raise
            values = [NOT_JUDGED] * len(jobs)
        unjudged = [value is NOT_JUDGED for value in values]
        failed = [job.id for job, value in zip(jobs, values, strict=True) if value is None]
        if failed:
            why = " ".join(dict.fromkeys(reasons))
            log(f"{len(failed):,} of {len(jobs):,} jobs could not be read." + (f" {why}" if why else ""))
            self.store.set_statuses(failed, "passed_over")
        for job, value in zip(jobs, values, strict=True):
            if isinstance(value, Fit):
                self.store.set_score(job.id, score(value.certainty))
                self.store.set_fit(job.id, self.config.decision_model, value, now)
        answered = len(jobs) - len(failed) - sum(unjudged)
        self.telemetry.scored(postings=len(jobs), answered=answered, seconds=round(time.monotonic() - started, 1), scoring_model=self.config.decision_model)
        if any(unjudged):
            raise NotAnswering
        return answered

    def resume_name(self) -> str:
        """The name of the file the person gave as their resume; empty when it was not kept."""
        name = self.config.data_dir / "cvs" / CV_NAME_FILE
        return name.read_text(encoding="utf-8").strip() if name.is_file() else ""

    def _cv_for(self, item: Stored) -> Path:
        """The CV that goes with this job's form: the resume tailored for it when the person made one and its PDF is here, else
        their CV as they gave it."""
        variant = self.store.variant(item.job.id)
        if variant is not None and not variant.base and variant.pdf.is_file():
            return variant.pdf
        return self._own_cv()

    def _own_cv(self) -> Path:
        """The person's CV as they gave it, which goes with every form unless a tailored one was made."""
        kept = sorted((self.config.data_dir / "cvs").glob("original-cv.*"))
        if not kept:
            raise ConfigError("your CV file is not kept: load your resume again")
        return kept[0]

    async def tailor(self, item: Stored, log: Log) -> Variant:
        """A resume tailored for the job (see _tailor), its model calls counted under tailoring and the job."""
        with staged("tailoring", item.job.id):
            return await self._tailor(item, log)

    async def _tailor(self, item: Stored, log: Log) -> Variant:
        """A resume tailored for this job from the person's CV, typeset to PDF and kept with the job. The forms model writes it,
        the decision model scores it; a draft that states anything neither the CV nor the master profile states is refused
        (tailor.py)."""
        description = item.job.description
        if not description.strip():
            description = (await asyncio.to_thread(self.library.descriptions, [item.job.url]))[0]
            if description:
                self.store.set_description(item.job.id, description)
        job = replace(item.job, description=description)
        cv = self.config.cv.read_text(encoding="utf-8-sig")
        asked = question(self.config.goals, _places(self.config))
        base = await base_resume(self.client, self.config.model, cv, self.config.data_dir / "cvs" / "base-resume.json")
        fit = self.store.fit(item.job.id)
        if fit is None:
            (judged,) = await fits(self.client, self.config.decision_model, cv, [job], asked, log)
            fit = judged if isinstance(judged, Fit) else None
        # The person's master profile, when they gave one: more of their own facts, which the tailoring may bring in.
        made = await tailor(self.client, self.config.model, self.config.decision_model, cv, base, job, fit, asked, log, library=master_text(self.config))
        name = safe_name(base.get("name") or "") or "resume"
        # On one page, always: what is kept is the resume as the page shows it, with any line that had to go for it left out.
        page = await asyncio.to_thread(
            fit_page, made.resume, self.config.data_dir / "cvs" / "tailored" / safe_name(item.job.id), f"{name}-resume", template_text(self.workspace))
        variant = Variant(page.resume, made.fit, made.drafts, made.refused, made.base, page.pdf, self.config.model)
        self.store.add_variant(item.job.id, variant)
        return variant

    async def send(
        self, items: list[Stored], log: Log, begin: Callable[[int, int, Stored, int], None], done: Callable[[Stored, Outcome], None],
        note: Callable[[Stored, str], None] | None = None, review: Reviewer | None = None,
    ) -> list[tuple[Stored, Outcome]]:
        """Send each application once, up to max_browsers at a time, each window on its own job; each with what came of it, in the
        order they ended. `begin` is told which one starts, of how many, and in which window (from 0), and `done` what came of each
        when it ends. `note` is told what an application waits for: a line, and an empty one when it is working again. `review` is
        shown each filled form before its send click, unless review_minutes is 0. A window takes the best job left that no other
        window's site rules out (see room_for). An account or key that stops one stops the rest from starting."""
        width = self.windows_for(len(items))
        if width > 1:
            await asyncio.to_thread(self.copy_profiles, width)
        pending = list(items)
        free = list(range(width))
        running: dict[asyncio.Task[Outcome], tuple[int, Stored]] = {}
        results: list[tuple[Stored, Outcome]] = []
        # With no engine here yet, the first window brings it alone: two at once would each start the same download.
        alone = not self.engine_here()
        started = 0
        try:
            while pending or running:
                while free and pending and not (alone and running):
                    item = next((item for item in pending if room_for(item, [other for _, other in running.values()], self.config.max_per_site)), None)
                    if item is None:
                        break
                    pending.remove(item)
                    window = free.pop(0)
                    started += 1
                    begin(started, len(items), item, window)
                    told = (lambda line, item=item: note(item, line)) if note else None
                    running[asyncio.create_task(self.apply(item, log, told, review, window))] = (window, item)
                ended, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for task in ended:
                    window, item = running.pop(task)
                    free.append(window)
                    outcome = task.result()
                    results.append((item, outcome))
                    done(item, outcome)
                    alone = False
                    if outcome.reason in ACCOUNT_CAUSES:
                        # The account or the key stopped it: every application after this one would fail the same way, after the
                        # browser opened for nothing. The ones already open finish.
                        pending.clear()
        finally:
            for task in running:
                task.cancel()
            if running:
                await asyncio.gather(*running, return_exceptions=True)
        return results

    def windows_for(self, count: int) -> int:
        """How many windows a batch of `count` opens: max_browsers, no more than there are jobs, and no more than the free memory
        holds, at about WINDOW_MB each. Always one at least."""
        width = min(self.config.max_browsers, count)
        if (free := free_memory_mb()) is not None:
            width = min(width, free // WINDOW_MB)
        return max(width, 1)

    def copy_profiles(self, width: int) -> None:
        """The person's browser profile, copied for each window after the first, fresh for this batch: its sign-ins (the mailbox
        above all) reach every window. A sign-in a window makes stays in its copy until the next batch; a site's account is kept
        with its password and signed in again."""
        main = self.config.browser_profile
        for window in range(1, width):
            copy = self.config.window_profile(window)
            shutil.rmtree(copy, ignore_errors=True)
            if main.is_dir():
                shutil.copytree(main, copy, ignore=shutil.ignore_patterns(*PROFILE_SKIPPED), dirs_exist_ok=True)
            else:
                copy.mkdir(parents=True, exist_ok=True)

    async def apply(
        self, item: Stored, log: Log, note: Callable[[str], None] | None = None, review: Reviewer | None = None, window: int = 0,
    ) -> Outcome:
        """One application (see _apply), its model calls counted under application and the job."""
        with staged("application", item.job.id):
            outcome = await self._logged(item, log, note, review, window)
        if outcome.status in SUBMITTED:
            await self.outreach(item)
        return outcome

    async def _logged(self, item: Stored, log: Log, note: Callable[[str], None] | None, review: Reviewer | None, window: int) -> Outcome:
        """One application with everything that happens on it kept in a folder of its own (aihawk.runlog), however it ends."""
        run = self._run_log(item, window)
        if run is None:
            return await self._apply(item, log, note, review, window)
        token = runlog.RUN.set(run)
        mark = SPEND.mark()
        try:
            outcome = await self._apply(item, log, note, review, window)
        except asyncio.CancelledError:
            run.end("interrupted", "interrupted", "AIHawk was closed, or the batch stopped, while it ran.")
            raise
        except Exception as error:
            run.problem("the application", error)
            run.end("failed", _why_failed(error), _words_for(error))
            raise
        else:
            cause = str((outcome.trace or {}).get("cause") or "")
            run.end(outcome.status, outcome.reason, outcome.summary, cause, outcome.steps, outcome.invalid, outcome.stuck, SPEND.since(mark)[0])
            return outcome
        finally:
            runlog.RUN.reset(token)

    def _run_log(self, item: Stored, window: int) -> runlog.RunLog | None:
        """The log of an application about to start; None when it cannot be kept, and the application goes on without."""
        try:
            answers = self.store.answers()
            password = next((line.split(":", 1)[1] for line in self.store.answers_text().splitlines() if line.startswith("account_password:")), "")
            cleaner = runlog.Cleaner(answers, self.config.cv.read_text(encoding="utf-8-sig"), [password, answers.get("account_password", "")])
            return runlog.begin(
                self.config.data_dir, item.job.company, item.job.id, cleaner, title=item.job.title, listed=item.job.url, url=item.job.apply_url or item.job.url,
                dry_run=dry_run(), batch=self.run, window=window, model=self.config.model, quick_model=self.config.quick_model,
                settings={name: getattr(self.config, name) for name in LOGGED_SETTINGS},
            )
        except Exception:  # noqa: BLE001
            return None

    async def outreach(self, item: Stored) -> None:
        """A short note to the job's recruiter, drafted by the quick model and kept with the job, for the person to send: AIHawk
        never sends it. Its model calls are counted under outreach. A note that could not be drafted leaves none: the
        application's details say so, and the application stands as it went. Nothing is said in the log, whose last line is
        the batch's, changed in place."""
        with staged("outreach", item.job.id):
            try:
                cv = self.config.cv.read_text(encoding="utf-8-sig")
                job = item.job
                if not job.description.strip() and (kept := self.store.get(job.id)):
                    job = kept.job
                contact, text = await draft_outreach(self.client, self.config.quick_model, cv, job)
            except Exception:  # noqa: BLE001  The application was sent: a note is a convenience on top of it, and never undoes it.
                return
        self.store.set_outreach(item.job.id, contact, text, self.config.quick_model)
        # A file another program holds open was already said when the application ended; the note is in the details either way.
        with suppress(OSError):
            write_applied(self.config.workspace / "applied.csv", self.store.sent())

    async def _apply(
        self, item: Stored, log: Log, note: Callable[[str], None] | None = None, review: Reviewer | None = None, window: int = 0,
    ) -> Outcome:
        """Fill and send one application, once. What the page said is kept with it, and applied.csv is written."""
        if item.status in SUBMITTED:
            raise ConfigError(f"{item.job.company}: already sent, and not sent twice")
        started = time.monotonic()
        # Before any browser: a job board's link followed to the company's own form, a posting gone from the board, a site that
        # wants its own sign-in left for the person (preflight.py).
        cv = self.config.cv.read_text(encoding="utf-8-sig")
        found = await route(item.job.url, self.config.walled_sites, job=item.job, person=self._person(cv))
        runlog.event("route", listed=item.job.url, form=found.url, stop=found.stop, why=found.words)
        if found.stop:
            outcome = Outcome("blocked", found.words, reason=found.stop)
            self._keep(item, site_of(found.url), outcome)
            self.store.set_cost(item.job.id, 0.0)
            return self._ended(item, site_of(found.url), outcome, {}, started, None, log)
        # A plugin helps where there is one. Every posting is tried.
        plugin = plugin_for(found.url, self.plugins)
        job = replace(item.job, apply_url=plugin.form_url(found.url) if plugin else found.url)
        answers = self.store.answers_text()
        host = site_of(job.apply_url)
        account = self.store.account(host)
        email, provider = self.mail()
        signing = self._account(answers, account, provider)
        # With a mailbox the code reads itself, the model is never sent there, and the mailbox's instructions are left out.
        everywhere = _mailboxes(always_plugins(self.plugins), provider, email)
        if signing.read_code is not None:
            everywhere = tuple(extra for extra in everywhere if extra.name not in MAILBOXES)
        guidance = _guidance(plugin, everywhere)
        # The lessons earlier forms on this site left (improve.py), scored by how this one goes.
        site = vendor_of(host) if vendor_of(host) != "other" else host
        notes = self.store.notes(site)
        guidance += notes_guidance(notes)
        self.store.used_notes(item.job.id, [note_id for note_id, _ in notes])
        if run := runlog.RUN.get():
            run.know(
                url=job.apply_url, site=host, vendor=vendor_of(host), plugin=plugin.name if plugin else "", account=account is not None,
                mailbox=provider if signing.read_code is not None else "", lessons=[note for _, note in notes],
            )
        # One plain request first: a posting that has closed ends here in a second, with no browser and no AI call.
        if await self._is_closed(found.url, item.job.apply_url or job.apply_url):
            outcome = Outcome("blocked", CLOSED_WORDS, reason="closed")
            self._keep(item, host, outcome)
            self.store.set_cost(item.job.id, 0.0)
            return self._ended(item, host, outcome, {}, started, plugin, log)
        mark = SPEND.mark()
        told = NOTE.set(note)
        strict = STRICT.set(self.config.strict_answers)
        # What the model answers on this form is kept for later forms once it is sent (aihawk.known).
        remembered = MEMORY.set(self.store)
        # And on a site with no fill script, how its form was filled, to fill the next one there with no model (aihawk.replay).
        scripted = BOOK.set(self.store)
        # And which way of filling worked on each kind of dropdown, by its markup, for every site (quickfill.RECIPES).
        recipes = RECIPES.set(self.store)
        LIMITS.set(limits_for(vendor_of(host), self.config.max_form_turns, self.config.max_form_tokens))
        # Counted before the wait for the engine, so that the engine is either already coming (waited for) or not started.
        self.browsers += 1
        try:
            await self.engine_coming(note)
            cv_file = self._cv_for(item)
            outcome = await apply_to_job(
                self.client, self.config.model, job, cv, answers, cv_file, self.config.data_dir, self.config.window_profile(window), guidance, account,
                sees_pictures(self.config.model, self.config.vision), self.config.max_typed_chars, self.config.typing_wpm, self.config.short_typing_wpm,
                review, self.config.review_wait, signing, self.config.headless)
        except Exception as error:
            # One job's failure is reported and recorded; the next job still runs.
            if refused(error):
                raise
            runlog.problem("the application", error)
            outcome = Outcome("failed", _words_for(error), reason=_why_failed(error))
        finally:
            self.browsers -= 1
            NOTE.reset(told)
            STRICT.reset(strict)
            MEMORY.reset(remembered)
            BOOK.reset(scripted)
            RECIPES.reset(recipes)
        self.store.settle_learned(item.job.id, outcome.status in SUBMITTED)
        # A script is kept only from a send the page confirmed; one replayed on a form that went wrong counts a failure.
        settled = self.store.settle_scripts(item.job.id, outcome.status == "submitted", outcome.status not in SUBMITTED and outcome.reason in FORM_FAULTS)
        if said := SCRIPT_WORDS.get(settled):
            log(said.format(host=host))
        form_fault = outcome.status not in SUBMITTED and outcome.reason in FORM_FAULTS
        if dropped := self.store.settle_notes(item.job.id, outcome.status in SUBMITTED, form_fault):
            log(f"{dropped} lesson(s) for {site} dropped: the forms that carried them kept failing.")
        if outcome.trace is not None:
            await self._learn(item, host, site, outcome, log)
        used = await self._record(item, host, outcome, mark)
        return self._ended(item, host, outcome, used, started, plugin, log)

    async def _learn(self, item: Stored, host: str, site: str, outcome: Outcome, log: Log) -> None:
        """A form that was not sent: its trace kept, and on a fault of the form's own, a few lessons for the site's next forms,
        written by the quick model from the trace (improve.py). Never in the way of the next job."""
        trace = dict(outcome.trace or {})
        cause = str(trace.pop("cause", "") or outcome.reason or "other")
        with suppress(Exception):
            self.store.add_trace(item.job.id, site, vendor_of(host), outcome.status, outcome.reason, cause, outcome.steps, trace)
        if outcome.reason not in FORM_FAULTS:
            return
        with suppress(Exception):
            if added := self.store.add_notes(site, await lessons(self.client, self.config.quick_model, site, trace)):
                log(f"{added} lesson(s) for {site} learned from this form, for the next one there.")

    def _person(self, cv: str) -> Person:
        """The name and email a job board asks for before it says where its Apply button goes, from the answers and the CV."""
        answers = self.store.answers()
        _, first, last = names(answers, cv)
        return Person(first, last, answers.get("email", "").strip())

    def _account(self, answers: str, known: tuple[str, str] | None, provider: str) -> Account:
        """What code needs to sign in to a site's account or make it (signin.py): the email and account password from the
        answers, whether the site has one already, and a reader for a code it mails, in the mailbox's own browser."""
        email = self.store.answers().get("email", "")
        password = next((line.split(":", 1)[1].strip() for line in answers.splitlines() if line.startswith("account_password:")), "")
        reader = mailbox_reader(self.config.browser_profile, self.config.workspace / "browser-mail", self.config.data_dir / "browser", provider)
        if reader is None:
            return Account(email, password, known is not None, None)

        async def read(*args: Any, **options: Any) -> str:
            found = await reader(*args, **options)
            runlog.mailed(found)
            return found

        return Account(email, password, known is not None, read)

    async def _is_closed(self, listed: str, form: str) -> bool:
        """Whether the posting is clearly closed, by the address it was listed at and by the form's when that is on another
        vendor's site. False for anything else: the check never stops an application."""
        urls = [listed]
        if vendor_of(site_of(form)) != vendor_of(site_of(listed)):
            urls.append(form)
        for url in urls:
            if await posting_is_closed(url):
                return True
        return False

    def _ended(
        self, item: Stored, host: str, outcome: Outcome, used: dict[str, tuple[int, int]], started: float, plugin: Plugin | None, log: Log
    ) -> Outcome:
        """What every application ends with, whether a browser was opened or not: how it went for AIHawk's makers, and the file for
        the person."""
        # How it went, kept on this computer only: see telemetry.py.
        self.telemetry.application(
            outcome.status, outcome.reason, outcome.steps, round(time.monotonic() - started, 1), plugin.name if plugin else None, host,
            self.config.model, self.config.decision_model, used, outcome.stuck,
        )
        # The file for the person outside the app. One that another program holds open must not stop the next send.
        try:
            write_applied(self.config.workspace / "applied.csv", self.store.sent())
        except OSError:
            log("applied.csv could not be saved. Close it if another program has it open.")
        return outcome

    async def _record(self, item: Stored, host: str, outcome: Outcome, mark: Mark) -> dict[str, tuple[int, int]]:
        """What came of the application, kept with the job: its account, status, proof and cost. The tokens each model used,
        kept too by site and run (aihawk --usage), to see a site's forms cost less as they are learned."""
        self._keep(item, host, outcome)
        cost, used = SPEND.since(mark)
        self.store.set_cost(item.job.id, cost)
        with suppress(Exception):  # A ledger that cannot be written never stops the work it counts.
            tokens = (sum(taken for taken, _ in used.values()), mark.cached, sum(given for _, given in used.values()))
            self.store.add_application_cost(self.run, item.job.id, host, vendor_of(host), outcome.status, outcome.reason, outcome.steps, tokens, cost)
        return used

    def _keep(self, item: Stored, host: str, outcome: Outcome) -> None:
        """What came of the application, kept with the job: its account, status and proof."""
        if outcome.made_account and (email := self.store.answers().get("email")):
            # Written whatever the form did: the account exists on that site either way, and the next form there signs in.
            self.store.set_account(host, email)
        self.store.set_status(item.job.id, outcome.status, outcome.summary, outcome.reason)
        self.store.set_proof(item.job.id, outcome.proof)


# One window for any one company: a code a site mails is then told apart by its company. How many may share one application
# site's vendor (Greenhouse, Lever, Workday...) is max_per_site, 2 unless set: a site then sees fewer forms at once from one
# person.
# About what one browser window takes in memory, in MB: a batch opens fewer windows when the computer has less free.
WINDOW_MB = 700
# What a window's copy of the profile leaves out: the lock of the browser that holds the original, and caches it rebuilds.


# Vendors whose site turns forms away when more than this many are open at once from one address, whatever max_per_site says.
# Ashby, with 8 open on 2026-12-05, answered "Application submission is unavailable at this time", lost uploads and the
# fields already typed, and refused 28 of 37 sends in four minutes; with 2 open that morning it took 10 of 15.
VENDOR_MOST = {"ashby": 2}


def room_for(item: Stored, running: list[Stored], per_vendor: int = DEFAULT_MAX_PER_SITE) -> bool:
    """Whether `item` can start beside the applications `running`: none of them for its company or on its company's own site,
    and fewer than `per_vendor` on its vendor's (fewer than VENDOR_MOST's, for a vendor named there). A site no vendor is known
    for is the company's own."""
    def company(stored: Stored) -> str:
        return " ".join(stored.job.company.lower().split())

    host = site_of(item.job.url)
    vendor = vendor_of(host)
    if any(company(other) == company(item) or site_of(other.job.url) == host and vendor == "other" for other in running):
        return False
    most = min(per_vendor, VENDOR_MOST.get(vendor, per_vendor))
    return vendor == "other" or sum(vendor_of(site_of(other.job.url)) == vendor for other in running) < most


def free_memory_mb() -> int | None:
    """The memory free for new programs, in MB; None when it cannot be told, and the batch opens max_browsers."""
    try:
        import psutil

        return int(psutil.virtual_memory().available // (1024 * 1024))
    except Exception:  # noqa: BLE001  psutil is not a dependency: without it, the setting alone decides.
        return None


def _words_for(error: Exception) -> str:
    """What an application's failure says in plain words: the thing to do when the browser's server named its cause, else the
    error's own explanation."""
    if isinstance(error, BrowserDidNotOpen) and error.reason in INSTRUCTIONS:
        return INSTRUCTIONS[error.reason]
    return errors.explained(error)


def _why_failed(error: Exception) -> str:
    """Why an application ended in an error, in one word for the list and for telemetry: the account's cause when the AI service
    refused for it, the name the browser's failure carries, else the error's class. Never the error's text."""
    if no_credit(error):
        return "no_credit"
    if why := cause(error):
        return why
    if isinstance(error, BrowserDidNotOpen):
        return error.reason
    return type(error).__name__


def _guidance(plugin: Plugin | None, everywhere: tuple[Plugin, ...]) -> str:
    """What the model is told about the site: its own plugin first, then the ones that hold on every site, under a line that
    says which is which."""
    held = "\n\n".join(extra.instructions for extra in everywhere)
    return "\n\n".join([*([plugin.instructions] if plugin else []), *([f"On every site, not only this one:\n\n{held}"] if held else [])])


def _mailboxes(everywhere: tuple[Plugin, ...], provider: str, email: str) -> tuple[Plugin, ...]:
    """The plugins for every site, with the mailbox the candidate does not use left out: each is sent on every turn of every
    form. The mailbox is the one the person chose, else the one their address names; with neither, both stay."""
    mine = provider if provider in MAILBOXES else mail_provider(email)
    if not mine:
        return everywhere
    return tuple(plugin for plugin in everywhere if plugin.name == mine or plugin.name not in MAILBOXES)


def _places(config: Config) -> str:
    """The places a posting would name for this search: its cities, then its country, each one only when there is one."""
    parts = [" or ".join(config.filters.cities[:3]), (config.filters.locations or [""])[-1]]
    return ", ".join(part for part in parts if part)
