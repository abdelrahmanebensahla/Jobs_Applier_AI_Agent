"""The browser server, typing at the person's chosen pace.

invisible-playwright-mcp types every key at a human rhythm drawn once per session (its TypingPersona: how long a key stays
down, the gap before the next one, how often the typist stops to think). That hand averages about three characters a second,
some 35 words a minute, and the server has no setting for it: a fixed `delay` would give every key the same gap, which is
the flat rhythm a page reads as a machine.

So this starts the same server with the persona scaled, nothing else changed. The pace moves to `AIHAWK_TYPING_WPM` words a
minute (five characters a word), and the shape stays the session's own: the spread of every draw, the faster key when the
hands alternate, the slower one on a repeated key, the stops to think. A key stays down a little shorter and the gaps
shrink the rest of the way, as they do for a faster typist.
"""

from __future__ import annotations

import dataclasses
import os
import sys
from typing import Any

WPM_VARIABLE = "AIHAWK_TYPING_WPM"
# Set to 1: every key goes in at once, a couple of milliseconds apart, with no rhythm and no stops to think.
INSTANT_VARIABLE = "AIHAWK_INSTANT_TYPING"
# The hold and the gap of each key typed at once, in milliseconds: one key after another, but some hundred a second.
INSTANT_MS = 2.0
SHORT_WPM_VARIABLE = "AIHAWK_SHORT_TYPING_WPM"
# A text this long or shorter is a short field: a name, an email, a phone number, a link, a city, a number.
SHORT_CHARS = 60
CHARS_PER_WORD = 5
# Ordinary prose, with capitals, digits and punctuation, to measure a persona's own pace on.
SAMPLE = (
    "I am applying for the Senior Data Engineer role. Over the last 4 years I built pipelines in Python and SQL that moved "
    "about 2 TB a day, cut the nightly batch from 6 hours to 50 minutes, and kept the reports on time for 30 teams. "
    "I would be glad to talk about how that work fits yours. Thank you for reading, and have a good week!"
)
# Several plans of the sample, so one unlucky run of stops to think does not set the pace.
ROUNDS = 8


def mean_ms_per_char(persona: Any, plan_typing: Any) -> tuple[float, float]:
    """The persona's average time a key stays down and average gap after it, in milliseconds per character."""
    dwell = gap = 0.0
    count = 0
    for nonce in range(ROUNDS):
        for down, after in plan_typing(SAMPLE, persona, nonce=10_000 + nonce):
            dwell += down
            gap += after
            count += 1
    return dwell / count, gap / count


def paced(persona: Any, wpm: int, plan_typing: Any) -> Any:
    """`persona` typing at `wpm` words a minute on average, its rhythm otherwise its own.

    Every draw is its median times a random factor, so scaling a median scales that part of the time exactly. The key's
    hold takes the square root of the change, to stay in the range people hold keys for; the gaps and the stops to think
    take whatever is left to reach the pace.
    """
    dwell, gap = mean_ms_per_char(persona, plan_typing)
    target = 60_000 / (wpm * CHARS_PER_WORD)
    hold = (target / (dwell + gap)) ** 0.5
    rest = max(target - dwell * hold, 1.0) / gap if gap else 1.0
    return dataclasses.replace(
        persona,
        dwell_median_ms=persona.dwell_median_ms * hold,
        shift_lead_median_ms=persona.shift_lead_median_ms * hold,
        shift_lag_median_ms=persona.shift_lag_median_ms * hold,
        gap_median_ms=persona.gap_median_ms * rest,
        hesitation_median_ms=persona.hesitation_median_ms * rest,
    )


def set_pace(wpm: int) -> bool:
    """Make every typing persona the server draws type at `wpm`. False, and the engine's own pace, if its shape changed."""
    try:
        from invisible_core.juggler import _behaviour

        drawn = _behaviour.TypingPersona.from_seed
        check = paced(drawn(1), wpm, _behaviour.plan_typing)
    except Exception as error:  # noqa: BLE001 - a newer engine keeps its own pace rather than not starting
        print(f"aihawk: typing stays at the browser's own pace, its typing hand could not be changed: {error!r}", file=sys.stderr)
        return False
    del check

    def from_seed(cls: type, seed: int) -> Any:
        return paced(drawn(seed), wpm, _behaviour.plan_typing)

    _behaviour.TypingPersona.from_seed = classmethod(from_seed)  # type: ignore[method-assign, assignment]
    return True


def quicker(plan: list[tuple[float, float]], wpm: int) -> list[tuple[float, float]]:
    """A short text's plan at `wpm` on average, if that is faster than the plan: what a person types every day, from memory,
    goes faster than prose. Each key's hold shrinks by the square root of the change and each gap takes the rest, so the
    rhythm of the plan, its uneven gaps and its pauses, stays as it was drawn."""
    if not plan:
        return plan
    held = sum(down for down, _ in plan)
    waited = sum(after for _, after in plan)
    target = 60_000 / (wpm * CHARS_PER_WORD) * len(plan)
    if held + waited <= target:
        return plan
    change = target / (held + waited)
    hold = change**0.5
    rest = max(target - held * hold, 0.0) / waited if waited else 1.0
    return [(down * hold, after * rest) for down, after in plan]


def set_short_pace(wpm: int) -> bool:
    """Make every text of SHORT_CHARS or fewer the server types go at `wpm`. False, and one pace for all, if its shape changed."""
    try:
        from invisible_core.juggler import _behaviour

        planned = _behaviour.plan_typing
        quicker(planned("Ada Rossi", _behaviour.TypingPersona.from_seed(1)), wpm)
    except Exception as error:  # noqa: BLE001 - a newer engine types short fields like the rest rather than not starting
        print(f"aihawk: short fields are typed at the same pace as the rest, the typing plan could not be changed: {error!r}", file=sys.stderr)
        return False

    def plan_typing(text: str, persona: Any, *args: Any, **kwargs: Any) -> Any:
        plan = planned(text, persona, *args, **kwargs)
        return quicker(plan, wpm) if len(text) <= SHORT_CHARS else plan

    _behaviour.plan_typing = plan_typing
    return True


def instant(plan: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """A plan with every key held and followed by INSTANT_MS: the same keys, as fast as the page takes them."""
    return [(INSTANT_MS, INSTANT_MS) for _ in plan]


def set_instant() -> bool:
    """Make every text the server types go in at once. False, and the engine's own pace, if its shape changed."""
    try:
        from invisible_core.juggler import _behaviour

        planned = _behaviour.plan_typing
        instant(planned("Ada Rossi", _behaviour.TypingPersona.from_seed(1)))
    except Exception as error:  # noqa: BLE001 - a newer engine types at its own pace rather than not starting
        print(f"aihawk: typing stays at the browser's own pace, the typing plan could not be changed: {error!r}", file=sys.stderr)
        return False

    def plan_typing(text: str, persona: Any, *args: Any, **kwargs: Any) -> Any:
        return instant(planned(text, persona, *args, **kwargs))

    _behaviour.plan_typing = plan_typing
    return True


def wpm_from_environment(variable: str = WPM_VARIABLE) -> int:
    try:
        return max(int(os.environ.get(variable, "0")), 0)
    except ValueError:
        return 0


def main() -> None:
    if os.environ.get(INSTANT_VARIABLE) == "1":
        set_instant()
    elif wpm := wpm_from_environment():
        set_pace(wpm)
    if os.environ.get(INSTANT_VARIABLE) != "1" and (short := wpm_from_environment(SHORT_WPM_VARIABLE)):
        set_short_pace(short)
    from invisible_playwright_mcp.cli import main as serve

    serve()


if __name__ == "__main__":
    main()
