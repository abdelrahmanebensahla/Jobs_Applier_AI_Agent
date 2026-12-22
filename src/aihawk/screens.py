"""The screens AIHawk opens over its list: a question, the batch to send, what was sent, a job's details, the settings, the
browser left open for a sign-in. Each is self-contained and reports back by what it dismisses with."""

from __future__ import annotations

import html
import math
import re
import time
import webbrowser
from collections.abc import Callable
from datetime import datetime
from typing import Any, ClassVar

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Input, RichLog, Static

from aihawk import clipboard
from aihawk.apply import Review, Verdict, why_not_sent
from aihawk.llm import money
from aihawk.scoring import score as score_of
from aihawk.store import SENT_MARKS, SUBMITTED, Fit, Sent, Stored, Variant, sent_word


class Said(RichLog):
    """The log, written again when its width changes: a line wrapped for a wider log was cut, one for a narrower one left
    the rest of the line empty."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.said: list[str] = []
        self.counting = False
        self.wrapped_for = 0

    def say(self, line: str, again: bool = False, replace: bool = False) -> None:
        """A line at the bottom. With `again`, a count that changes: it takes the place of the count before it, and the
        log keeps one line for it, not one per step. With `replace`, a line that ends a count: it takes the place of the
        count, and stays."""
        if (again or replace) and self.counting and self.said:
            self.said[-1] = line
            self.clear()
            for kept in self.said:
                self.write(kept)
        else:
            self.said.append(line)
            self.write(line)
        self.counting = again

    def on_resize(self, event: events.Resize) -> None:
        width = self.scrollable_content_region.width
        if self.wrapped_for and width != self.wrapped_for:
            self.clear()
            for line in self.said:
                self.write(line)
        self.wrapped_for = width


class Rows(DataTable):
    """A table read row by row: Home and End take the cursor to the first and the last row. DataTable's own Home and End
    only scroll the view, and left the cursor behind, out of sight, where the next arrow brought the view back."""

    BINDINGS: ClassVar = [Binding("home", "scroll_top", show=False), Binding("end", "scroll_bottom", show=False)]

# Below this width there is no room for the location beside the company and the role.
WIDE_ENOUGH = 100
# Under this score of 5, the batch question says so of a job.
LOW_SCORE = 2.0


class PasteInput(Input):
    """An input that pastes what the computer's clipboard holds. Ctrl+V, Shift+Insert and Ctrl+Shift+V read it directly
    (Textual's own Ctrl+V pasted only what was copied inside AIHawk), and a paste the terminal sends keeps every line,
    joined with `joiner`, instead of only its first."""

    BINDINGS: ClassVar = [
        Binding("ctrl+v,shift+insert,ctrl+shift+v", "paste", "Paste", show=False),
        Binding("ctrl+u", "clear_all", "Clear", show=False),
    ]

    def __init__(self, *args: Any, joiner: str = " ", **options: Any) -> None:
        super().__init__(*args, **options)
        self.joiner = joiner

    def put(self, text: str) -> None:
        text = clipboard.cleaned(text, self.joiner)
        if not text:
            return
        start, end = self.selection
        self.replace(text, min(start, end), max(start, end))

    def action_paste(self) -> None:
        self.put(clipboard.read() or self.app.clipboard)

    def action_clear_all(self) -> None:
        self.value = ""

    def _on_paste(self, event: events.Paste) -> None:
        # prevent_default: Input's own handler would run after this one and paste the first line a second time.
        event.prevent_default()
        event.stop()
        self.put(event.text)


def hint_text(hint: str) -> Text:
    """A line of keys, "Enter saves · Esc goes back", with each part's key in bold: the eye finds the key, then reads what it does."""
    text = Text()
    for number, part in enumerate(hint.split(" · ")):
        if number:
            text.append(" · ", style="dim")
        first, _, rest = part.partition(" ")
        if first and len(first) <= 8 and "\n" not in first:
            text.append(first, style="bold")
            text.append(f" {rest}" if rest else "")
        else:
            text.append(part)
    return text


class TextPrompt(ModalScreen[str | None]):
    """One question, one line of answer. Enter answers, Escape skips."""

    BINDINGS: ClassVar = [Binding("escape", "skip", "Skip"), Binding("ctrl+o", "open_link", show=False)]

    def __init__(
        self, question: str, *, placeholder: str = "", password: bool = False, hint: str = "Enter · Esc goes back", value: str | None = None,
        check: Callable[[str], str | None] | None = None, problem: str = "", link: str = "", joiner: str = " ", title: str = "",
    ) -> None:
        super().__init__()
        # What a pasted text's lines are joined with: ", " for a list of places or words, a space for the rest.
        self.joiner = joiner
        # The dialog's frame title, such as "Settings", when the question belongs to a screen behind it.
        self.frame_title = title
        # With a value to change, Enter on an empty line clears it, and only Esc leaves it as it is.
        self.value = value
        self.question = question
        self.placeholder = placeholder
        self.password = password
        self.hint = hint
        # What is wrong with an answer, in a few words, or None when it will do: said in this dialog, which stays open, because
        # the log it would otherwise go to is behind it.
        self.check = check
        # Something already wrong when the question opens, such as the key that was refused and is asked for again.
        self.problem = problem
        # An address Ctrl+O opens in the person's browser, for a question whose answer is got there.
        self.link = link

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog") as dialog:
            dialog.border_title = self.frame_title or None
            yield Static(self.question, id="question", markup=False)
            yield PasteInput(value=self.value or "", placeholder=self.placeholder, password=self.password, id="answer", joiner=self.joiner)
            yield Static("", id="problem", markup=False)
            yield Static(hint_text(self.hint), classes="hint")

    def on_mount(self) -> None:
        if self.problem:
            self.query_one("#problem", Static).update(self.problem)
        self.query_one("#problem").display = bool(self.problem)

    @on(Input.Changed)
    def edited(self) -> None:
        self.query_one("#problem").display = False

    @on(Input.Submitted)
    def answered(self, event: Input.Submitted) -> None:
        answer = event.value.strip()
        if self.check and (problem := self.check(answer)):
            self.query_one("#problem", Static).update(problem)
            self.query_one("#problem").display = True
            return
        self.dismiss(answer if self.value is not None else answer or None)

    def action_skip(self) -> None:
        self.dismiss(None)

    def action_open_link(self) -> None:
        if self.link:
            webbrowser.open(self.link)


class Choice(ModalScreen[str | None]):
    """A question with a few answers to pick from: the arrows move, Enter picks, Escape picks none (None)."""

    BINDINGS: ClassVar = [Binding("escape", "skip", "Later")]

    def __init__(self, question: str, body: str, options: list[tuple[str, str]], hint: str, footnote: str = "") -> None:
        super().__init__()
        self.question = question
        self.body = body
        # Each answer's key, which dismisses the screen, and the words the person reads.
        self.options = options
        self.hint = hint
        # A line under the answers that is always shown, such as an address for a computer where no browser opens.
        self.footnote = footnote

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(self.question, id="question", markup=False)
            yield Static(self.body, markup=False)
            yield Rows(id="choices", cursor_type="row", show_header=False)
            if self.footnote:
                yield Static(self.footnote, classes="hint", markup=False)
            yield Static(hint_text(self.hint), classes="hint")

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_column("Answer", key="answer", width=max(20, *(len(label) for _, label in self.options)) + 2)
        for key, label in self.options:
            table.add_row(Text(label), key=key)
        table.focus()

    @on(DataTable.RowSelected)
    def chosen(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.dismiss(event.row_key.value)

    def action_skip(self) -> None:
        self.dismiss(None)


def doubts_about(item: Stored, fit: Fit | None, sent_before: bool) -> list[str]:
    """Why an application may not be worth sending, in the words of its line: a hard requirement the scoring found unmet, a low
    score, or the same role at the same company already sent. On 2026-12-22, of 296 sent applications 249 had such a requirement,
    seen only by opening each job, and 129 scored under 2."""
    doubts = []
    if fit is not None and fit.blockers:
        doubts.append(f"you may not meet: {', '.join(fit.blockers[:2])}")
    if item.score is not None and item.score < LOW_SCORE:
        doubts.append(f"scores {item.score:.1f} of 5")
    if sent_before:
        doubts.append("this title at this company was already sent")
    return doubts


class SendBatch(ModalScreen[bool]):
    """The one question before anything is sent: these jobs, now. Enter sends them all, Escape cancels."""

    BINDINGS: ClassVar = [Binding("enter", "answer(True)", "Send"), Binding("escape", "answer(False)", "Cancel")]

    def __init__(self, items: list[Stored], auto: bool = False, doubts: dict[str, list[str]] | None = None) -> None:
        super().__init__()
        self.items = items
        # By job, why it may not be worth sending (see doubts_about): said here, the last place to leave one out.
        self.doubts = doubts or {}
        # Whether auto-approve is on: then this is the last question, and it says so.
        self.auto = auto

    def compose(self) -> ComposeResult:
        count = len(self.items)
        lines = []
        for index, item in enumerate(self.items, 1):
            lines.append(f"{index}. {item.job.company}: {item.job.title}")
            if doubts := self.doubts.get(item.job.id):
                lines.append(f"   ! {'; '.join(doubts)}")
        doubted = sum(bool(self.doubts.get(item.job.id)) for item in self.items)
        with Vertical(id="dialog"):
            yield Static(f"Send {count} application{'' if count == 1 else 's'} now?", id="question", markup=False)
            yield Static(
                (
                    "AIHawk fills each company's form in the browser with your resume and your answers (e shows them) and sends it without "
                    "showing it to you first: auto-approve is on (e turns it off). A form it cannot finish stops unsent. A few minutes each."
                    if self.auto
                    else "AIHawk fills each company's form in the browser with your resume and your answers (e shows them), then shows you what it filled in, and nothing is sent until you say so. A few minutes each."
                ),
                classes="hint", markup=False,
            )
            if doubted:
                yield Static(f"{doubted} of {count} may not be worth sending: the lines marked ! say why. Esc goes back to unselect them.", id="doubts", markup=False)
            with VerticalScroll(id="summary"):
                yield Static("\n".join(lines), markup=False)
            yield Footer()

    def action_answer(self, send: bool) -> None:
        self.dismiss(send)


class ReviewForm(ModalScreen[Verdict | None]):
    """A filled form, before anything leaves: every field with what is in it. Enter sends it, c says what to change, s or Esc
    skips it. The browser window shows the same form, and a field changed there by hand is sent as it is."""

    BINDINGS: ClassVar = [
        Binding("enter", "send", "Send"),
        Binding("c", "change", "Change"),
        Binding("s,escape", "skip", "Skip"),
    ]

    def __init__(self, review: Review, minutes: int) -> None:
        super().__init__()
        self.review = review
        self.minutes = minutes

    def compose(self) -> ComposeResult:
        review = self.review
        width = max((len(label) for label, _ in review.fields), default=0)
        width = min(width, 32)
        lines = [f"{label[:width]:<{width}}  {value}" for label, value in review.fields] or ["The page did not list its fields: read the form in the browser window."]
        again = f" (after {review.changes} change{'' if review.changes == 1 else 's'})" if review.changes else ""
        with Vertical(id="wide"):
            yield Static(f"Send this to {review.company}?{again}", id="question", markup=False)
            yield Static(f"{review.title} · {review.url}", classes="hint", markup=False)
            with VerticalScroll(id="fields"):
                yield Static("\n".join(lines), markup=False)
                if review.summary.strip():
                    yield Static(f"\nAIHawk's note: {' '.join(review.summary.split())}", classes="hint", markup=False)
            yield Static(self.hint(), id="left", classes="hint", markup=False)
            yield Footer()

    def left(self) -> int:
        """Whole minutes until the form is skipped unanswered: counted from when it was filled, not from when it came up, since
        forms of other windows may have been read first."""
        if not self.review.until:
            return self.minutes
        return max(math.ceil((self.review.until - time.monotonic()) / 60), 0)

    def hint(self) -> str:
        left = self.left()
        return (
            "Enter sends · c tells AIHawk what to change · s skips. You can also fix a field in the browser window, then press Enter. "
            f"Unanswered, it is skipped in {left} minute{'' if left == 1 else 's'}."
        )

    def on_mount(self) -> None:
        self.set_interval(15, self.tick)

    def tick(self) -> None:
        self.query_one("#left", Static).update(self.hint())

    def action_send(self) -> None:
        self.dismiss(Verdict("send"))

    def action_skip(self) -> None:
        self.dismiss(Verdict("skip"))

    def action_change(self) -> None:
        def asked(change: str | None) -> None:
            if change and change.strip():
                self.dismiss(Verdict("change", change.strip()))

        self.app.push_screen(
            TextPrompt("What should change on this form?", placeholder="salary expectation: 120000", hint="Enter asks AIHawk to change it · Esc goes back"),
            asked,
        )


def short(text: str) -> str:
    return " ".join(text.split())[:110]


def when_short(when: str) -> str:
    """A time as a person reads it, on their own clock: 2026-11-05 10:00. One the store wrote in UTC is converted; one with no zone is as it is."""
    try:
        moment = datetime.fromisoformat(when)
    except ValueError:
        return when[:16].replace("T", " ")
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    return moment.strftime("%Y-%m-%d %H:%M")


def status_words(item: Sent) -> str:
    """How it went, with the sign the list gives it: ✓ sent and confirmed, ? sent but not confirmed, ✗ not sent and why."""
    words = sent_word(item) if item.status in SUBMITTED else why_not_sent(item.reason) or "not sent"
    return f"{SENT_MARKS.get(item.status, '')} {words}".strip()


def clipped(text: str, width: int) -> Text:
    """A cell's text that fits its column, with an ellipsis where it is cut: the table would cut it mid-word without one."""
    cell = Text(" ".join(text.split()), no_wrap=True)
    cell.truncate(max(width, 1), overflow="ellipsis")
    return cell


# Above the note drafted for the recruiter, in an application's details.
OUTREACH_HEADING = "Note to the recruiter, drafted for you to send (AIHawk never sends it, press c to copy)"
NO_OUTREACH = "No note to the recruiter was drafted for this one: the model gave no usable answer."


# The sent list's status column: the longest of the words that fit, the rest is in the details.
STATUS_WIDTH = 28


class SentList(ModalScreen[None]):
    """Every job tried, the newest first. Enter opens one in full."""

    BINDINGS: ClassVar = [Binding("escape,q,s", "close", "Back")]

    def __init__(self, items: list[Sent]) -> None:
        super().__init__()
        self.items = items

    def compose(self) -> ComposeResult:
        with Vertical(id="wide"):
            yield Static("Applications", id="question", markup=False)
            yield Rows(id="sent", cursor_type="row")
            yield Static("Enter opens one · Esc goes back", classes="hint")

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        # What is left beside the time and the status, inside this screen's 95% and its padding, goes to the words. What
        # the page said is in each one's details: cut to a column, it was half a sentence.
        wide = self.app.size.width >= WIDE_ENOUGH
        left = int(self.app.size.width * 0.95) - 8 - 2 * (4 if wide else 3) - 16 - STATUS_WIDTH
        words = [("Company", left * 2 // 5), ("Role", left - left * 2 // 5)] if wide else [("Company", left)]
        widths = (16, *(width for _, width in words), STATUS_WIDTH)
        for (label, width) in zip(("When", *(label for label, _ in words), "Status"), widths, strict=True):
            table.add_column(label, key=label, width=width)
        for item in self.items:
            cells = (when_short(item.when), item.job.company, *([item.job.title] if wide else []), status_words(item))
            table.add_row(*(clipped(cell, width) for cell, width in zip(cells, widths, strict=True)), key=item.job.id)
        table.focus()

    @on(DataTable.RowSelected)
    def chosen(self, event: DataTable.RowSelected) -> None:
        # Stopped here: the same event would reach the app and open the main list's job as well.
        event.stop()
        item = next(item for item in self.items if item.job.id == event.row_key.value)
        self.app.push_screen(SentDetails(item))

    def action_close(self) -> None:
        self.dismiss(None)


class UsageView(ModalScreen[None]):
    """The tokens and the cost of the model calls, from the ledger (aihawk.usage)."""

    BINDINGS: ClassVar = [Binding("escape,enter,q,u", "close", "Back")]

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text("Tokens and cost"), id="question")
            with VerticalScroll(id="summary"):
                yield Static(Text(self.text))
            yield Footer()

    def action_close(self) -> None:
        self.dismiss(None)


class SentDetails(ModalScreen[None]):
    BINDINGS: ClassVar = [Binding("escape,enter,q", "close", "Back"), Binding("c", "copy", "Copy note")]

    def __init__(self, item: Sent) -> None:
        super().__init__()
        self.item = item

    def compose(self) -> ComposeResult:
        # How it went, in a person's words: what the form was filled with and the page's files stay in the store.
        item = self.item
        sent = item.status in SUBMITTED
        lines = [f"{sent_word(item).capitalize() if sent else 'Not sent'} · {when_short(item.when)}"]
        if not sent and (why := why_not_sent(item.reason)):
            lines.append(why[0].upper() + why[1:] + ".")
        if item.status == "unconfirmed":
            lines.append("The page did not confirm it. Check your email, or the company's site, to be sure.")
        if item.proof.evidence:
            lines.append(f"The page said: {item.proof.evidence}")
        elif not sent and item.note and item.note != why_not_sent(item.reason):
            # What the form did say, in its own words; a sent one's note is what its form was filled with.
            lines.append(item.note)
        if item.cost is not None:
            lines.append(f"Cost: {money(item.cost)}")
        if item.outreach:
            # Drafted for the person to send, never sent by AIHawk: it is also in applied.csv.
            lines += ["", f"{OUTREACH_HEADING}:", "", item.outreach]
        elif sent:
            lines += ["", NO_OUTREACH]
        with Vertical(id="dialog"):
            yield Static(Text(item.job.title), id="question")
            yield Static(Text(" · ".join(part for part in (item.job.company, item.job.location) if part)), classes="hint")
            with VerticalScroll(id="summary"):
                yield Static(Text("\n".join(lines)))
            yield Footer()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return bool(self.item.outreach) if action == "copy" else True

    def action_copy(self) -> None:
        self.app.copy_to_clipboard(self.item.outreach)
        self.notify("Note copied. AIHawk does not send it: paste it into your email or LinkedIn.")

    def action_close(self) -> None:
        self.dismiss(None)


def readable(text: str) -> str:
    """A posting's text as a person reads it. Sources write HTML, some of it escaped once or twice over: here it is
    paragraphs and bullets, with no tag left."""
    for _ in range(3):
        if not re.search(r"&(amp;)*lt;/?[a-zA-Z]", text):
            break
        text = html.unescape(text)
    text = re.sub(r"(?is)<(script|style)\b.*?</\1\s*>", "", text)
    text = re.sub(r"(?i)<li\b[^>]*>", "\n• ", text)
    text = re.sub(r"(?i)<br\b[^>]*>", "\n", text)
    text = re.sub(r"(?i)</?(p|div|h[1-6]|ul|ol|table|tr|section|article|header|footer|blockquote)\b[^>]*>", "\n\n", text)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    lines: list[str] = []
    for line in (" ".join(line.split()) for line in text.splitlines()):
        # One empty line between paragraphs, never two.
        if line or (lines and lines[-1]):
            lines.append(line)
    return "\n".join(lines).strip()


def fit_words(score: float | None, fit: Fit) -> str:
    """What the fit says, one line a kind: the score, then what matches, what is missing, and what rules the job out."""
    lines = [f"Fit {score:.1f} of 5" if score is not None else f"Fit {round(fit.certainty * 100)}%"]
    for label, words in (("Matches", fit.matched), ("Missing", fit.missing), ("Blockers", fit.blockers)):
        if words:
            lines.append(f"{label}: {', '.join(words)}")
    return "\n".join(lines)


def tailored_words(variant: Variant) -> str:
    """What the resume tailored for the job came to, and where it is."""
    if variant.base:
        return f"Tailored resume: no draft kept to your CV's facts, so your own CV goes with this job. {len(variant.refused)} claims refused."
    fit = f", fit {score_of(variant.fit.certainty):.1f} of 5" if variant.fit else ""
    return f"Tailored resume{fit}, sent with this job: {variant.pdf}"


def tailored_line(company: str, before: float | None, variant: Variant) -> str:
    """One line for the log when a resume is tailored: the fit before and after, and that it goes with the job."""
    if variant.base:
        return f"{company}: no draft kept to your CV's facts, so your own CV goes with it. Press i to see why."
    after = f"{score_of(variant.fit.certainty):.1f}" if variant.fit else "not scored"
    was = f"{before:.1f} → " if before is not None else ""
    return f"{company}: resume tailored, fit {was}{after}. It goes with this application. Press i to see it."


class JobDetails(ModalScreen[None]):
    """The job as its posting says it: the role, the company, where, and the posting's text. Nothing else."""

    BINDINGS: ClassVar = [
        Binding("space,enter", "select", "Select", key_display="space"),
        Binding("escape,i,q", "close", "Back", key_display="esc"),
        Binding("o", "open_link", "Open the posting"),
    ]

    def __init__(self, item: Stored, fit: Fit | None = None, variant: Variant | None = None) -> None:
        super().__init__()
        self.item = item
        self.fit = fit
        self.variant = variant

    def compose(self) -> ComposeResult:
        job = self.item.job
        with Vertical(id="reader"):
            yield Static(Text(job.title), id="question")
            yield Static(Text(" · ".join(part for part in (job.company, job.location) if part)), classes="hint")
            if self.fit is not None:
                yield Static(Text(fit_words(self.item.score, self.fit)), id="fit", classes="hint")
            if self.variant is not None:
                yield Static(Text(tailored_words(self.variant)), id="tailored", classes="hint")
            with VerticalScroll(id="text"):
                yield Static(Text(readable(job.description) or "This posting has no description. You can still apply: the form is filled from your resume."))
            yield Footer()

    def on_mount(self) -> None:
        # The arrows and Page Down read the text.
        self.query_one("#text").focus()

    def action_close(self) -> None:
        self.dismiss(None)

    def action_select(self) -> None:
        self.dismiss(None)
        self.app.action_toggle()  # type: ignore[attr-defined]

    def action_open_link(self) -> None:
        webbrowser.open(self.item.job.url)


class Settings(ModalScreen[str | None]):
    """Everything that can be changed, one row each, in groups. Enter changes the row, Esc goes back. The line under the
    table says what the highlighted row does."""

    BINDINGS: ClassVar = [Binding("escape,q,e", "close", "Back")]

    def __init__(
        self, rows: list[tuple[str, str, str]], title: str = "Settings", groups: dict[str, str] | None = None,
        notes: dict[str, str] | None = None, hint: str = "Enter changes it · Esc goes back",
    ) -> None:
        super().__init__()
        self.rows = rows
        self.title_text = title
        # The group each row's key is in, named on the group's first row; and what each row does, said under the table.
        self.groups = groups or {}
        self.notes = notes or {}
        self.hint = hint

    def compose(self) -> ComposeResult:
        with Vertical(id="wide") as frame:
            frame.border_title = self.title_text
            yield Rows(id="settings", cursor_type="row", show_header=False)
            yield Static("", id="note", classes="hint", markup=False)
            yield Static(hint_text(self.hint), classes="hint")

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        grouped = bool(self.groups)
        group_width = max((len(name) for name in self.groups.values()), default=0) + 2 if grouped else 0
        what = max(22, *(len(label) + 2 for _, label, _ in self.rows)) if self.rows else 22
        what = min(what, 30)
        room = max(20, int(self.app.size.width * 0.95) - 8 - 4 - what - (group_width + 2 if grouped else 0))
        if grouped:
            table.add_column("Group", key="group", width=group_width)
        table.add_column("What", key="what", width=what)
        table.add_column("Now", key="now", width=room)
        last = None
        for key, label, now in self.rows:
            cells: list[Text] = []
            if grouped:
                group = self.groups.get(key, "")
                cells.append(Text(group if group != last else "", style="bold"))
                last = group
            cells += [Text(label), clipped(now, room)]
            table.add_row(*cells, key=key)
        table.focus()

    @on(DataTable.RowHighlighted)
    def highlighted(self, event: DataTable.RowHighlighted) -> None:
        event.stop()
        note = self.query_one("#note", Static)
        words = self.notes.get(str(event.row_key.value), "")
        note.update(words)
        note.display = bool(words)

    @on(DataTable.RowSelected)
    def chosen(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.dismiss(event.row_key.value)

    def action_close(self) -> None:
        self.dismiss(None)


# The keys of the main list, for the help screen (?): what each one does, in the order a person meets them.
HELP_KEYS = (
    ("Moving", (
        ("↑ ↓", "move through the jobs on the page"), ("← →", "the page before or after"), ("Home End", "first or last job on the page"),
    )),
    ("Choosing", (
        ("space Enter", "select the job, or unselect it"), ("Ctrl+A", "select every job on the page not tried yet, or none"),
        ("i", "read the posting, with its fit"), ("o", "open the posting in your browser"), ("t", "tailor your resume to the job"),
        ("a", "apply to the selected jobs"),
    )),
    ("Narrowing", (
        ("/", "search the jobs by company, role or place"), ("f", "filters: score, site, status, remote, search"),
        ("x", "clear every filter"), ("F5", "look for jobs posted since"),
    )),
    ("Seeing", (
        ("p", "show or hide the job preview beside the list"), ("m", "give a master profile that tailored resumes draw from"), ("s", "the applications sent and why others were not"),
        ("u", "tokens and cost"), ("e", "settings, your answers, mail, key and theme"),
    )),
    ("Typing", (
        ("Ctrl+V", "paste from your clipboard in any field (also Shift+Insert)"), ("Ctrl+U", "clear the field"),
        ("Ctrl+C", "copy what is selected; with nothing selected, quit"),
    )),
)


class Help(ModalScreen[None]):
    """Every key of the list, grouped. Any of Esc, q or ? closes it."""

    BINDINGS: ClassVar = [Binding("escape,q,question_mark,enter", "close", "Back")]

    def compose(self) -> ComposeResult:
        text = Text()
        for number, (group, keys) in enumerate(HELP_KEYS):
            if number:
                text.append("\n")
            text.append(f"{group}\n", style="bold underline")
            for key, what in keys:
                text.append(f"  {key:<12}", style="bold")
                text.append(f"{what}\n")
        with Vertical(id="dialog") as frame:
            frame.border_title = "Keys"
            with VerticalScroll(id="summary"):
                yield Static(text)
            yield Static(hint_text("Esc goes back"), classes="hint")

    def action_close(self) -> None:
        self.dismiss(None)


def preview_text(item: Stored, fit: Fit | None, width: int = 60) -> Text:
    """The job under the cursor, beside the list: role, company, place, the fit in colour, and the start of the posting."""
    job = item.job
    text = Text()
    text.append(" ".join(job.title.split()) + "\n", style="bold")
    text.append(" · ".join(part for part in (" ".join(job.company.split()), " ".join(job.location.split())) if part) + "\n", style="dim")
    if item.score is not None:
        text.append("\n")
        text.append(f"{item.score:.1f}", style=f"bold {score_colour(item.score)}")
        text.append(" of 5  ")
        text.append(score_bar(item.score), style=score_colour(item.score))
        text.append("\n")
    if item.status in SENT_MARKS:
        text.append(f"{SENT_MARKS[item.status]} tried: s shows how it went\n", style="dim")
    if fit is not None:
        for label, words, style in (("Matches", fit.matched, "green"), ("Missing", fit.missing, "yellow"), ("Blockers", fit.blockers, "red")):
            if words:
                text.append(f"\n{label}: ", style=f"bold {style}")
                text.append(", ".join(words[:8]) + ("…" if len(words) > 8 else ""))
        text.append("\n")
    body = readable(job.description)
    if body:
        lines = body.splitlines()
        shown = "\n".join(lines[:40])
        text.append("\n" + shown[:2400])
        if len(lines) > 40 or len(shown) > 2400:
            text.append("\n… i reads the rest", style="dim")
    return text


def score_colour(score: float) -> str:
    """Green for a strong fit, yellow for a fair one, dim for the rest: the eye finds the good ones down the column."""
    return "green" if score >= 4 else "yellow" if score >= 3 else "bright_black"


def score_bar(score: float, cells: int = 5) -> str:
    """The score as a bar of `cells`, filled to how far it is from 1 to 5."""
    filled = max(0, min(cells, int((score - 1) / 4 * cells + 0.5)))
    return "▰" * filled + "▱" * (cells - filled)


class SignIn(ModalScreen[bool]):
    """The browser window is open for the person to sign in. Nothing is typed for them; Enter here says they are done, Escape
    says later, as it does at every other question."""

    BINDINGS: ClassVar = [Binding("enter", "done(True)", "Done"), Binding("escape", "done(False)", "Later")]

    def __init__(self, text: str, hint: str = "Enter when you see your inbox · Esc later") -> None:
        super().__init__()
        self.text = text
        self.hint = hint

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(self.text, id="question", markup=False)
            yield Static(hint_text(self.hint), classes="hint")

    def action_done(self, done: bool) -> None:
        self.dismiss(done)


class Confirm(ModalScreen[bool]):
    """A question with no answer to type: Enter says yes, Escape says no. With a link, Ctrl+O opens it."""

    BINDINGS: ClassVar = [Binding("enter", "answer(True)", "Yes"), Binding("escape", "answer(False)", "No"), Binding("ctrl+o", "open_link", show=False)]

    def __init__(self, question: str, hint: str, link: str = "") -> None:
        super().__init__()
        self.question = question
        self.hint = hint
        # An address Ctrl+O opens in the person's browser, for a question whose answer is got there.
        self.link = link

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(self.question, id="question", markup=False)
            yield Static(hint_text(self.hint), classes="hint")

    def action_answer(self, yes: bool) -> None:
        self.dismiss(yes)

    def action_open_link(self) -> None:
        if self.link:
            webbrowser.open(self.link)


class StopSending(Confirm):
    """Asked once when the person leaves while applications are being sent: leaving stops them."""

    def __init__(self) -> None:
        super().__init__("Applications are being sent. Quit and stop them?", "Enter quits · Esc goes back")
