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
    own = server_parameters(tmp_path, tmp_path, 0)
    assert own.args == ["-m", "invisible_playwright_mcp"]
    assert WPM_VARIABLE not in own.env


def test_the_pace_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(WPM_VARIABLE, "80")
    assert browser_server.wpm_from_environment() == 80
    monkeypatch.setenv(WPM_VARIABLE, "fast")
    assert browser_server.wpm_from_environment() == 0


def test_typing_wpm_is_80_unless_set(tmp_path: Path) -> None:
    assert load_config(tmp_path).typing_wpm == 80
    (tmp_path / "aihawk.yaml").write_text("typing_wpm: 0\n", encoding="utf-8")
    assert load_config(tmp_path).typing_wpm == 0
    (tmp_path / "aihawk.yaml").write_text("typing_wpm: 100\n", encoding="utf-8")
    assert load_config(tmp_path).typing_wpm == 100
    for wrong in ("500", "5", "fast"):
        (tmp_path / "aihawk.yaml").write_text(f"typing_wpm: {wrong}\n", encoding="utf-8")
        with pytest.raises(ConfigError, match="typing_wpm"):
            load_config(tmp_path)
