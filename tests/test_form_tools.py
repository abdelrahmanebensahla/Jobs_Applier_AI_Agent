"""The form filler is given the browser tools a form needs, described briefly, because they are sent on every turn."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

from aihawk.apply import PICTURE_TOOLS, SYSTEM, TEXT_ONLY
from aihawk.form_tools import FORM_TOOLS, compact, form_tools, page_rules
from aihawk.plugins import Plugin, load_plugins
from aihawk.session import _mailboxes

# The real server's instructions and tools (invisible-playwright-mcp 0.74.0), so sizes are measured on what it sends.
SERVER = json.loads((Path(__file__).parent / "server_tools.json").read_text(encoding="utf-8"))
LISTED = [SimpleNamespace(name=tool["name"], description=tool["description"], inputSchema=tool["inputSchema"]) for tool in SERVER["tools"]]


def size(value: object) -> int:
    return len(json.dumps(value))


def test_only_the_tools_a_form_needs_are_given_in_our_order() -> None:
    names = [tool["function"]["name"] for tool in form_tools(LISTED)]
    assert names == list(FORM_TOOLS)
    for left_out in (
        "browser_open",
        "browser_close",
        "browser_list",
        "browser_status",
        "browser_network",
        "browser_network_clear",
        "browser_drag",
        "browser_watch",
    ):
        assert left_out not in names


def test_a_tool_the_server_no_longer_has_is_left_out_and_one_it_adds_is_not_given() -> None:
    listed = [tool for tool in LISTED if tool.name != "browser_drag" and tool.name != "browser_press_key"]
    listed.append(SimpleNamespace(name="browser_new_thing", description="x" * 2000, inputSchema={"type": "object", "properties": {}}))
    names = [tool["function"]["name"] for tool in form_tools(listed)]
    assert "browser_press_key" not in names and "browser_new_thing" not in names
    assert "browser_click" in names


def test_every_tool_the_rules_and_the_plugins_name_is_given() -> None:
    """A plugin or a rule that names a tool the model is not given would send it looking for one it does not have."""
    texts = [SYSTEM, TEXT_ONLY, page_rules(True), *(plugin.instructions for plugin in load_plugins())]
    named = {name for text in texts for name in re.findall(r"browser_[a-z_]+", text)}
    assert named <= set(FORM_TOOLS)


def test_the_schema_keeps_what_the_model_fills_and_drops_the_rest() -> None:
    tools = {tool["function"]["name"]: tool["function"]["parameters"] for tool in form_tools(LISTED)}
    assert tools["browser_type"] == {
        "properties": {"selector": {"type": "string"}, "text": {"type": "string"}, "frame": {"items": {"type": "string"}, "type": "array"}},
        "required": ["selector", "text"],
        "type": "object",
    }
    assert set(tools["browser_click_at"]["properties"]) == {"x", "y"}
    assert "title" not in json.dumps(tools) and "null" not in json.dumps(tools)


def test_compact_keeps_a_property_named_title() -> None:
    schema = {"type": "object", "title": "T", "properties": {"title": {"title": "Title", "type": "string"}}}
    assert compact(schema) == {"type": "object", "properties": {"title": {"type": "string"}}}


def test_the_tools_and_page_rules_are_under_a_third_of_the_servers() -> None:
    """Measured in characters of the request: the server's own tool list and page rules against ours."""
    before = size([tool for tool in SERVER["tools"] if tool["name"] not in ("browser_open", "browser_close")]) + len(SERVER["instructions"])
    after = size(form_tools(LISTED)) + len(page_rules(True))
    assert after * 3 < before


def test_the_page_rules_never_send_the_model_to_a_search_engine() -> None:
    for pictures in (True, False):
        assert "search" not in page_rules(pictures).lower()
    assert "browser_take_screenshot" in page_rules(True)
    assert not set(PICTURE_TOOLS) & set(re.findall(r"browser_[a-z_]+", page_rules(False)))


GMAIL = Plugin("gmail", (), "Gmail.", always=True)
OUTLOOK = Plugin("outlook", (), "Outlook.", always=True)
MENUS = Plugin("menus", (), "Menus.", always=True)
EVERY = (GMAIL, MENUS, OUTLOOK)


def test_only_the_candidates_mailbox_goes_with_every_form() -> None:
    assert _mailboxes(EVERY, "gmail", "") == (GMAIL, MENUS)
    assert _mailboxes(EVERY, "outlook", "ada@gmail.com") == (MENUS, OUTLOOK)
    assert _mailboxes(EVERY, "", "ada@hotmail.com") == (MENUS, OUTLOOK)
    assert _mailboxes(EVERY, "later", "ada@googlemail.com") == (GMAIL, MENUS)


def test_an_address_that_names_no_mailbox_keeps_both() -> None:
    assert _mailboxes(EVERY, "", "ada@example.com") == EVERY
    assert _mailboxes(EVERY, "later", "") == EVERY
