"""One folder per person, strict_answers, and aihawk-batch."""

import json
from pathlib import Path

from click.testing import CliRunner

from aihawk import apply, quickfill
from aihawk.batch import main
from aihawk.config import default_home, load_config
from aihawk.profile import save_setting


def test_home_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("AIHAWK_HOME", str(tmp_path / "ana"))
    assert default_home() == tmp_path / "ana"
    monkeypatch.delenv("AIHAWK_HOME")
    assert default_home() == Path.home() / ".aihawk"


def test_strict_answers_is_a_flag(tmp_path):
    config = load_config(tmp_path)
    assert config.strict_answers is False
    save_setting(config, "strict_answers", "on")
    assert load_config(tmp_path).strict_answers is True


def test_strict_rules_replace_every_guess():
    assert apply.PLAUSIBLE_RULE in apply.SYSTEM and apply.TICK_RULE in apply.SYSTEM
    assert quickfill.PLAUSIBLE_ANSWER in quickfill.ANSWER_RULES
    assert apply.rules() == apply.SYSTEM and quickfill.answer_rules() == quickfill.ANSWER_RULES
    token = quickfill.STRICT.set(True)
    try:
        strict = apply.rules()
        assert "most plausible" not in strict and "Please see my attached CV\". Leave" not in strict and apply.STRICT_RULE in strict
        assert apply.STRICT_TICK_RULE in strict and apply.TICK_RULE + "\n" not in strict
        assert "any required field" in apply.finish_tool()["function"]["parameters"]["properties"]["blocked_by"]["description"]
        assert apply.FINISH_TOOL is not apply.finish_tool()
        rules = quickfill.answer_rules()
        assert "most plausible" not in rules and quickfill.STRICT_ANSWER in rules
        rules.format(limit=300)
    finally:
        quickfill.STRICT.reset(token)


def test_batch_answer_and_blocked(tmp_path):
    runner = CliRunner()
    home = tmp_path / "ana"
    result = runner.invoke(main, ["--home", str(home), "answer", "relocate", "no"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output.strip().splitlines()[-1]) == {"ok": True}
    result = runner.invoke(main, ["--home", str(home), "blocked"])
    assert json.loads(result.output.strip().splitlines()[-1]) == {"ok": True, "jobs": []}


def test_batch_apply_refuses_a_folder_not_set_up(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    result = CliRunner().invoke(main, ["--home", str(tmp_path / "ana"), "apply", "job-1"])
    assert result.exit_code != 0 and "setup" in result.output
