"""Which forms model is shown pictures, and the plain JSON an endpoint that takes no schema is asked for."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import BadRequestError

from aihawk import llm
from aihawk.config import ConfigError, load_config
from aihawk.llm import sees_pictures, structured

REQUEST = httpx.Request("POST", "https://provider.test/v1/chat/completions")
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}


def test_litellm_says_which_models_read_pictures_and_an_unknown_one_reads_text() -> None:
    assert sees_pictures("anthropic/claude-sonnet-5-5") is True
    assert sees_pictures("deepseek/deepseek-chat") is False
    assert sees_pictures("ollama/some-model-nobody-knows") is False


def test_the_setting_wins_over_what_litellm_says() -> None:
    assert sees_pictures("deepseek/deepseek-chat", True) is True
    assert sees_pictures("anthropic/claude-sonnet-5-5", False) is False


@pytest.mark.parametrize(("written", "read"), [("", None), ("vision: auto", None), ("vision: on", True), ("vision: off", False), ("vision: 'no'", False)])
def test_the_vision_setting_is_auto_on_or_off(tmp_path: Path, written: str, read: bool | None) -> None:
    (tmp_path / "aihawk.yaml").write_text(written + "\n", encoding="utf-8")
    assert load_config(tmp_path).vision is read


def test_another_vision_setting_is_refused(tmp_path: Path) -> None:
    (tmp_path / "aihawk.yaml").write_text("vision: sometimes\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="vision"):
        load_config(tmp_path)


class Endpoint:
    """Refuses a JSON schema with `refusal`, as a provider that takes only JSON objects does; answers a JSON object."""

    def __init__(self, refusal: str = "This response_format type is unavailable now") -> None:
        self.refusal = refusal
        self.requests: list[dict[str, Any]] = []

    async def complete(self, **request: Any) -> Any:
        self.requests.append(request)
        if request["response_format"]["type"] == "json_schema":
            raise BadRequestError(self.refusal, response=httpx.Response(400, request=REQUEST), body={"error": {"message": self.refusal}})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"ok": True})))], usage=None)


@pytest.fixture(autouse=True)
def forget_refusals() -> Any:
    llm.PLAIN_JSON.clear()
    yield
    llm.PLAIN_JSON.clear()


def test_an_endpoint_that_refuses_a_schema_is_asked_for_plain_json_with_the_schema_in_the_instructions_once_refused() -> None:
    endpoint = Endpoint()
    assert asyncio.run(structured(endpoint, "deepseek/deepseek-chat", "Judge.", "text", "verdict", SCHEMA)) == {"ok": True}  # type: ignore[arg-type]
    assert [request["response_format"]["type"] for request in endpoint.requests] == ["json_schema", "json_object"]
    assert json.dumps(SCHEMA) in endpoint.requests[1]["messages"][0]["content"] and "JSON" in endpoint.requests[1]["messages"][0]["content"]
    asyncio.run(structured(endpoint, "deepseek/deepseek-chat", "Judge.", "text", "verdict", SCHEMA))  # type: ignore[arg-type]
    assert [request["response_format"]["type"] for request in endpoint.requests[2:]] == ["json_object"]


def test_another_refusal_is_raised_as_it_was() -> None:
    with pytest.raises(BadRequestError):
        asyncio.run(structured(Endpoint("Your credit balance is too low"), "deepseek/deepseek-chat", "Judge.", "text", "verdict", SCHEMA))  # type: ignore[arg-type]
    assert not llm.PLAIN_JSON
