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


def wpm_from_environment() -> int:
    try:
        return max(int(os.environ.get(WPM_VARIABLE, "0")), 0)
    except ValueError:
        return 0


def main() -> None:
    if wpm := wpm_from_environment():
        set_pace(wpm)
    from invisible_playwright_mcp.cli import main as serve

    serve()


if __name__ == "__main__":
    main()
