"""The browser types at the person's chosen pace, with a person's rhythm."""

from __future__ import annotations

import statistics
from pathlib import Path

import pytest

from aihawk import browser_server
from aihawk.apply import server_parameters
from aihawk.browser_server import WPM_VARIABLE, paced, set_pace
from aihawk.config import ConfigError, load_config

behaviour = pytest.importorskip("invisible_core.juggler._behaviour")

# Not the text the pace is measured on: the pace must hold for what is typed, not only for the sample.
LETTER = (
    "Thank you for considering my application. I led a team of five engineers at Acme, where we shipped a billing system "
    "used by 40,000 customers; I also mentor juniors and write tests first. I'd welcome a call (any weekday after 2pm)."
)


def words_a_minute(persona: object) -> float:
    per_char = statistics.mean(
        sum(down + after for down, after in plan) / len(plan) for plan in (behaviour.plan_typing(LETTER, persona, nonce=n) for n in range(30))
    )
    return 60_000 / per_char / 5


@pytest.mark.parametrize("seed", [1, 7, 42, 999, 123456])
@pytest.mark.parametrize("wpm", [60, 80, 100])
def test_every_session_types_at_the_chosen_pace(seed: int, wpm: int) -> None:
    persona = paced(behaviour.TypingPersona.from_seed(seed), wpm, behaviour.plan_typing)
    assert words_a_minute(persona) == pytest.approx(wpm, rel=0.08)


def test_the_browser_alone_is_much_slower() -> None:
    assert all(words_a_minute(behaviour.TypingPersona.from_seed(seed)) < 50 for seed in (1, 7, 999, 123456))


def test_the_rhythm_stays_a_persons() -> None:
    before = behaviour.TypingPersona.from_seed(7)
    after = paced(before, 80, behaviour.plan_typing)
    # The spreads, the hand factors and how often the typist stops are the session's own.
    for kept in ("dwell_sigma", "gap_sigma", "alternate_hand_factor", "same_hand_factor", "same_key_factor", "hesitation_rate", "seed"):
        assert getattr(after, kept) == getattr(before, kept)
    # A key is still held for a person's time, and the gaps are not one fixed number.
    assert 40 <= after.dwell_median_ms <= before.dwell_median_ms
    gaps = [after_ms for _, after_ms in behaviour.plan_typing(LETTER, after, nonce=1)[:-1]]
    assert statistics.stdev(gaps) / statistics.mean(gaps) > 0.3
    assert max(gaps) > 3 * statistics.median(gaps)


def test_the_pace_reaches_every_persona_the_server_draws(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(behaviour.TypingPersona, "from_seed", behaviour.TypingPersona.from_seed)
    assert set_pace(80)
    assert words_a_minute(behaviour.TypingPersona.from_seed(31337)) == pytest.approx(80, rel=0.08)


def test_an_engine_whose_hand_changed_keeps_its_own_pace(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(behaviour.TypingPersona, "from_seed", classmethod(lambda cls, seed: object()))
    assert not set_pace(80)
    assert "own pace" in capsys.readouterr().err


def test_the_browser_server_is_started_at_the_pace(tmp_path: Path) -> None:
    fast = server_parameters(tmp_path, tmp_path, 80)
    assert fast.args == ["-m", "aihawk.browser_server"]
    assert fast.env[WPM_VARIABLE] == "80"
    assert browser_server.INSTANT_VARIABLE not in fast.env
    at_once = server_parameters(tmp_path, tmp_path, 0)
    assert at_once.args == ["-m", "aihawk.browser_server"]
    assert at_once.env[browser_server.INSTANT_VARIABLE] == "1"


def test_the_pace_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(WPM_VARIABLE, "80")
    assert browser_server.wpm_from_environment() == 80
    monkeypatch.setenv(WPM_VARIABLE, "fast")
    assert browser_server.wpm_from_environment() == 0


def test_typing_wpm_is_0_for_instant_unless_set(tmp_path: Path) -> None:
    assert load_config(tmp_path).typing_wpm == 0
    (tmp_path / "aihawk.yaml").write_text("typing_wpm: 0\n", encoding="utf-8")
    assert load_config(tmp_path).typing_wpm == 0
    (tmp_path / "aihawk.yaml").write_text("typing_wpm: 100\n", encoding="utf-8")
    assert load_config(tmp_path).typing_wpm == 100
    for wrong in ("500", "5", "fast"):
        (tmp_path / "aihawk.yaml").write_text(f"typing_wpm: {wrong}\n", encoding="utf-8")
        with pytest.raises(ConfigError, match="typing_wpm"):
            load_config(tmp_path)


def test_a_short_field_is_typed_at_its_own_faster_pace_with_the_same_rhythm() -> None:
    persona = paced(behaviour.TypingPersona.from_seed(7), 80, behaviour.plan_typing)
    for text in ("Ada Rossi", "ada.rossi@example.org", "+1 201 555 0142", "https://linkedin.com/in/ada-rossi", "Jersey City, NJ"):
        plan = behaviour.plan_typing(text, persona, nonce=3)
        fast = browser_server.quicker(plan, 200)
        words = 60_000 / (sum(d + g for d, g in fast) / len(fast)) / 5
        assert words == pytest.approx(200, rel=0.01)
        # Every gap keeps its place in the rhythm: the longest pause is still the longest.
        gaps = [after for _, after in plan[:-1]]
        quick_gaps = [after for _, after in fast[:-1]]
        assert quick_gaps.index(max(quick_gaps)) == gaps.index(max(gaps))
        assert all(down > 0 for down, _ in fast)
    # A plan already faster than the pace is left as it was.
    slow = [(80.0, 60.0)] * 5
    assert browser_server.quicker(slow, 10) == slow


def test_only_short_texts_go_faster(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(behaviour, "plan_typing", behaviour.plan_typing)
    persona = behaviour.TypingPersona.from_seed(7)
    long = "I like building data systems that people rely on every day, and your team does that at scale."
    before_short = sum(d + g for d, g in behaviour.plan_typing("Ada Rossi", persona, nonce=1))
    before_long = behaviour.plan_typing(long, persona, nonce=1)
    assert browser_server.set_short_pace(200)
    assert sum(d + g for d, g in behaviour.plan_typing("Ada Rossi", persona, nonce=1)) < before_short / 2
    assert behaviour.plan_typing(long, persona, nonce=1) == before_long


def test_the_server_is_told_both_paces(tmp_path: Path) -> None:
    both = server_parameters(tmp_path, tmp_path, 80, 200)
    assert both.args == ["-m", "aihawk.browser_server"]
    assert both.env[WPM_VARIABLE] == "80" and both.env[browser_server.SHORT_WPM_VARIABLE] == "200"
    assert server_parameters(tmp_path, tmp_path, 0, 200).args == ["-m", "aihawk.browser_server"]


def test_short_typing_wpm_is_200_unless_set(tmp_path: Path) -> None:
    assert load_config(tmp_path).short_typing_wpm == 200
    (tmp_path / "aihawk.yaml").write_text("short_typing_wpm: 0\n", encoding="utf-8")
    assert load_config(tmp_path).short_typing_wpm == 0
    (tmp_path / "aihawk.yaml").write_text("short_typing_wpm: 400\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="short_typing_wpm"):
        load_config(tmp_path)


def test_instant_typing_types_every_key_a_couple_of_milliseconds_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(behaviour, "plan_typing", behaviour.plan_typing)
    persona = behaviour.TypingPersona.from_seed(7)
    assert browser_server.set_instant()
    plan = behaviour.plan_typing(LETTER, persona, nonce=1)
    assert len(plan) == len(LETTER)
    # The whole letter of some 250 characters in about a second, against about a minute at a person's pace.
    assert sum(down + after for down, after in plan) < 1200
