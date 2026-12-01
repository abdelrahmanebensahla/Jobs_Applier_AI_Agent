"""What the first DeepSeek run showed: a visa question answered yes, em dashes in what was typed, long texts typed for minutes,
and a provider out of credit. No network."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from openai import BadRequestError

from aihawk import apply as apply_module
from aihawk.apply import SYSTEM, fill_form, instructions
from aihawk.config import ConfigError, load_config
from aihawk.llm import explain, refusal_in_words
from aihawk.text import plain_dashes, plain_everywhere
from fakes import ScriptedBrowser, ScriptedModel, tool_call

READY = [tool_call("finish_form", status="ready", summary="filled", submit_selector="#send")]


@pytest.mark.parametrize(
    ("written", "plain"),
    [
        ("I built APIs — and led a team.", "I built APIs, and led a team."),
        ("I built APIs—and led a team.", "I built APIs, and led a team."),
        ("Hello – world", "Hello, world"),
        ("2019–2023 and 10—20 people", "2019-2023 and 10-20 people"),
        ("Done —.", "Done."),
        ("ends with a dash —", "ends with a dash"),
        ("— first\n— second", "- first\n- second"),
        ("A plain-hyphenated text.", "A plain-hyphenated text."),
    ],
)
def test_no_em_or_en_dash_is_left_and_each_becomes_what_fits(written: str, plain: str) -> None:
    assert plain_dashes(written) == plain


def test_every_string_of_a_resume_is_made_plain() -> None:
    resume = {"summary": "Engineer — builder", "experience": [{"bullets": ["Led 3—5 people"], "dates": "2019–2023"}], "n": 3}
    assert plain_everywhere(resume) == {"summary": "Engineer, builder", "experience": [{"bullets": ["Led 3-5 people"], "dates": "2019-2023"}], "n": 3}


class Page(ScriptedBrowser):
    def __init__(self) -> None:
        super().__init__({"#send": {"tag": "button", "type": "submit", "in_form": True, "text": "Submit"}}, page={"url": "https://u/apply", "text": "Form"})


def typed(browser: ScriptedBrowser) -> list[str]:
    return [arguments["text"] for name, arguments in browser.calls if name == "browser_type"]


def test_what_the_model_types_has_no_em_dash_whatever_it_wrote() -> None:
    browser = Page()
    model = ScriptedModel([tool_call("browser_type", selector="#why", text="I love this role — truly.")], READY)
    asyncio.run(fill_form(browser, [], model, "m", "brief"))  # type: ignore[arg-type]
    assert typed(browser) == ["I love this role, truly."]


def test_a_text_longer_than_the_limit_is_not_typed_and_the_model_is_asked_for_a_shorter_one() -> None:
    browser = Page()
    model = ScriptedModel(
        [tool_call("browser_type", selector="#letter", text="x" * 900)], [tool_call("browser_type", selector="#letter", text="Short letter.")], READY
    )
    asyncio.run(fill_form(browser, [], model, "m", "brief", typed_limit=600))  # type: ignore[arg-type]
    assert typed(browser) == ["Short letter."]
    told = [m["content"] for m in model.requests[1]["messages"] if m.get("role") == "tool"]
    assert any("900 characters" in answer and "600" in answer for answer in told)
    assert "600 characters or fewer" in " ".join(model.requests[0]["messages"][0]["content"].split())


def test_with_no_limit_a_long_text_is_typed_as_it_is() -> None:
    browser = Page()
    asyncio.run(fill_form(browser, [], ScriptedModel([tool_call("browser_type", selector="#l", text="y" * 900)], READY), "m", "brief"))  # type: ignore[arg-type]
    assert typed(browser) == ["y" * 900]


def test_the_typing_limit_has_a_short_default_and_is_a_setting(tmp_path: Path) -> None:
    assert load_config(tmp_path).max_typed_chars == 300
    (tmp_path / "aihawk.yaml").write_text("max_typed_chars: 0\n", encoding="utf-8")
    assert load_config(tmp_path).max_typed_chars == 0
    (tmp_path / "aihawk.yaml").write_text("max_typed_chars: lots\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="max_typed_chars"):
        load_config(tmp_path)


def test_visa_and_sponsorship_come_from_the_answers_and_a_question_that_assumes_a_need_is_not_agreed_to() -> None:
    rules = " ".join(SYSTEM.split())
    assert "work_authorization, needs_sponsorship" in rules and "never worked out or guessed" in rules
    assert "N/A, I do not need visa sponsorship" in rules and "never a bare yes or no" in rules
    # Relocation is yes only when that is all the question asks.
    assert "yes to a plain question about relocating" in rules
    assert "work authorization or visa" in json.dumps(apply_module.FINISH_TOOL)
    assert "Never type an em dash" in instructions("")


REQUEST = httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions")


def no_balance() -> BadRequestError:
    """DeepSeek's 402 as LiteLLM raises it: a BadRequestError that keeps the status, with LiteLLM's note of its retries."""
    message = 'litellm.BadRequestError: DeepseekException - {"error": {"message": "Insufficient Balance"}} LiteLLM Retried: 3 times'
    error = BadRequestError(message, response=httpx.Response(402, request=REQUEST), body=None)
    error.llm_provider = "deepseek"  # type: ignore[attr-defined]
    return error


def test_an_empty_deepseek_account_says_so_and_where_to_add_credit() -> None:
    assert explain(no_balance()) == "Your DeepSeek account has no credit or quota left. Add some at https://platform.deepseek.com/top_up, then press → to go on."


def test_litellms_note_of_its_retries_never_reaches_the_person() -> None:
    error = BadRequestError("litellm.BadRequestError: bad thing LiteLLM Retried: 3 times", response=httpx.Response(400, request=REQUEST), body=None)
    assert "Retried" not in refusal_in_words(error)


def test_the_form_stops_at_once_on_an_empty_account_and_asks_no_more() -> None:
    class Empty:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(self, **_: Any) -> Any:
            self.calls += 1
            raise no_balance()

    model = Empty()
    with pytest.raises(BadRequestError):
        asyncio.run(fill_form(Page(), [], model, "deepseek/deepseek-chat", "brief"))  # type: ignore[arg-type]
    assert model.calls == 1


def test_the_model_is_told_to_fill_a_whole_page_in_one_reply() -> None:
    for pictures in (True, False):
        rules = " ".join(instructions("", "", pictures).split())
        assert "Fill a page in one turn." in rules and "send all the calls for them together in one reply" in rules


def test_a_whole_page_sent_in_one_reply_is_filled_in_order_in_one_turn() -> None:
    browser = Page()
    page = [
        tool_call("browser_type", "1", selector="#name", text="Ada Rossi"),
        tool_call("browser_type", "2", selector="#email", text="ada@example.org"),
        tool_call("browser_select_option", "3", selector="#country", values=["Italy"]),
        tool_call("browser_type", "4", selector="#why", text="Data work — at scale."),
        tool_call("browser_click", "5", selector="#terms"),
    ]
    model = ScriptedModel(page, READY)
    report = asyncio.run(fill_form(browser, [], model, "m", "brief"))  # type: ignore[arg-type]
    assert report.status == "ready"
    # Two model calls in all: the page, then finish_form.
    assert len(model.requests) == 2
    done = [(name, arguments.get("selector")) for name, arguments in browser.calls if name != "browser_evaluate"]
    assert done == [("browser_type", "#name"), ("browser_type", "#email"), ("browser_select_option", "#country"), ("browser_type", "#why"), ("browser_click", "#terms")]
    # The rules still hold for every call of the batch.
    assert typed(browser)[-1] == "Data work, at scale."
    # Each call gets its own answer, in the order sent.
    answers = [message["tool_call_id"] for message in model.requests[1]["messages"] if isinstance(message, dict) and message.get("role") == "tool"]
    assert answers == ["1", "2", "3", "4", "5"]


def test_answers_are_kept_short() -> None:
    rules = " ".join(instructions("", "", True, 300).split())
    assert "300 characters or fewer" in rules and "a yes or no question gets yes or no" in rules


def test_the_timing_says_how_many_characters_were_typed_and_how_fast(tmp_path: Path) -> None:
    clock = apply_module._Clock()
    clock.typed_chars = 300
    clock.tool("browser_type", 50.0)
    assert "typed 300 characters at 6.0 a second" in clock.summary()
