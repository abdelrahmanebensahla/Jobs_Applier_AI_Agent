"""AIHawk in the terminal: give it your resume, get the jobs that fit, select them and apply."""

from __future__ import annotations

import asyncio
import math
import time
import webbrowser
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

from openai import RateLimitError
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.theme import Theme
from textual.widgets import DataTable, Footer, Input, Static

from aihawk import errors
from aihawk.apply import MAILBOXES, Outcome, Review, Verdict, mail_provider, site_of, why_not_sent
from aihawk.config import DEFAULT_THEME, MAX_BROWSERS, MAX_REVIEW_MINUTES, THEMES, ConfigError, key_page, key_variable, provider_name
from aihawk.database import DatabaseError, Job
from aihawk.library import LibraryError, Stopped
from aihawk.llm import account_problem, error_name, explain, not_answering, refused
from aihawk.master import import_master, master_text
from aihawk.readiness import browser_blockers
from aihawk.scoring import NotAnswering
from aihawk.screens import (
    WIDE_ENOUGH,
    Choice,
    Confirm,
    Help,
    JobDetails,
    ReviewForm,
    Rows,
    Said,
    SendBatch,
    SentList,
    Settings,
    SignIn,
    StopSending,
    TextPrompt,
    UsageView,
    clipped,
    doubts_about,
    preview_text,
    score_colour,
    tailored_line,
)
from aihawk.session import Session
from aihawk.store import OWN_ANSWERS, SENT_MARKS, SENT_WORDS, SUBMITTED, Stored
from aihawk.telemetry import vendor_of
from aihawk.usage import report as usage_report

SEARCH_SETTINGS = {"places", "exclude", "max_age_days"}


def whole_days(answer: str) -> str | None:
    """What is wrong with the days a person typed, said in the dialog; an empty answer goes back to the default."""
    return None if not answer or (answer.isdigit() and int(answer) > 0) else "Type a whole number of days, like 30."


def window_count(answer: str) -> str | None:
    """What is wrong with the number of windows a person typed; an empty answer goes back to the default."""
    if not answer or (answer.isdigit() and 1 <= int(answer) <= MAX_BROWSERS):
        return None
    return f"Type a whole number from 1 to {MAX_BROWSERS}, like 3."


def whole_from(low: int, high: int, example: int, zero: str = "") -> Callable[[str], str | None]:
    """A check for a whole number from `low` to `high`, said with an example; an empty answer goes back to the default."""

    def check(answer: str) -> str | None:
        if not answer or (answer.isdigit() and low <= int(answer) <= high):
            return None
        return f"Type a whole number from {low} to {high}, like {example}." + (f" {zero}" if zero else "")

    return check


def pace(answer: str) -> str | None:
    """Words a minute: 0 for at once, or 10 to 140."""
    if not answer or (answer.isdigit() and (answer == "0" or 10 <= int(answer) <= 140)):
        return None
    return "Type 0 to type at once, or a pace from 10 to 140 words a minute."


def short_pace(answer: str) -> str | None:
    if not answer or (answer.isdigit() and (answer == "0" or 10 <= int(answer) <= 300)):
        return None
    return "Type 0 for the same pace as the rest, or 10 to 300 words a minute."


def model_name(answer: str) -> str | None:
    """A model as LiteLLM names it, provider/model; an empty answer goes back to the default."""
    if not answer or ("/" in answer and " " not in answer.strip() and not answer.startswith("/") and not answer.endswith("/")):
        return None
    return "Write it as provider/model, like deepseek/deepseek-chat or anthropic/claude-sonnet-5-5."


# What each setting asks, and what makes an answer wrong.
SETTING_QUESTIONS = {
    "places": ("Where (cities or countries, separated by commas)", None),
    "exclude": ("Leave out (words in job titles, separated by commas)", None),
    "max_age_days": ("Posted within (days)", whole_days),
    "max_browsers": (f"Browser windows at once (1 to {MAX_BROWSERS})", window_count),
    "max_per_site": (f"Windows on one site's forms at once, such as Ashby or Workday (1 to {MAX_BROWSERS})", window_count),
    "review_minutes": (f"Minutes a filled form waits for you before it is skipped (0 to {MAX_REVIEW_MINUTES}; 0 sends without asking)", whole_from(0, MAX_REVIEW_MINUTES, 15)),
    "typing_wpm": ("Typing pace in words a minute (0 types at once, or 10 to 140)", pace),
    "short_typing_wpm": ("Pace for short fields such as a name or an email (0 for the same, or 10 to 300)", short_pace),
    "max_typed_chars": ("Longest answer typed into a field, in characters (0 for no limit)", whole_from(0, 100_000, 300)),
    "max_form_turns": ("Most model turns one form may take (5 to 500)", whole_from(5, 500, 40)),
    "model": ("Model that fills the forms, as provider/model (empty for the default)", model_name),
    "quick_model": ("Model for the search plan and short calls, as provider/model (empty for the default)", model_name),
    "decision_model": ("Model that scores each job, as provider/model (empty for the default)", model_name),
}
# The settings whose answer is a list: a pasted list of lines comes in joined with commas.
LIST_SETTINGS = {"places", "exclude"}
# The settings that change which models run: a new provider's key may be needed, so the start runs again after.
MODEL_SETTINGS = {"model", "quick_model", "decision_model"}
# The group each setting is shown in, in order, and what each does, said under the table when it is highlighted.
SETTING_GROUPS = {
    "places": "Search", "exclude": "Search", "max_age_days": "Search",
    "auto_approve": "Sending", "review_minutes": "Sending", "strict_answers": "Sending",
    "max_browsers": "Browser", "max_per_site": "Browser", "headless": "Browser", "typing_wpm": "Browser", "short_typing_wpm": "Browser",
    "max_typed_chars": "Browser", "max_form_turns": "Browser",
    "model": "AI", "quick_model": "AI", "decision_model": "AI", "vision": "AI", "key": "AI",
    "resume": "You", "answers": "You", "mail": "You", "folder": "You",
    "theme": "Look",
}
SETTING_NOTES = {
    "places": "Cities or countries, separated by commas. A pasted list of lines is joined for you. Changing it searches again.",
    "exclude": "Whole words: a job whose title has one is left out. Changing it searches again.",
    "max_age_days": "How many days back the search looks. The database holds about 30.",
    "auto_approve": "On: filled forms are sent without the review. A form AIHawk cannot finish still stops unsent.",
    "review_minutes": "How long a filled form waits for your Enter before it is skipped, unsent.",
    "strict_answers": "On: a required field your CV and answers do not answer stops the form, instead of a plausible guess.",
    "max_browsers": "Browser windows applying at once, each to its own job. Fewer open when memory is low.",
    "max_per_site": "Windows on one vendor's forms at once (Greenhouse, Lever, Workday...). More is faster, and more visible to that site.",
    "headless": "On: applications run with no window. A few sites refuse a hidden browser.",
    "typing_wpm": "0 types every answer at once, the fastest. 10 to 140 types at that pace with a person's rhythm.",
    "short_typing_wpm": "The pace for names, emails, phone numbers and links, when typing_wpm is not 0.",
    "max_typed_chars": "The longest text typed into one field. The model writes a shorter answer past it.",
    "max_form_turns": "A form still unfinished after this many model turns is left for you, unsent.",
    "model": "Fills the forms. Any provider LiteLLM knows: deepseek/deepseek-chat, anthropic/claude-sonnet-5-5, ollama/qwen3:14b...",
    "quick_model": "Writes the search plan from your CV, and other short calls.",
    "decision_model": "Scores each job against your CV, ten at a time. Cheap and fast is right here.",
    "vision": "Whether the forms model sees screenshots: auto asks LiteLLM; off reads the page as text (DeepSeek and most local models).",
    "key": "The key for your AI provider, kept in keys.yaml in your folder. An environment variable wins over it.",
    "resume": "A new resume is a new search: jobs not applied to give way to the new one's.",
    "answers": "What forms are told beyond your CV: phone, links, sponsorship, notice period and anything you add.",
    "mail": "The inbox AIHawk reads for the codes some sites email you.",
    "folder": "Opens the folder with your settings, CV, store and browser profile.",
    "theme": "The screen's colours. Enter goes to the next theme, and the screen changes at once.",
}
# The names a site filter shows, where a vendor's own spelling is not its key with a capital.
SITE_NAMES = {
    "other": "Company sites", "smartrecruiters": "SmartRecruiters", "bamboohr": "BambooHR", "icims": "iCIMS", "jazzhr": "JazzHR",
    "successfactors": "SuccessFactors", "ukg": "UKG", "adp": "ADP",
}
ALL_SITES = "*all"
HEADLESS_ON = (
    "Applications run with no browser window from the next batch. A few sites check for that and may refuse, and signing in to "
    "your mail still opens a window."
)
AUTO_APPROVE_QUESTION = "Send every filled form without showing it to you first?"
AUTO_APPROVE_HINT = (
    "Forms are still filled from your resume and your answers only. A form AIHawk cannot finish, such as one asking for something "
    "your answers do not give or a visa question they do not settle, still stops unsent. Enter turns it on · Esc keeps the review"
)
# Jobs on a page: all scored, sorted once, and never moved while the person reads them.
PAGE = 50
# Scored jobs kept in reserve beyond the pages made, a round of them: the next pages are there when the person turns.
AHEAD = 200
RESUME_QUESTION = "Where is your resume?"
RESUME_PLACEHOLDER = "Drag your resume file into this window, or type where it is"
# What a window of the batch is doing, in its line of the panel.
FILLING = "filling the form"
WAITING_FOR_REVIEW = "filled, waiting for you to read it"
IN_REVIEW = "filled: read it, then Enter sends, c changes, s skips"
SENDING = "sending"

MAIL_QUESTION = "Some job sites email a code to confirm it is you. Which email do you apply with?"
MAIL_CODE_QUESTION = "A site sent a code to your email. Which email is it, so AIHawk can read it?"
MAIL_HINT = "AIHawk opens that inbox in its browser only to read those codes · Enter · Esc later"
# The first thing a person with no key meets: a choice, not an input, that says what the key is for and that the models can be
# changed. {provider} is the provider of a model in use that has no key yet, {model} that model.
KEY_CHOICE_QUESTION = "AIHawk needs your {provider} API key"
KEY_CHOICE_BODY = (
    "Your settings use {model}. AIHawk calls {provider} straight from this computer with your own key: each application costs "
    "a few cents there. For another provider, or a model on this computer with Ollama, set the models in aihawk.yaml."
)
# Asked once, before the first applications: the forms answer sponsorship questions from it alone.
NEEDS_SPONSORSHIP, WORK_AUTHORIZATION = "needs_sponsorship", "work_authorization"
RIGHTS_QUESTION = "Do you need visa sponsorship to work in these jobs?"
RIGHTS_BODY = (
    "Forms ask it in many ways, some of them tricky (\"given that we sponsor your visa, could you relocate?\"). AIHawk answers "
    "every one from what you say here, and never guesses."
)
RIGHTS_CHOICES = [("no", "No, I can already work there"), ("yes", "Yes, I need sponsorship"), ("later", "Later")]
RIGHTS_WHERE = "Where can you work without a new visa?"
RESCORE_QUESTION = "Score {count:,} jobs again?"
RESCORE_BODY = (
    "These jobs were scored from an earlier CV or search. Scoring them again with {model} costs {cost}. Keeping their scores costs "
    "nothing. Jobs never scored are scored either way, and a new version of AIHawk never scores a job again on its own."
)
RESCORE_CHOICES = [("keep", "Keep their scores"), ("again", "Score them again")]
RIGHTS_LATER = "Left for later: a form that asks about visas or sponsorship stops and says so. Add it in Settings (e), or answer next time."
KEY_CHOICES = [("open", "Open the key page"), ("have", "I have a key"), ("later", "Later")]
KEY_CHOICE_HINT = "↑ ↓ choose · Enter picks · Esc later"
KEY_CHOICE_ADDRESS = "Key page: {page}"
KEY_QUESTION = "Paste your {provider} API key"
KEY_HINT = (
    "AIHawk calls {provider} directly with this key, to read your resume and fill the forms: a few cents per application.\n"
    "Get a key at {page}\n"
    "Ctrl+O opens it in your browser · It stays on this computer; {variable} wins over it\n"
    "Enter saves · Esc later"
)
KEY_REFUSED = "{provider} did not accept that key. Check it and paste it again."
# Reading the resume refused as too many requests, which LiteLLM's own retries did not clear: the person is told, and the resume
# is read again on Enter.
RATE_LIMIT_QUESTION = "{provider} is limiting this account's requests. Wait a minute, or raise the account's limits, then try again."
RATE_LIMIT_HINT = "Enter tries again · Ctrl+O opens the provider's page · Esc later"
# What to press after a failure at the resume, whose file is remembered.
RESUME_REMEMBERED = "press r: your resume is remembered."
MAIL_LATER = "Mail left for later: e, then Your mail."
MAIL_NAMES = {"gmail": "Gmail", "outlook": "Outlook"}
RESUME_HINT = "PDF, .docx or text · Enter reads it · Esc later"
MASTER_QUESTION = "Where is your master profile? Every skill, tool, role, project and achievement you have: tailored resumes draw from it."
MASTER_HINT = "Markdown, text, YAML, JSON, .docx or PDF · Enter reads it · Esc later"
MASTER_TIP = " Press m to give a master profile of all your skills and experience: tailoring can then bring in more than the CV holds."
MAIL_UNREADABLE = "Only Gmail and Outlook can be read for now; the rest works without."
SENDING = "Applications are being sent: wait for them to finish."
# Shown in place of the list while the key is left for later, and until one is given.
NO_KEY = "AIHawk needs an API key for your AI provider to start. Press k to add it."
NO_RESUME = "No resume yet. Press r and give the file."
NO_JOBS = "No jobs found for these places and days. Press e to change them."
# How long scoring waits after each request that got no answer, in seconds, before it asks again. After the last wait one more
# failure stops it: the person asks again with the right arrow.
RETRY_PAUSES = (15, 30, 60, 120)
# The speed of a download is read from the last half minute of it, and not before it has run this long.
SPEED_SECONDS = 30
SPEED_AFTER = 3
# The colour of a tried job's sign in the list: sent is green, sent but not confirmed is yellow, not sent is red.
MARK_COLOURS = {"submitted": "green", "unconfirmed": "yellow", "refused": "red", "blocked": "red", "failed": "red"}


# AIHawk's own colours: a dark slate with an amber accent, and its light twin. Textual's themes are offered beside them.
HAWK_THEMES = (
    Theme(
        name="hawk", dark=True, primary="#E0A040", secondary="#5FA8D3", accent="#F2C46D", foreground="#D8DEE6",
        background="#13161B", surface="#1B1F26", panel="#222833", success="#5BBF7A", warning="#E3B341", error="#E5534B",
    ),
    Theme(
        name="hawk-light", dark=False, primary="#A8650F", secondary="#1F6FA3", accent="#B5761A", foreground="#1E232B",
        background="#F7F5F0", surface="#FFFFFF", panel="#ECE8DF", success="#2F8A4C", warning="#A87A00", error="#C0392B",
    ),
)
# The preview beside the list shows by itself from this width; p shows it from WIDE_ENOUGH, or hides it.
PREVIEW_FROM = 160
PREVIEW_WIDTH = 46
# How the list can be narrowed by what was done with a job: each choice's key and the words shown.
STATUS_CHOICES = [("all", "Every job"), ("untried", "Not tried yet"), ("selected", "Selected"), ("tried", "Tried (sent or not)")]
STATUS_WORDS = {"untried": "not tried", "selected": "selected", "tried": "tried"}


def lowest_score(answer: str) -> str | None:
    """A score from 1 to 5, decimals allowed; an empty answer shows every score."""
    if not answer:
        return None
    try:
        value = float(answer.replace(",", "."))
    except ValueError:
        return "Type a score from 1 to 5, like 3.5."
    return None if 0 <= value <= 5 else "Type a score from 1 to 5, like 3.5."


class Pages(Rows):
    """The jobs' table, a page at a time. Only the side arrows turn pages: going down or up stays on the page, its last
    row and its first are where it ends."""

    BINDINGS: ClassVar = [Binding("right", "turn(1)", "Page", key_display="← →"), Binding("left", "turn(-1)", show=False)]

    def action_turn(self, step: int) -> None:
        self.app.turn(step)  # type: ignore[attr-defined]


class AIHawk(App[None]):
    TITLE = "AIHawk"
    # The footer of 80 columns has room for the keys only; with the palette's key, it hid Quit.
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Screen { background: $background; }
    #top { height: 1; background: $primary; color: $text; }
    #heading { width: 1fr; padding: 0 1; text-style: bold; }
    #count { width: auto; padding: 0 1; }
    #filters { height: 1; padding: 0 1; background: $boost; color: $accent; display: none; }
    #body { height: 1fr; }
    #jobs { height: 1fr; width: 1fr; }
    #jobs > .datatable--header { text-style: bold; color: $text-muted; background: $panel; }
    #jobs > .datatable--cursor { background: $primary 35%; }
    #preview-box { width: 46; height: 1fr; border-left: tall $primary 50%; padding: 0 1; display: none; }
    #no-key { height: 1fr; content-align: center middle; text-align: center; padding: 0 2; }
    #windows { height: auto; max-height: 10; border-top: solid $primary; padding: 0 1; display: none; }
    #log { height: 5; border-top: solid $primary 50%; padding: 0 1; scrollbar-size-vertical: 0; border-title-color: $text-muted; }
    ModalScreen { align: center middle; background: $background 60%; }
    #dialog { width: 80%; max-width: 100; height: auto; max-height: 85%; padding: 1 2; background: $surface; border: round $primary; border-title-color: $primary; border-title-style: bold; }
    #wide { width: 95%; height: auto; max-height: 85%; padding: 1 2; background: $surface; border: round $primary; border-title-color: $primary; border-title-style: bold; }
    #sent, #choices { height: auto; max-height: 24; }
    #settings { height: auto; max-height: 60vh; }
    #question { text-style: bold; margin-bottom: 1; }
    #doubts { height: auto; margin: 1 0 0 0; color: $warning; }
    #summary { height: auto; max-height: 24; margin: 1 0; }
    #fields { height: auto; max-height: 30; margin: 1 0; }
    #reader { width: 90%; max-width: 110; height: 90%; padding: 1 2; background: $surface; border: round $primary; }
    #reader #question { margin-bottom: 0; }
    #text { height: 1fr; margin: 1 0; }
    #note { margin-top: 1; color: $text; }
    Input { border: tall $primary 40%; }
    Input:focus { border: tall $primary; }
    .hint { color: $text-muted; }
    #problem { color: $error; }
    """
    BINDINGS: ClassVar = [
        # Space and Enter both select: the table's own Enter comes as RowSelected, below. i reads the job.
        Binding("space", "toggle", "Select"),
        Binding("i", "details", "Details"),
        Binding("t", "tailor", "Tailor"),
        # m gives the master profile tailored resumes draw from; out of the footer, which has no room, and named where it helps.
        Binding("m", "master_profile", show=False),
        Binding("a", "apply", "Apply"),
        Binding("s", "sent", "Sent"),
        Binding("o", "open_link", show=False),
        Binding("e", "settings", "Settings"),
        Binding("u", "usage", "Usage"),
        # k is in the footer only while the key is left for later: it brings the choice back.
        Binding("k", "add_key", "Key"),
        # r is in the footer only while there is no resume: it is the next step then, and a key that always shows is noise.
        Binding("r", "give_resume", "Resume"),
        Binding("r", "new_resume", show=False),
        Binding("q", "quit", "Quit"),
        # F5 or Ctrl+R looks for jobs posted since the list was made; f shows the jobs of one application site.
        # After Quit: on a screen of 80 columns the footer has no room for them, and Quit must stay in sight.
        Binding("f5", "refresh_listings", "Refresh"),
        Binding("ctrl+r", "refresh_listings", show=False),
        Binding("f", "filters", "Filter"),
        Binding("question_mark", "help", "Keys", key_display="?"),
        Binding("slash", "search", show=False),
        Binding("x", "clear_filters", show=False),
        Binding("p", "toggle_preview", show=False),
        Binding("ctrl+a", "select_page", show=False),
        # Textual's own Ctrl+C only says "press ctrl+q", and an input under it copies: at any prompt Ctrl+C now leaves.
        Binding("ctrl+c", "leave", show=False, priority=True),
    ]

    def __init__(self, workspace: Path, resume: Path | None = None) -> None:
        super().__init__()
        self.session = Session(workspace)
        self.resume = resume
        # The error of a resume that failed to be read, which the start has told already.
        self.reported: Exception | None = None
        # The file of a resume that failed for the account or the service, not for the file: r asks for it again with its path in.
        self.remembered: Path | None = None
        self.selected: set[str] = set()
        # The pages made so far, each its jobs' ids in the order shown; the page shown; and one asked for before it was ready.
        self.pages: list[list[str]] = []
        self.page = 0
        self.wanted: int | None = None
        # The chunks of the database on this computer, and of how many, while they come; and whether a search has to run
        # again over the chunks come since the last one.
        self.progress: tuple[int, int] | None = None
        self.more_found = False
        # The bytes of the jobs here and the bytes they come to, and when each count was told: the last half minute of them gives
        # the speed. Only one round of scoring runs at a time, whoever asks for it.
        self.bytes: tuple[int, int] = (0, 0)
        self.speed: deque[tuple[float, int]] = deque()
        self.scoring = asyncio.Lock()
        # Whether the person had to wait for the jobs, and was told they are all here; whether the first job was shown.
        self.waited = False
        self.told_ready = False
        self.first_job_shown = False
        # What the log says about scoring that did not go through, which the count of the download must not cover.
        self.stuck = ""
        self.signing_in = False
        # Whether the person left the mail for later in this run: a site's code is asked about once, not at every application.
        self.mail_left = False
        # The question about visa sponsorship, left for later with Esc: not asked again until AIHawk opens again.
        self.rights_left = False
        # The CVs and searches whose earlier scores the person was asked about (settle_rescoring).
        self.rescore_asked: set[str] = set()
        # Whether the mail was asked about at the start of this run: a start made again (a new resume, a setting) does not ask twice.
        self.mail_asked = False
        # Why the key is being asked for again, for the question to say; and whether the start stopped for want of one.
        self.key_problem = ""
        # The batch being sent: each window's job and what it is doing; how many jobs it holds, and how many have ended.
        self.windows: dict[int, tuple[Stored, str]] = {}
        self.batch = (0, 0)
        # One filled form is read at a time; the windows behind it wait their turn.
        self.reviewing = asyncio.Lock()
        self.waiting_for_key = False
        self.restart = False
        self.columns_for = 0
        self.with_location = True
        # The room each of Company, Role and Location has, for the ellipsis where a word is cut.
        self.word_widths: list[int] = [20, 40, 20]
        # The application site the list is narrowed to (a vendor, "other" for a company's own site), or None for every site;
        # the scored jobs on it, best first, as they were when it was chosen; and the page of them shown.
        self.site: str | None = None
        self.view: list[str] = []
        self.view_page = 0
        # The other filters: words to find in the company, role or place; the lowest score shown; what was done with the job
        # (STATUS_CHOICES); and remote jobs only. With any of them, or a site, the list is the view, as with a site alone.
        self.text = ""
        self.min_score: float | None = None
        self.status = "all"
        self.remote = False
        # The preview beside the list: None shows it on a wide screen by itself, True or False as p last said.
        self.preview: bool | None = None

    def compose(self) -> ComposeResult:
        # What is being looked for, and on the right, out of the way, how many jobs the list holds: nothing else about
        # the search is said, the person did not ask how big the database is.
        with Horizontal(id="top"):
            yield Static("AIHawk", id="heading", markup=False)
            yield Static("", id="count", markup=False)
        yield Static("", id="filters", markup=False)
        with Horizontal(id="body"):
            yield Pages(id="jobs", cursor_type="row", zebra_stripes=True)
            with VerticalScroll(id="preview-box"):
                yield Static("", id="preview")
        yield Static("", id="windows", markup=False)
        yield Static(NO_KEY, id="no-key", markup=False)
        # min_width=1: RichLog wraps at 78 columns by default, under its own scrollbar, so the last words were hidden.
        log = Said(id="log", wrap=True, min_width=1, markup=False)
        log.border_title = "Activity"
        yield log
        yield Footer()

    def on_mount(self) -> None:
        for theme in HAWK_THEMES:
            self.register_theme(theme)
        self.use_theme(self.session.config.theme)
        self.query_one(DataTable).focus()
        self.show_heading()
        self.show_key_needed(False)
        self.session.telemetry.started()
        # Said before the person spends an evening choosing jobs they cannot apply to from here.
        self.browser_ready()
        self.start()

    def on_resize(self, event: events.Resize) -> None:
        # The event's size: the app's own still says the old one here, and the columns were cut for the screen before.
        self.fit_columns(event.size.width)

    def use_theme(self, name: str) -> None:
        """The screen's colours, a theme of THEMES; one Textual does not have falls back to AIHawk's own."""
        try:
            self.theme = name if name in THEMES else DEFAULT_THEME
        except Exception:  # noqa: BLE001  A theme this Textual lacks leaves the screen in AIHawk's own colours.
            self.theme = DEFAULT_THEME

    def preview_shown(self, width: int) -> bool:
        """Whether the preview stands beside the list at this width: by itself from PREVIEW_FROM, or from WIDE_ENOUGH when p asked."""
        if self.preview is None:
            return width >= PREVIEW_FROM
        return self.preview and width >= WIDE_ENOUGH

    def fit_columns(self, width: int | None = None) -> None:
        """The columns for this screen's width: all of them from WIDE_ENOUGH up, and below it no location, which the details show.
        The preview, when it shows, takes its share first."""
        width = width or self.size.width
        shown = self.preview_shown(width)
        self.query_one("#preview-box").display = shown
        if shown:
            width -= PREVIEW_WIDTH
        if width == self.columns_for:
            return
        self.columns_for = width
        current = self.current_id()
        table = self.query_one(DataTable)
        table.clear(columns=True)
        self.with_location = width >= WIDE_ENOUGH
        # A column's padding is 2, and the scrollbar takes 2.
        left = width - 2 - 2 * (5 if self.with_location else 4) - 2 - 5
        words = [("Company", left // 4), ("Role", left // 2), ("Location", left // 4)] if self.with_location else [("Company", left // 3), ("Role", left - left // 3)]
        self.word_widths = [size for _, size in words]
        for label, size in (("", 2), ("Score", 5), *words):
            table.add_column(label, key=label or "mark", width=size)
        self.refresh_jobs(current)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # While there is no resume the footer names r, the next step, in place of the keys that act on a list there is not:
        # the other r, the one that always works, is not listed. Both keep working.
        if action == "give_resume":
            return self.session.needs_resume()
        if action == "add_key":
            return self.waiting_for_key
        if action in ("toggle", "details", "apply", "refresh_listings", "filter_site", "filters"):
            return not self.session.needs_resume() and not self.waiting_for_key
        return True

    def on_unmount(self) -> None:
        # Whether the person searched before closing, and where the start was: who leaves, and at which step.
        self.session.telemetry.closed()
        self.session.close()

    # What the person sees.

    def say(self, line: str, again: bool = False, replace: bool = False) -> None:
        """A line in the log. With `again`, it takes the place of the line before it when that was one too: a state that changes
        is one line, not a list. With `replace`, it ends such a state: it takes its place and stays."""
        self.query_one(Said).say(line, again, replace)

    def failed(self, error: Exception, then: str = "", step: str = "press → to go on.") -> None:
        """Says what went wrong, in plain words, and `then`, the next step; for an account that must be mended first, `step` is
        what to press after. A key the AI service refused is forgotten when it came from the file, and asked for again."""
        if not refused(error):
            self.say(f"{errors.explained(error, step)}{then}")
            return
        line = self.session.refuse_key(getattr(error, "llm_provider", "") or None)
        self.say(line)
        if self.session.needs_key():
            # Said in the key question that comes next, which covers the log.
            self.key_problem = line
            self.start()

    def show_heading(self) -> None:
        # A flow that ends while the app quits finds its screen gone: there is no heading left to write to.
        if not self.is_running:
            return
        self.refresh_bindings()
        config = self.session.config
        wanted = config.filters.titles() or "no resume yet"
        self.query_one("#heading", Static).update(" · ".join(part for part in ("AIHawk", wanted, self.places()) if part))

    def places(self) -> str:
        """Where the search looks, for the heading: a city once under its variants (Milan, Milano) and the country after it."""
        filters = self.session.config.filters
        shown: list[str] = []
        for place in dict.fromkeys(filters.locations):
            if not any(known.lower().startswith(place.lower()) or place.lower().startswith(known.lower()) for known in shown):
                shown.append(place)
        return ", ".join(shown[:3])

    def row(self, item: Stored) -> tuple[Text | str, ...]:
        # One sign, or none: selected, or how it went when tried. Why is in the applications, on s.
        selected = item.job.id in self.selected
        mark = Text("●" if selected else SENT_MARKS.get(item.status, ""), style="bold " + ("green" if selected else MARK_COLOURS.get(item.status, "green")))
        score = Text(f"{item.score:.1f}", style=score_colour(item.score)) if item.score is not None else Text("-", style="dim")
        # Text, because a string cell is read as markup, and a posting's words are a source's: "[/x] Engineer" would stop the screen.
        words = (item.job.company, item.job.title, *([item.job.location] if self.with_location else []))
        return (mark, score, *(clipped(word, width) for word, width in zip(words, self.word_widths, strict=False)))

    def refresh_jobs(self, current: str | None = None) -> None:
        """The page shown, as it was made: sorted once, by the fit score, when all of it was scored. A job tried since
        shows its sign, and nothing moves. The cursor stays on the job it was on."""
        table = self.query_one(DataTable)
        current = current or self.current_id()
        items = self.session.store.all()
        by_id = {item.job.id: item for item in items}
        page = [by_id[job_id] for job_id in self.shown_ids() if job_id in by_id]
        table.clear()
        for item in page:
            table.add_row(*self.row(item), key=item.job.id)
        self.show_count()
        if page and not self.first_job_shown:
            # The moment there is something to look at, for how long a person waits to see their first job.
            self.first_job_shown = True
            self.session.telemetry.step("first_jobs")
        ids = [item.job.id for item in page]
        if current in ids:
            table.move_cursor(row=ids.index(current))
        self.show_preview()

    def show_count(self) -> None:
        """On the right of the heading: the page, how many jobs AIHawk looks through, and how many are selected."""
        # The whole database's jobs, not the search's: what AIHawk looks through for the person.
        total = self.session.database_jobs
        found = f"{total:,} job" + ("" if total == 1 else "s") if total else ""
        chosen = f"{len(self.selected)} selected" if self.selected else ""
        if self.narrowed():
            pages = max(1, math.ceil(len(self.view) / PAGE))
            where = f"{self.filter_words()}: page {self.view_page + 1} of {pages}"
            self.query_one("#count", Static).update(" · ".join(part for part in (where, chosen) if part))
            return
        self.query_one("#count", Static).update(" · ".join(part for part in (f"Page {self.page + 1}" if self.pages else "", found, chosen) if part))

    def shown_ids(self) -> list[str]:
        """The ids on the page shown: a page of the site's jobs while the list is narrowed to one, else the page as it was made."""
        if self.narrowed():
            return self.view[self.view_page * PAGE : (self.view_page + 1) * PAGE]
        return self.pages[self.page] if self.pages else []

    def current_id(self) -> str | None:
        table = self.query_one(DataTable)
        if not table.row_count:
            return None
        return table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value

    def current(self) -> Stored | None:
        job_id = self.current_id()
        return self.session.store.get(job_id) if job_id else None

    # The flow: key, resume, find, score.

    @work(exclusive=True, group="flow")
    async def start(self) -> None:
        # A new search is a new list: its pages are made again.
        self.pages, self.page, self.wanted, self.stuck = [], 0, None, ""
        # An error told by an earlier start is not this one's.
        self.reported = None
        self.refresh_jobs()
        session = self.session
        try:
            if session.needs_key() and not await self.ask_key():
                return
            if (self.resume or session.needs_resume()) and not await self.read_resume():
                return
            # The mail is asked about once each time AIHawk opens, until a mailbox is connected, and not later: asked only after a
            # batch, it came when no one was there. One left for later in an earlier run is asked about again.
            if session.mail()[1] not in MAILBOXES and not self.mail_asked:
                self.mail_asked = True
                session.telemetry.step("mail_asked")
                ready = await self.set_up_mail()
                session.telemetry.step("mail_ready" if ready else "mail_later")
                self.mail_left = not ready
            # The jobs scored before, by an earlier search: the first pages, sorted as they are. While the jobs still come
            # there is the one page, the best so far, which each round of scoring makes again.
            scored = [item.job.id for item in session.store.all() if item.score is not None]
            complete = session.library.complete()
            if complete:
                self.pages = [scored[start : start + PAGE] for start in range(0, len(scored), PAGE)]
            else:
                self.pages = [scored[:PAGE]] if scored else []
            self.refresh_jobs()
            # The jobs come in the background, a chunk at a time, the newest first. What is here is searched as soon as there is
            # something, and again after each chunk.
            self.bring_jobs()
            if not complete:
                session.telemetry.step("jobs_downloading")
                self.waited = True
                self.show_progress()
            else:
                session.bring_engine()
            if not session.library.has_postings():
                return
            await session.find()
            await self.score()
        except (ConfigError, DatabaseError) as error:
            self.start_failed(error)
            self.say(f"{error}{self.resume_next()}")
        except Exception as error:  # noqa: BLE001  The screen stays up and says what went wrong, instead of a traceback over it.
            self.start_failed(error)
            if isinstance(error, RateLimitError) and error is self.reported and self.remembered and await self.rate_limit_told(error):
                # The same file, read again as r would after the person gave it: the start is made anew.
                self.resume = self.remembered
                self.start()
            elif self.remembered and account_problem(error):
                self.failed(error, step=RESUME_REMEMBERED)
            else:
                self.failed(error, self.resume_next())
        finally:
            self.show_heading()

    async def rate_limit_told(self, error: Exception) -> bool:
        """Said when reading the resume was refused as too many requests, which the retries did not clear. It stops, and is not
        tried again by itself; Enter reads the resume again, Esc leaves the line that says r does it."""
        telemetry = self.session.telemetry
        telemetry.step("rate_limit_told")
        provider = str(getattr(error, "llm_provider", "") or self.session.config.provider)
        again = await self.push_screen_wait(Confirm(RATE_LIMIT_QUESTION.format(provider=provider_name(provider)), RATE_LIMIT_HINT, link=key_page(provider)))
        telemetry.step("rate_limit_retry" if again else "rate_limit_later")
        return again

    def resume_next(self) -> str:
        """What to press when a start stopped for want of a resume: the file is given again with r, and when it is remembered
        the question has it already."""
        if self.remembered:
            return f" {RESUME_REMEMBERED.capitalize()}"
        return " Press r and give the file again." if self.session.needs_resume() else ""

    def start_failed(self, error: Exception) -> None:
        """A start that ended in an error, told once: a resume that could not be read said so already, with its kind."""
        if error is not self.reported:
            self.session.telemetry.step("start_error", error=error_name(error))

    async def ask_key(self) -> bool:
        """The key asked for and kept; False when the person has none for now. A person with no key first chooses: the sign-up
        page, a key they have, or later. A key that was refused goes straight to the input, with its problem."""
        telemetry = self.session.telemetry
        telemetry.step("key_asked")
        provider = self.session.needs_key() or self.session.config.provider
        if self.key_problem:
            choice = "have"
        else:
            page = key_page(provider)
            choices = KEY_CHOICES if page else KEY_CHOICES[1:]
            address = KEY_CHOICE_ADDRESS.format(page=page) if page else ""
            question = KEY_CHOICE_QUESTION.format(provider=provider_name(provider))
            body = KEY_CHOICE_BODY.format(provider=provider_name(provider), model=self.session.model_for(provider))
            choice = await self.push_screen_wait(Choice(question, body, choices, KEY_CHOICE_HINT, address))
            if choice == "open":
                telemetry.step("key_page_opened")
                webbrowser.open(page)
        key = await self.take_key(provider) if choice in ("open", "have") else None
        if not key:
            telemetry.step("key_missing")
            self.waiting_for_key = True
            self.show_key_needed(True)
            return False
        self.session.save_key(key, provider)
        telemetry.step("key_saved")
        self.waiting_for_key = False
        self.show_key_needed(False)
        # The models in use may come from more than one provider: each one's key is asked for in turn.
        return not self.session.needs_key() or await self.ask_key()

    def show_key_needed(self, needed: bool) -> None:
        """In place of the list, the one thing to do while the key is left for later; k is in the footer meanwhile."""
        if not self.is_running:
            return
        self.query_one("#no-key").display = needed
        self.query_one("#jobs").display = not needed
        self.refresh_bindings()

    def action_add_key(self) -> None:
        self.start()

    async def take_key(self, provider: str) -> str | None:
        """A key the person pasted and the service accepts, or None when they leave the question. A key it refuses is asked for
        again, with why in the question. One it cannot answer for, with no connection, is kept: the check never blocks."""
        while True:
            key = await self.key_prompt(provider)
            if not key:
                return None
            self.say("Checking the key…", again=True)
            if await self.session.key_accepted(key, provider):
                return key
            self.key_problem = KEY_REFUSED.format(provider=provider_name(provider))

    async def read_resume(self) -> bool:
        """The resume given on the command line or asked for, until it is a file, and read; False when the person has none for now."""
        telemetry = self.session.telemetry
        path = self.resume
        if path is None:
            telemetry.step("resume_asked")
        while path is None:
            path = await self.resume_prompt()
            if path is None:
                telemetry.step("resume_missing")
                self.say(NO_RESUME, again=True)
                return False
            if not path.is_file():
                telemetry.step("resume_not_found")
                self.say("No file at that path.")
                path = None
        self.resume = None
        self.say("Reading your resume: about half a minute…", again=True)
        try:
            await self.session.load_resume(path)
        except Exception as error:
            telemetry.step("resume_failed", error=error_name(error), kind=path.suffix.lower())
            self.reported = error
            # A file that is fine, and a key, an account or a service that was not: the same file is tried again with one key press.
            self.remembered = path if account_problem(error) or not_answering(error) or refused(error) else None
            raise
        self.remembered = None
        telemetry.step("resume_read", kind=path.suffix.lower())
        # A new resume is a new search: the jobs of the old one that nobody applied to give way to the new one's.
        self.forget_untried()
        self.show_heading()
        return True

    def forget_untried(self) -> None:
        """The jobs not applied to are dropped, so the list is the new search's alone; what was sent stays."""
        self.session.store.forget_untried()
        self.selected &= {item.job.id for item in self.session.store.all()}

    async def key_prompt(self, provider: str) -> str | None:
        problem, self.key_problem = self.key_problem, ""
        hint = KEY_HINT.format(provider=provider_name(provider), page=key_page(provider) or f"{provider_name(provider)}'s site", variable=key_variable(provider))
        prompt = TextPrompt(KEY_QUESTION.format(provider=provider_name(provider)), placeholder="your key", password=True, hint=hint, problem=problem, link=key_page(provider))
        return await self.push_screen_wait(prompt)

    async def resume_prompt(self) -> Path | None:
        """The file the person names, as a path; None when they name none."""
        def missing(answer: str) -> str | None:
            # In the dialog, which stays open, so that the person sees it: the log is behind it.
            if answer and not self.as_path(answer).is_file():
                self.session.telemetry.step("resume_not_found")
                return "No file at that path."
            return None

        answer = await self.push_screen_wait(
            TextPrompt(RESUME_QUESTION, placeholder=RESUME_PLACEHOLDER, hint=RESUME_HINT, check=missing, value=str(self.remembered) if self.remembered else None)
        )
        return self.as_path(answer) if answer else None

    @staticmethod
    def as_path(answer: str) -> Path:
        """The file an answer names: a file dragged into the window comes with quotes round its path."""
        return Path(answer.strip("\"' ")).expanduser()

    async def score(self, everything: bool = False) -> None:
        """Pages, PAGE jobs each, up to the one after the page shown, and a round of scored jobs no page holds yet in
        reserve: the decision model reads the next round while the person reads, so a page they turn to is there. A round takes it a few
        seconds; until the first jobs are on this computer, the line below counts the chunks coming. A round the AI service
        does not answer is asked again after a pause that grows, and after the last one the person is told how to ask."""
        async with self.scoring:
            await self.read_rounds(everything)

    async def read_rounds(self, everything: bool = False) -> None:
        """The rounds themselves, one at a time. While the jobs still come every job found is read, the best first, and the
        page shown is made again after each round; when they are all here, only as many as the pages need. `everything`:
        every job not read yet, as after a refresh that found new ones, which the jobs scored before would otherwise keep
        off the pages until the person had turned past all of them."""
        session = self.session
        store = session.store
        failures = 0
        while True:
            self.make_pages()
            complete = session.library.complete()
            if not store.with_status("new") or (complete and not everything and len(self.pages) >= self.page + 2 and len(self.spare()) >= AHEAD):
                break
            self.show_progress()
            await self.settle_rescoring()
            try:
                await session.read(self.say)
            except NotAnswering:
                if failures == len(RETRY_PAUSES):
                    self.stuck = "Still no answer. Check your connection, then press → to try again."
                    self.say(self.stuck, again=True)
                    return
                self.stuck = f"The AI service is not answering. Trying again in {RETRY_PAUSES[failures]} seconds…"
                self.say(self.stuck, again=True)
                await asyncio.sleep(RETRY_PAUSES[failures])
                failures += 1
            except Exception as error:
                if not account_problem(error):
                    raise
                # Asking again changes nothing until the account does: the jobs stay as they were, and the person is told what to do.
                self.stuck = explain(error)
                self.say(self.stuck, again=True)
                return
            else:
                failures = 0
                self.stuck = ""
        self.make_pages()
        self.check_empty()

    async def settle_rescoring(self) -> None:
        """Whether jobs scored from an earlier CV or search are scored again, asked once for each CV and search, with what it
        costs. Escape keeps their scores: scoring costs, and nothing is spent without a yes."""
        session = self.session
        now = session.score_basis()
        if now in self.rescore_asked:
            return
        count, cost = session.rescoring()
        if not count:
            return
        self.rescore_asked.add(now)
        price = f"about ${cost:,.2f}" if cost is not None else "an amount AIHawk cannot work out for this model"
        body = RESCORE_BODY.format(model=session.config.decision_model, cost=price)
        choice = await self.push_screen_wait(Choice(RESCORE_QUESTION.format(count=count), body, RESCORE_CHOICES, KEY_CHOICE_HINT))
        session.keep_old_scores = choice != "again"
        self.say(f"Scoring {count:,} jobs again." if choice == "again" else f"Kept the scores of {count:,} jobs.")

    async def read_new(self) -> None:
        """The jobs a search just found are read, unless an application holds the browser: it ends by asking again."""
        if self.applying():
            return
        try:
            await self.score()
        except Exception as error:  # noqa: BLE001  Said on the screen, as in start.
            self.failed(error)

    def check_empty(self) -> None:
        """Says so when the search is over and found no job: not while the jobs are still coming, or some wait to be read."""
        if self.pages or self.session.store.with_status("new") or not self.session.library.complete():
            return
        self.say(NO_JOBS, again=True)

    @work(exclusive=True, group="library")
    async def bring_jobs(self) -> None:
        """The database brought to this computer, the newest jobs first; each chunk that comes is searched."""
        try:
            await self.session.sync(self.chunks_came, self.found_more, self.bytes_came)
        except Stopped:
            pass
        except (LibraryError, DatabaseError) as error:
            self.say(str(error))
        except Exception as error:  # noqa: BLE001  Said on the screen, as in start.
            self.failed(error)
        finally:
            self.progress = None
            if self.is_running:
                self.refresh_jobs()

    def chunks_came(self, done: int, size: int) -> None:
        self.progress = (done, size)
        if not self.is_running:
            return
        if self.session.library.complete() and self.waited and not self.told_ready:
            # The count of the wait gives way: the person sees it is over.
            self.told_ready = True
            self.session.telemetry.step("jobs_ready", chunks=done)
            self.query_one(Said).say("All the jobs are here.", again=True)
            self.session.bring_engine()
        elif not self.session.library.complete():
            # Once all the jobs are here, the scoring says its own progress: a late chunk must not cover "No jobs found".
            self.show_progress()

    def bytes_came(self, done: int, total: int) -> None:
        """How many bytes of the jobs are here, of how many. Told at least every two seconds while a chunk comes."""
        now = time.monotonic()
        self.bytes = (done, total)
        self.speed.append((now, done))
        while len(self.speed) > 2 and now - self.speed[0][0] > SPEED_SECONDS:
            self.speed.popleft()
        if self.is_running and not self.session.library.complete():
            self.show_progress()

    def download_line(self) -> str:
        """The wait for the jobs on one line: how many bytes are here of how many, about how long is left once the speed is
        known, and whether there is something to look at already."""
        done, total = self.bytes
        below = "The first ones are already below." if self.pages and self.pages[0] else "The first ones appear in a moment."
        if not total:
            return f"Getting the jobs, first time only: {int(self.session.library.readiness() * 100)}%. {below}"
        line = f"Getting the jobs, first time only: {done / 1e6:.0f} of {total / 1e6:.0f} MB"
        start, first = self.speed[0] if self.speed else (0.0, 0)
        end, last = self.speed[-1] if self.speed else (0.0, 0)
        if len(self.speed) > 1 and end - start >= SPEED_AFTER and last > first:
            left = (total - done) / ((last - first) / (end - start))
            line += ", less than a minute left" if left <= 60 else f", about {math.ceil(left / 60)} minutes left"
        return f"{line}. {below}"

    def found_more(self) -> None:
        """New jobs on this computer: the search runs again over them, once for however many came while it ran. As soon as
        the first chunk is here, and after each one."""
        if not self.session.library.has_postings():
            return
        self.more_found = True
        if self.is_running and not any(worker.group == "find" and worker.is_running for worker in self.workers):
            self.find_again()

    @work(group="find")
    async def find_again(self) -> None:
        try:
            while self.more_found and self.is_running:
                self.more_found = False
                await self.session.find()
                await self.read_new()
                self.check_empty()
        except DatabaseError as error:
            self.say(str(error))

    def spare(self) -> list[str]:
        """The scored jobs no page holds yet, the best first."""
        paged = {job_id for page in self.pages for job_id in page}
        return [item.job.id for item in self.session.store.all() if item.score is not None and item.job.id not in paged]

    def make_pages(self) -> None:
        """Pages from the jobs scored and not on one, up to the one after the page shown. A page is PAGE of them, sorted
        once; a shorter one only when nothing is left to read. A page the person waited for opens."""
        if not self.session.library.complete():
            self.live_page()
            return
        said = self.query_one(Said)
        while len(self.pages) < self.page + 2:
            spare = self.spare()
            if not spare or (len(spare) < PAGE and self.session.store.with_status("new")):
                return
            self.pages.append(spare[:PAGE])
            number = len(self.pages)
            if self.wanted == number - 1:
                self.wanted = None
                self.page = number - 1
                self.query_one(DataTable).move_cursor(row=0)
            if said.counting or number == 1:
                said.say(f"Page {number} ready.", again=True)
            self.refresh_jobs()

    def live_page(self) -> None:
        """While the jobs still come there is the one page, the best of what is scored so far, and it is made again after each
        round: the rows from the top to the cursor are kept as they are, so what the person is reading does not move; a job they
        selected stays; the rest of the page is the best of the others. What does not fit is in the reserve, for the later
        pages. With the cursor on the first row nothing is kept, and the page is just the best so far."""
        ranked = [item.job.id for item in self.session.store.all() if item.score is not None]
        if not ranked:
            return
        rank = {job_id: number for number, job_id in enumerate(ranked)}
        shown = self.pages[0] if self.pages else []
        table = self.query_one(DataTable)
        # While the list is narrowed to a site, the cursor is on that site's page, not on this one.
        row = table.cursor_row if table.row_count and not self.narrowed() else 0
        held = [job_id for job_id in shown[: row + 1] if job_id in rank] if row > 0 else []
        chosen = [job_id for job_id in self.selected if job_id in rank and job_id not in held]
        taken = {*held, *chosen}
        room = max(PAGE - len(held) - len(chosen), 0)
        page = [*held, *sorted([*chosen, *[job_id for job_id in ranked if job_id not in taken][:room]], key=rank.__getitem__)]
        if self.wanted == 0:
            self.wanted = None
        if page != shown:
            self.pages = [page]
            self.refresh_jobs()
            if not row:
                # A person who has not moved down the page is reading from its top: that is the best job, whichever it is now.
                table.move_cursor(row=0)
            # The line of the wait says there is something to look at.
            self.show_progress()

    def show_progress(self) -> None:
        """The one line that says what is being waited for: the jobs coming, with how far and how long, or the scoring of them,
        which only the first page or one turned to waits on. A scoring that did not go through keeps its own line."""
        said = self.query_one(Said)
        if not self.session.library.complete():
            if not self.stuck:
                said.say(self.download_line(), again=True)
            return
        if self.wanted is None and len(self.pages) > self.page:
            return
        said.say("Reading the jobs against your resume…", again=True)

    def turn(self, step: int) -> None:
        """To the page before or after, on its first row. A page not ready yet opens once it is; the line below says how
        far it is."""
        if self.narrowed():
            # The view's jobs are all scored already: its pages are there, and turning them asks the model for nothing.
            target = self.view_page + step
            if 0 <= target < math.ceil(len(self.view) / PAGE):
                self.view_page = target
                self.refresh_jobs()
                self.query_one(DataTable).move_cursor(row=0)
            elif target > 0:
                self.say(f"No more {self.filter_words()} jobs. Press {'f for every site' if self.only_site() else 'x for every job'}.", again=True)
            return
        target = self.page + step
        if target < 0:
            return
        if not self.pages:
            # No page yet: the arrow asks for the first, which is what the person who sees an empty list is trying.
            target = 0
        elif target >= len(self.pages) and not self.session.library.complete():
            self.say("More pages when all the jobs are here.", again=True)
            return
        if target < len(self.pages):
            self.page = target
            self.wanted = None
            self.refresh_jobs()
            table = self.query_one(DataTable)
            table.move_cursor(row=0)
            self.keep_ahead()
            return
        nothing_left = not self.session.store.with_status("new") and not self.spare()
        # Unless more are on their way: the page opens when the chunks still coming bring its jobs.
        if nothing_left and self.session.library.complete():
            self.say("No more jobs for this search." if self.pages else NO_JOBS, again=not self.pages)
            return
        self.wanted = target
        self.show_progress()
        self.keep_ahead()

    # The keys.

    def action_toggle(self) -> None:
        item = self.current()
        if item is None:
            return
        if item.job.id in self.selected:
            self.selected.discard(item.job.id)
        else:
            self.selected.add(item.job.id)
        table = self.query_one(DataTable)
        table.update_cell(item.job.id, "mark", self.row(item)[0])
        self.show_count()
        # Down a row, and no further: on the page's last row, selecting is not turning the page.
        table.move_cursor(row=min(table.cursor_row + 1, table.row_count - 1))

    @on(DataTable.RowSelected)
    def row_chosen(self) -> None:
        self.action_toggle()

    def action_details(self) -> None:
        """The job under the cursor, as its posting says it."""
        item = self.current()
        if not item:
            return
        if not item.job.description.strip():
            # A job listed before its text was kept with it: the text is in the database on this computer.
            text = self.session.library.descriptions([item.job.url])[0]
            if text:
                self.session.store.set_description(item.job.id, text)
                item = self.session.store.get(item.job.id) or item
        self.push_screen(JobDetails(item, self.session.store.fit(item.job.id), self.session.store.variant(item.job.id)))

    def action_tailor(self) -> None:
        """A resume tailored for the job under the cursor, from the CV's facts alone; it goes with that job's application."""
        item = self.current()
        if item is None:
            return
        if any(worker.group == "tailor" and not worker.is_finished for worker in self.workers):
            self.say("A resume is being tailored already. Wait for it to finish.")
            return
        self.tailor_for(item)

    @work(group="tailor")
    async def tailor_for(self, item: Stored) -> None:
        company = clipped(item.job.company, 40).plain
        mastered = bool(master_text(self.session.config))
        source = "your CV and master profile" if mastered else "your CV"
        self.say(f"Tailoring your resume for {company}: a few drafts, each checked against {source}…")
        try:
            variant = await self.session.tailor(item, self.say)
        except Exception as error:  # noqa: BLE001  Said on the screen, as in start.
            self.failed(error, step="press t to try again.")
            return
        self.say(tailored_line(company, item.score, variant) + ("" if mastered else MASTER_TIP), replace=True)

    def action_master_profile(self) -> None:
        self.give_master()

    @work(exclusive=True, group="master")
    async def give_master(self) -> None:
        """The master profile the person names, read and kept on this computer; tailored resumes draw from it from then on."""
        def missing(answer: str) -> str | None:
            return "No file at that path." if answer and not self.as_path(answer).is_file() else None

        answer = await self.push_screen_wait(TextPrompt(MASTER_QUESTION, placeholder=RESUME_PLACEHOLDER, hint=MASTER_HINT, check=missing))
        if not answer:
            self.say("Your master profile was not changed.")
            return
        try:
            _, found = await asyncio.to_thread(import_master, self.session.config, self.as_path(answer))
        except ConfigError as error:
            self.say(str(error))
            return
        sections = len({item.section for item in found if item.section})
        self.say(f"Master profile kept: {len(found)} lines under {sections} headings. Tailored resumes draw from it now: press t on a job.")

    def action_open_link(self) -> None:
        item = self.current()
        if item:
            webbrowser.open(item.job.url)

    def keep_ahead(self) -> None:
        """The pages and the round in reserve are made, unless a flow is already at it, or an application holds the
        browser. A page turn still queued while the app quits finds the store closed: there is nothing left to score for."""
        if not self.is_running or self.applying() or any(worker.group == "flow" and worker.is_running for worker in self.workers):
            return
        if self.session.store.with_status("new") or self.spare():
            self.more_jobs()

    @work(exclusive=True, group="flow")
    async def more_jobs(self) -> None:
        try:
            await self.score()
        except Exception as error:  # noqa: BLE001  Said on the screen, as in start.
            self.failed(error)
        finally:
            self.show_heading()

    def action_sent(self) -> None:
        if self.applying():
            self.say(SENDING)
            return
        sent = self.session.store.sent()
        if sent:
            self.push_screen(SentList(sent))
        else:
            self.say("No applications yet. Select jobs with space, then press a.")

    def action_usage(self) -> None:
        self.push_screen(UsageView(usage_report(self.session.store)))

    def site_jobs(self, site: str) -> list[str]:
        """The scored jobs whose form is on `site`, the best first. Read from the links the store has: no model is asked."""
        return [item.job.id for item in self.session.store.all() if item.score is not None and site_key(item) == site]

    def action_filter_site(self) -> None:
        self.choose_site()

    @work(exclusive=True, group="site")
    async def choose_site(self) -> None:
        """The list narrowed to one application site, picked from the sites of the scored jobs with how many each has; the
        first answer shows every site again."""
        await self.pick_site()

    async def pick_site(self, apply: bool = True) -> None:
        counts: dict[str, int] = {}
        scored = [item for item in self.session.store.all() if item.score is not None]
        for item in scored:
            counts[site_key(item)] = counts.get(site_key(item), 0) + 1
        if not counts:
            self.say("No scored jobs yet to narrow down.")
            return
        ranked = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0] == "other", pair[0]))
        options = [(ALL_SITES, f"Every site ({len(scored):,})"), *((site, f"{site_name(site)} ({count:,})") for site, count in ranked)]
        now = f"Showing {site_name(self.site)} only." if self.site is not None else "Showing every site."
        choice = await self.push_screen_wait(Choice("Which application site?", now, options, "Enter shows it · Esc keeps the list as it is"))
        if choice is None:
            return
        site = None if choice == ALL_SITES else choice
        if apply:
            self.show_site(site)
        else:
            self.site = site

    def show_site(self, site: str | None) -> None:
        """The list narrowed to `site`, on its first page, or every site again, on the page that was shown."""
        self.site = site
        self.apply_filters(quiet=True)
        if site is None:
            self.say("Showing every site." if not self.narrowed() else f"Showing {len(self.view):,} {self.filter_words()} jobs.", again=True)
        else:
            count = len(self.view)
            self.say(f"Showing {count:,} {self.filter_words()} job{'' if count == 1 else 's'}. Press f for every site.", again=True)

    # Filters: the list narrowed to the scored jobs that pass them all, best first, read from the store with no model asked.

    def narrowed(self) -> bool:
        return self.site is not None or bool(self.text) or self.min_score is not None or self.status != "all" or self.remote

    def only_site(self) -> bool:
        return self.site is not None and not self.text and self.min_score is None and self.status == "all" and not self.remote

    def filter_words(self) -> str:
        """The filters in force, in a few words: Greenhouse · score 3.5+ · "python" · not tried · remote."""
        parts = [site_name(self.site)] if self.site is not None else []
        if self.min_score is not None:
            parts.append(f"score {self.min_score:g}+")
        if self.text:
            parts.append(f'"{self.text}"')
        if self.status != "all":
            parts.append(STATUS_WORDS[self.status])
        if self.remote:
            parts.append("remote")
        return " · ".join(parts)

    def passes(self, item: Stored) -> bool:
        if item.score is None:
            return False
        if self.site is not None and site_key(item) != self.site:
            return False
        if self.min_score is not None and item.score < self.min_score:
            return False
        job = item.job
        if self.text:
            haystack = f"{job.company} {job.title} {job.location}".lower()
            if not all(word in haystack for word in self.text.lower().split()):
                return False
        if self.remote and "remote" not in f"{job.title} {job.location}".lower():
            return False
        tried = item.status in MARK_COLOURS
        if self.status == "untried" and (tried or job.id in self.selected):
            return False
        if self.status == "tried" and not tried:
            return False
        return not (self.status == "selected" and job.id not in self.selected)

    def matching(self) -> list[str]:
        """The scored jobs that pass every filter, the best first."""
        return [item.job.id for item in self.session.store.all() if self.passes(item)]

    def apply_filters(self, quiet: bool = False) -> None:
        """The view made again from the filters, on its first page, and the bar under the heading that names them."""
        narrowed = self.narrowed()
        self.view = self.matching() if narrowed else []
        self.view_page = 0
        bar = self.query_one("#filters", Static)
        bar.update(f"Filtered: {self.filter_words()} · {len(self.view):,} job{'' if len(self.view) == 1 else 's'} · f changes · x clears" if narrowed else "")
        bar.display = narrowed
        self.refresh_jobs()
        self.query_one(DataTable).move_cursor(row=0)
        self.show_preview()
        if not quiet:
            if narrowed:
                count = len(self.view)
                self.say(f"Showing {count:,} job{'' if count == 1 else 's'}: {self.filter_words()}. Press x for every job.", again=True)
            else:
                self.say("Showing every job.", again=True)

    def action_filters(self) -> None:
        self.edit_filters()

    def filter_rows(self) -> list[tuple[str, str, str]]:
        return [
            ("text", "Search", f'"{self.text}"' if self.text else "any company, role or place (/ from the list)"),
            ("min_score", "Lowest score", f"{self.min_score:g}" if self.min_score is not None else "any"),
            ("site", "Application site", site_name(self.site) if self.site is not None else "every site"),
            ("status", "Show", dict(STATUS_CHOICES)[self.status]),
            ("remote", "Remote only", "on" if self.remote else "off"),
            ("clear", "Clear every filter", ""),
        ]

    @work(exclusive=True, group="site")
    async def edit_filters(self) -> None:
        """The filters, one row each: Enter changes a row, Esc applies them and goes back to the list."""
        notes = {
            "text": "Words that must all be in the company, the role or the place. Empty shows every job.",
            "min_score": "Hides jobs scored below this, from 1 to 5. Empty shows every score.",
            "site": "Only the jobs whose form is on one application site, such as Greenhouse or Workday.",
            "status": "Only jobs not tried yet, only the selected ones, or only those tried already.",
            "remote": "Only jobs whose role or place says remote.",
            "clear": "Every filter off: the whole list again.",
        }
        while (choice := await self.push_screen_wait(Settings(self.filter_rows(), title="Filters", notes=notes, hint="Enter changes it · Esc shows the list"))) is not None:
            if choice == "text":
                answer = await self.push_screen_wait(TextPrompt("Find jobs with these words", value=self.text, placeholder="python remote", hint="Enter finds · empty shows every job · Esc goes back", title="Filters"))
                if answer is not None:
                    self.text = answer.strip()
            elif choice == "min_score":
                now = f"{self.min_score:g}" if self.min_score is not None else ""
                answer = await self.push_screen_wait(TextPrompt("Lowest score shown (1 to 5)", value=now, placeholder="3.5", check=lowest_score, hint="Enter saves · empty shows every score · Esc goes back", title="Filters"))
                if answer is not None:
                    self.min_score = float(answer.replace(",", ".")) if answer else None
            elif choice == "site":
                await self.pick_site(apply=False)
            elif choice == "status":
                picked = await self.push_screen_wait(Choice("Which jobs?", "", STATUS_CHOICES, "Enter shows them · Esc goes back"))
                if picked is not None:
                    self.status = picked
            elif choice == "remote":
                self.remote = not self.remote
            elif choice == "clear":
                self.text, self.min_score, self.site, self.status, self.remote = "", None, None, "all", False
        self.apply_filters()

    def action_search(self) -> None:
        self.search()

    @work(exclusive=True, group="site")
    async def search(self) -> None:
        answer = await self.push_screen_wait(TextPrompt("Find jobs with these words", value=self.text, placeholder="python remote", hint="Words in the company, role or place · Enter finds · empty shows every job · Esc goes back"))
        if answer is not None:
            self.text = answer.strip()
            self.apply_filters()

    def action_clear_filters(self) -> None:
        if not self.narrowed():
            self.say("No filters on: this is every job.", again=True)
            return
        self.text, self.min_score, self.site, self.status, self.remote = "", None, None, "all", False
        self.apply_filters()

    def action_select_page(self) -> None:
        """Every job on the page not tried yet selected; when they all are already, none of them."""
        table = self.query_one(DataTable)
        items = [item for job_id in self.shown_ids() if (item := self.session.store.get(job_id)) is not None]
        open_ones = [item.job.id for item in items if item.status not in MARK_COLOURS]
        if not open_ones:
            return
        if all(job_id in self.selected for job_id in open_ones):
            self.selected.difference_update(open_ones)
            self.say(f"Unselected the {len(open_ones)} jobs on this page.", again=True)
        else:
            self.selected.update(open_ones)
            self.say(f"Selected {len(open_ones)} jobs on this page not tried yet. Press a to apply.", again=True)
        for item in items:
            table.update_cell(item.job.id, "mark", self.row(item)[0])
        self.show_count()

    def action_help(self) -> None:
        self.push_screen(Help())

    def action_toggle_preview(self) -> None:
        width = self.size.width
        self.preview = not self.preview_shown(width)
        if self.preview and width < WIDE_ENOUGH:
            self.say(f"The preview needs a window {WIDE_ENOUGH} columns wide or more: i reads the job.", again=True)
        self.columns_for = 0
        self.fit_columns(width)
        self.show_preview()

    @on(DataTable.RowHighlighted, "#jobs")
    def row_highlighted(self) -> None:
        self.show_preview()

    def show_preview(self) -> None:
        """The job under the cursor, beside the list, while the preview shows."""
        if not self.is_running or not self.query_one("#preview-box").display:
            return
        item = self.current()
        if item is None:
            self.query_one("#preview", Static).update(Text("No job here yet.", style="dim"))
            return
        self.query_one("#preview", Static).update(preview_text(item, self.session.store.fit(item.job.id)))

    def action_refresh_listings(self) -> None:
        if self.applying():
            self.say(SENDING)
            return
        if any(worker.group == "refresh" and not worker.is_finished for worker in self.workers):
            self.say("Already looking for new jobs.")
            return
        if not self.session.library.complete():
            self.say("The jobs are still coming: new ones show up as they arrive.")
            return
        self.refresh_listings()

    @work(exclusive=True, group="refresh")
    async def refresh_listings(self) -> None:
        """The job database brought to its newest build (only what changed since the last time is downloaded), searched again,
        and the new jobs scored; then the pages are made again, so each new job stands where its score puts it."""
        session = self.session
        self.say("Looking for new jobs…", again=True)
        before = {item.job.id for item in session.store.all()}
        try:
            await session.sync(self.chunks_came, lambda: None, self.bytes_came)
            found = await session.find()
            await self.score(everything=found > 0)
        except Stopped:
            return
        except (LibraryError, DatabaseError) as error:
            # Kept with its traceback too: a refresh that fails on the person's computer is told to the makers from errors.log.
            errors.record(error)
            self.say(f"The refresh failed: {error} Press F5 to try again; details are in {errors.LOG}.")
            return
        except Exception as error:  # noqa: BLE001  Said on the screen, as in start.
            self.failed(error, " Press F5 to try again.")
            return
        new = len({item.job.id for item in session.store.all()} - before)
        self.pages, self.page, self.wanted = [], 0, None
        self.make_pages()
        if self.narrowed():
            self.view, self.view_page = self.matching(), 0
        self.refresh_jobs()
        self.query_one(DataTable).move_cursor(row=0)
        self.say(f"{new:,} new job{'' if new == 1 else 's'} found." if new else "No new jobs since the last look.", replace=True)
        self.show_heading()

    def setting_rows(self) -> list[tuple[str, str, str]]:
        # What to look for is not here: the titles and their graph come from the resume. A new resume changes them. The rows
        # come in the order of their groups (SETTING_GROUPS).
        config = self.session.config
        vision = {None: "auto: as LiteLLM knows the model", True: "on: the model sees screenshots", False: "off: the model reads the page as text"}
        return [
            ("places", "Where", ", ".join(config.filters.locations)),
            ("exclude", "Leave out", ", ".join(config.filters.exclude)),
            ("max_age_days", "Posted within (days)", str(config.max_age_days)),
            ("auto_approve", "Auto-approve forms", "on: filled forms are sent without review" if config.auto_approve else "off: you review each form"),
            ("review_minutes", "Review wait (minutes)", f"{config.review_minutes}" + (" (sends without asking)" if not config.review_minutes else "")),
            ("strict_answers", "Never guess answers", "on: unanswered required fields stop the form" if config.strict_answers else "off: a plausible answer is given"),
            ("max_browsers", "Windows at once", f"{config.max_browsers} (fewer when memory is low)"),
            ("max_per_site", "Windows on one site", f"{config.max_per_site} (Ashby, Workday, Greenhouse...)"),
            ("headless", "Hide browser windows", "on: applications run with no window" if config.headless else "off: you can watch each window"),
            ("typing_wpm", "Typing pace (wpm)", "0: types at once" if not config.typing_wpm else str(config.typing_wpm)),
            ("short_typing_wpm", "Short field pace (wpm)", str(config.short_typing_wpm)),
            ("max_typed_chars", "Longest typed answer", "no limit" if not config.max_typed_chars else f"{config.max_typed_chars} characters"),
            ("max_form_turns", "Most turns a form", str(config.max_form_turns)),
            ("model", "Forms model", config.model),
            ("quick_model", "Quick model", config.quick_model),
            ("decision_model", "Scoring model", config.decision_model),
            ("vision", "Screenshots to the model", vision[config.vision]),
            ("key", f"{provider_name(config.provider)} key", "saved" if config.api_key() else "none yet"),
            ("resume", "Resume", (self.session.resume_name() or "loaded") if config.cv.is_file() else "none yet"),
            ("answers", "Your answers", str(len(self.own_answers()))),
            ("mail", "Your mail", self.mail_words()),
            ("folder", "Your files", str(config.workspace)),
            ("theme", "Theme", config.theme),
        ]

    def setting_value(self, name: str) -> str:
        """A setting as its question shows it to be changed: the bare value, not the words of its row."""
        config = self.session.config
        if name == "places":
            return ", ".join(config.filters.locations)
        if name == "exclude":
            return ", ".join(config.filters.exclude)
        return str(getattr(config, name))

    def own_answers(self) -> dict[str, str]:
        """The answers that are the person's: AIHawk's own, a password it made and where the mail is, are not for them to read or change."""
        return {name: value for name, value in self.session.store.answers().items() if name not in OWN_ANSWERS}

    def answer_rows(self) -> list[tuple[str, str, str]]:
        """What the forms are told about the person: the answers in the store, and a row to add one."""
        rows = [(f"answer:{name}", name.replace("_", " "), value) for name, value in self.own_answers().items()]
        return [*rows, ("answer:", "Add an answer", "name: value")]

    def action_settings(self) -> None:
        if not self.busy():
            self.settings()

    @work(group="settings")
    async def settings(self) -> None:
        search_again = False
        while (choice := await self.push_screen_wait(Settings(self.setting_rows(), groups=SETTING_GROUPS, notes=SETTING_NOTES))) is not None:
            if choice == "resume":
                self.new_resume()
                return
            if choice == "folder":
                webbrowser.open(self.session.config.workspace.as_uri())
            elif choice == "mail":
                self.mail_left = not await self.set_up_mail()
            elif choice == "answers":
                await self.change_answers()
            elif choice == "key":
                await self.change_key()
            elif choice == "auto_approve":
                await self.toggle_auto_approve()
            elif choice == "headless":
                headless = not self.session.config.headless
                self.session.change_setting("headless", "on" if headless else "off")
                self.say(HEADLESS_ON if headless else "Browser windows are shown again from the next batch.")
            elif choice == "strict_answers":
                strict = not self.session.config.strict_answers
                self.session.change_setting("strict_answers", "on" if strict else "off")
                self.say("Answers are never guessed: a required field your answers do not settle stops the form." if strict else "A plausible answer is given where your answers say nothing.")
            elif choice == "vision":
                order = [None, False, True]
                after = order[(order.index(self.session.config.vision) + 1) % 3]
                self.session.change_setting("vision", {None: "auto", True: "on", False: "off"}[after])
            elif choice == "theme":
                now = self.session.config.theme
                after = THEMES[(THEMES.index(now) + 1) % len(THEMES)] if now in THEMES else THEMES[0]
                self.session.change_setting("theme", after)
                self.use_theme(after)
            else:
                answer = await self.push_screen_wait(
                    TextPrompt(SETTING_QUESTIONS[choice][0], value=self.setting_value(choice),
                               hint="Enter saves · Esc goes back" if choice in LIST_SETTINGS else "Enter saves · empty goes back to the default · Esc goes back",
                               check=SETTING_QUESTIONS[choice][1], joiner=", " if choice in LIST_SETTINGS else " ", title="Settings")
                )
                if answer is not None:
                    try:
                        self.session.change_setting(choice, answer)
                        search_again = search_again or choice in SEARCH_SETTINGS
                        if choice in MODEL_SETTINGS and self.session.needs_key():
                            # A model of a provider with no key yet: the start asks for it once Settings closes.
                            self.restart = True
                    except ConfigError as error:
                        self.say(str(error))
        self.show_heading()
        if search_again:
            self.say("Searching again.")
            self.forget_untried()
            self.start()
        elif self.restart:
            self.restart = False
            self.start()

    async def toggle_auto_approve(self) -> None:
        """Auto-approve turned off at once, and on after one question that says what it means."""
        turning_on = not self.session.config.auto_approve
        if turning_on and not await self.push_screen_wait(Confirm(AUTO_APPROVE_QUESTION, AUTO_APPROVE_HINT)):
            return
        self.session.change_setting("auto_approve", "on" if turning_on else "off")
        self.say("Auto-approve is on: every filled form is sent without review." if turning_on else "Auto-approve is off: you review each filled form.")

    def mail_words(self) -> str:
        email, provider = self.session.mail()
        if provider in MAILBOXES:
            return f"{MAIL_NAMES[provider]}, {email}"
        return "not set up"

    async def set_up_mail(self, question: str = MAIL_QUESTION) -> bool:
        """The mailbox the job sites write to: its address, then the browser open on it for the person to sign in once, and the
        inbox checked. Esc at any point leaves it for later. Whether the inbox was reached."""
        session = self.session
        email, provider = session.mail()
        answer = await self.push_screen_wait(TextPrompt(question, value=email, placeholder="you@gmail.com", hint=MAIL_HINT))
        if not answer or "@" not in answer:
            session.set_mail(email, "later")
            self.say(MAIL_LATER)
            return False
        email = answer.strip()
        provider = mail_provider(email) or (provider if provider in MAILBOXES else "")
        if provider not in MAILBOXES:
            # A company's own address may still be a Gmail or an Outlook inbox: asked once, and left for later when it is not.
            choice = await self.push_screen_wait(TextPrompt(f"Where is {email}?", placeholder="gmail", hint="gmail or outlook · Enter · Esc later"))
            if choice is None:
                session.set_mail(email, "later")
                self.say(MAIL_LATER)
                return False
            provider = choice.strip().lower()
            if provider not in MAILBOXES:
                session.set_mail(email, "later")
                self.say(MAIL_UNREADABLE)
                return False
        session.set_mail(email, provider)
        name = MAIL_NAMES[provider]
        if not self.browser_ready():
            # The mailbox opens in the same browser: said, and the sign-in is left for when it can open.
            return False
        while True:
            self.signing_in = True
            done = True
            try:

                async def wait() -> None:
                    nonlocal done
                    done = await self.push_screen_wait(SignIn(f"The browser opened {name}. Sign in as {email}, then come back to this window and press Enter."))

                reached = await session.sign_in_mail(provider, wait)
            except Exception:  # noqa: BLE001  Said on the screen, as for the other browser openings.
                self.say("The browser did not open. Close other AIHawk windows and try again.")
                return False
            finally:
                self.signing_in = False
            if not done:
                self.say(MAIL_LATER)
                return False
            if reached:
                self.say(f"Signed in to {name}.")
                return True
            if not await self.push_screen_wait(Confirm(f"{name} still shows its sign-in page.", "Enter opens it again · Esc later")):
                self.say(MAIL_LATER)
                return False

    async def change_answers(self) -> None:
        """One answer per row. Enter edits it, an empty value removes it; the last row adds one as `name: value`."""
        store = self.session.store
        while (choice := await self.push_screen_wait(Settings(self.answer_rows(), title="Your answers"))) is not None:
            name = choice.removeprefix("answer:")
            if name:
                value = await self.push_screen_wait(TextPrompt(name.replace("_", " "), value=store.answers().get(name, ""), hint="Enter saves · empty removes it · Esc goes back"))
                if value is not None:
                    store.set_answer(name, value)
            else:
                line = await self.push_screen_wait(TextPrompt("A new answer, as name: value", placeholder="notice period: one month", hint="Enter saves · Esc goes back"))
                if line and ":" in line:
                    new_name, new_value = line.split(":", 1)
                    store.set_answer(new_name.strip().lower().replace(" ", "_"), new_value)
                elif line:
                    self.say("Write it as name: value.")

    async def change_key(self) -> None:
        config = self.session.config
        provider = config.provider
        if config.key_from_environment(provider):
            self.say(f"The key comes from the {key_variable(provider)} variable, which wins over one typed here.")
            return
        key = await self.take_key(provider)
        if key:
            self.session.save_key(key, provider)
            self.show_key_needed(False)
            if self.waiting_for_key:
                # The start stopped for want of a key: with one, it goes on with the resume and the rest.
                self.waiting_for_key = False
                self.restart = True

    def action_leave(self) -> None:
        """Ctrl+C: copies what is selected on the screen and stays, as everywhere else; with nothing selected it leaves."""
        focused = self.focused
        if isinstance(focused, Input) and focused.selected_text:
            # A hidden key is never copied out, and selecting it is not asking to quit.
            if not focused.password:
                focused.action_copy()
            return
        selected = self.screen.get_selected_text()
        if selected:
            self.copy_to_clipboard(selected)
            self.screen.clear_selection()
            self.notify("Copied.", timeout=2)
            return
        self.action_quit()

    def action_new_resume(self) -> None:
        self.new_resume()

    @work(exclusive=True, group="flow")
    async def new_resume(self) -> None:
        path = await self.resume_prompt()
        if path:
            self.resume = path
            self.start()
        else:
            self.say("No resume given." if self.session.needs_resume() else "Your resume was not changed.")

    def action_apply(self) -> None:
        # After `busy`: a sign-in of our own holds the browser's profile, and that is not another window.
        if self.busy() or not self.browser_ready():
            return
        self.apply_selected()

    def browser_ready(self) -> bool:
        """Whether the browser can open here; if not, each cause is said with the one thing to do, and told to the makers by its name."""
        # The profile is asked about only while AIHawk's own browser is not open: then a lock is another window's.
        blockers = browser_blockers(None if self.session.browsers else self.session.config.browser_profile)
        for blocker in blockers:
            self.say(blocker.words)
            self.session.telemetry.step(blocker.name)
        return not blockers

    def busy(self) -> bool:
        """Whether the browser is held, which it says: applications being sent, or a sign-in the person is in the middle of."""
        if self.applying():
            self.say(SENDING)
        elif self.signing_in:
            self.say("Finish signing in first: the browser is open for it.")
        return self.applying() or self.signing_in

    def action_quit(self) -> None:  # type: ignore[override]
        """Leaves; but not while applications are being sent without asking once, since leaving stops them."""
        if self.applying() and not isinstance(self.screen, StopSending):
            self.push_screen(StopSending(), lambda quit: quit and self.exit())
        else:
            self.exit()

    def applying(self) -> bool:
        """Whether an application holds the browser: one running, or one just started and not yet running."""
        return any(worker.group == "apply" and not worker.is_finished for worker in self.workers)

    @work(exclusive=True, group="apply")
    async def apply_selected(self) -> None:
        store = self.session.store
        chosen = [item for item in (store.get(job_id) for job_id in self.selected) if item]
        if not chosen:
            current = self.current()
            chosen = [current] if current else []
        chosen.sort(key=lambda item: -(item.score or 0))
        ready = [item for item in chosen if self.can_send(item)]
        if not ready:
            return
        await self.ask_work_rights()
        if not await self.push_screen_wait(SendBatch(ready, auto=self.session.config.auto_approve, doubts=self.doubts(ready))):
            self.say("Nothing was sent.")
            return
        results = await self.send(ready)
        self.selected -= {item.job.id for item in chosen}
        self.refresh_jobs()
        # How each ended, the last try of each: a job sent again after the mail was signed in counts once.
        ended = {item.job.id: outcome for item, outcome in results}
        unread = [item for item, outcome in results if outcome.needs_mail]
        if unread:
            ended.update({item.job.id: outcome for item, outcome in await self.mail_then_retry(unread)})
        if ended:
            self.say(self.summary(list(ended.values())))
        # The applications used some of what lay ahead: fill it again, as a cursor move would.
        self.keep_ahead()

    def doubts(self, items: list[Stored]) -> dict[str, list[str]]:
        """By job, why it may not be worth sending (see doubts_about). A role counts as sent before by its company and title."""
        def role(job: Job) -> tuple[str, str]:
            return " ".join(job.company.lower().split()), " ".join(job.title.lower().split())

        store = self.session.store
        sent = {role(entry.job) for entry in store.sent() if entry.status in SUBMITTED}
        return {item.job.id: doubts_about(item, store.fit(item.job.id), role(item.job) in sent) for item in items}

    async def ask_work_rights(self) -> None:
        """Whether the person needs visa sponsorship, asked once before the first applications and kept with the answers: the
        forms answer every sponsorship and work authorization question from it, and never guess. Esc leaves it for later; a form
        that then asks such a question stops as missing information."""
        store = self.session.store
        if self.rights_left or NEEDS_SPONSORSHIP in store.answers():
            return
        choice = await self.push_screen_wait(Choice(RIGHTS_QUESTION, RIGHTS_BODY, RIGHTS_CHOICES, KEY_CHOICE_HINT))
        if choice not in ("no", "yes"):
            self.rights_left = True
            self.say(RIGHTS_LATER)
            return
        where = ", ".join(self.session.config.filters.locations[-1:]) or ""
        answer = await self.push_screen_wait(
            TextPrompt(RIGHTS_WHERE, value=where, placeholder="United States", hint="Enter saves · Esc skips")
        )
        store.set_answer(NEEDS_SPONSORSHIP, choice)
        if answer and answer.strip():
            sponsorship = "without visa sponsorship" if choice == "no" else "with visa sponsorship"
            store.set_answer(WORK_AUTHORIZATION, f"Authorized to work in {answer.strip()} {sponsorship}")
        self.say("Saved with your answers: forms answer visa and sponsorship questions from it. Change it in Settings (e).")

    @staticmethod
    def summary(outcomes: list[Outcome]) -> str:
        """One line for the batch: how many were sent, how many sent but not confirmed, how many not sent."""
        sent = sum(outcome.status == "submitted" for outcome in outcomes)
        unsure = sum(outcome.status == "unconfirmed" for outcome in outcomes)
        counts = ((sent, "sent"), (unsure, "sent but not confirmed"), (len(outcomes) - sent - unsure, "not sent"))
        parts = [f"{count} {words}" for count, words in counts if count]
        return f"{', '.join(parts)}. Press s to see {'why' if len(parts) > 1 or not sent else 'them'}."

    def started(self, number: int, total: int, item: Stored, window: int) -> None:
        """A window took a job: the panel over the log shows it, with what it is doing."""
        self.batch = (total, self.batch[1])
        self.windows[window] = (item, FILLING)
        self.show_windows()

    def waiting_note(self, item: Stored, line: str) -> None:
        """What an application waits for, in its window's line: the service asked it to slow down, or the browser is coming. An
        empty line is the work going on again."""
        self.window_doing(item.job.id, line or FILLING)

    def window_doing(self, job_id: str, doing: str) -> None:
        for window, (item, _) in self.windows.items():
            if item.job.id == job_id:
                self.windows[window] = (item, doing)
        self.show_windows()

    def show_windows(self) -> None:
        """The panel of the batch: how far it is, then a line for each open window, with its job and what it is doing."""
        panel = self.query_one("#windows", Static)
        total, done = self.batch
        if not total:
            panel.display = False
            return
        many = len(self.windows) != 1
        head = (
            f"Sending {total} application{'' if total == 1 else 's'}: {done} done, {len(self.windows)} window{'s' if many else ''} open. "
            + ("A few minutes each." if self.session.config.headless else "A few minutes each; you can watch the browser.")
        )
        lines = [head, *(f"{window + 1}  {clipped(item.job.company, 40).plain}: {doing}" for window, (item, doing) in sorted(self.windows.items()))]
        panel.update("\n".join(lines))
        panel.display = True

    def ended(self, item: Stored, outcome: Outcome) -> None:
        """What came of one application, in a line, and the list's sign for it."""
        total, done = self.batch
        self.batch = (total, done + 1)
        self.windows = {window: entry for window, entry in self.windows.items() if entry[0].job.id != item.job.id}
        self.show_windows()
        self.refresh_jobs()
        company = clipped(item.job.company, 40).plain
        if outcome.status in SUBMITTED:
            evidence = " ".join(outcome.proof.evidence.split())
            tail = f" {evidence[:100]}{'…' if len(evidence) > 100 else ''}" if evidence else ""
            self.say(f"{company}: {SENT_WORDS[outcome.status]}.{tail}")
        else:
            self.say(f"{company}: not sent, {why_not_sent(outcome.reason) or 'something went wrong'}.")

    async def send(self, items: list[Stored]) -> list[tuple[Stored, Outcome]]:
        """The applications, each with what came of it; a failure is said on the screen, and the batch stops where it failed."""
        try:
            return await self.session.send(items, self.say, self.started, self.ended, self.waiting_note, self.review)
        except Exception as error:  # noqa: BLE001  Said on the screen, as in start.
            self.failed(error)
            return []
        finally:
            self.windows = {}
            self.batch = (0, 0)
            self.show_windows()
            self.refresh_jobs()

    async def review(self, review: Review) -> Verdict:
        """The filled form, shown before its send click, and what the person says about it. When the wait for an answer runs out
        (the application's own timer cancels this), the form and anything over it leave the screen. With several windows, the
        forms are read one at a time, in the order they were filled; the windows go on with their own forms meanwhile."""
        self.window_doing(review.job_id, WAITING_FOR_REVIEW)
        screen = ReviewForm(review, self.session.config.review_minutes)
        try:
            async with self.reviewing:
                self.window_doing(review.job_id, IN_REVIEW)
                verdict = await self.push_screen_wait(screen)
        except asyncio.CancelledError:
            self.drop(screen)
            raise
        self.window_doing(review.job_id, SENDING if verdict and verdict.action == "send" else FILLING)
        return verdict or Verdict("skip")

    def drop(self, screen: Screen[object]) -> None:
        """Take `screen` off, and whatever was opened over it."""
        while screen in self.screen_stack:
            self.screen.dismiss(None)

    async def mail_then_retry(self, items: list[Stored]) -> list[tuple[Stored, Outcome]]:
        """A site sent a code to the mail and the mailbox was not signed in: the question about it now, the sign-in, then those
        applications again. This is the first place the mail is asked about, since only a code needs it. One left for later is not
        asked again until AIHawk is opened again: the next ones say it and go on."""
        self.say("A site sent you a code by email, and AIHawk cannot read your mailbox yet.")
        if self.mail_left:
            self.say(MAIL_LATER)
            return []
        telemetry = self.session.telemetry
        telemetry.step("mail_asked")
        ready = await self.set_up_mail(MAIL_CODE_QUESTION)
        telemetry.step("mail_ready" if ready else "mail_later")
        self.mail_left = not ready
        return await self.send(items) if ready else []

    def can_send(self, item: Stored) -> bool:
        """Whether the job goes in the batch: all of them, but one already sent."""
        if item.status in SUBMITTED:
            self.say(f"{item.job.company}: {item.job.title}: already sent, skipped.")
            return False
        return True


def site_key(item: Stored) -> str:
    """The application site a job's form is on: its vendor (greenhouse, lever, workday…), or "other" for a company's own."""
    return vendor_of(site_of(item.job.apply_url or item.job.url))


def site_name(site: str) -> str:
    return SITE_NAMES.get(site, site.replace("_", " ").title())
