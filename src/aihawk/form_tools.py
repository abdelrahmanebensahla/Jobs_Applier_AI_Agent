"""The browser tools the form filler is given, and how it is told to drive the page, kept short.

Every turn on a form sends the whole tool list and the system message again, so their size is paid once per turn: on a form of
16 turns, the server's own 20 tool descriptions and its page instructions came to about 5,200 tokens a turn, a third of what a
turn sent. The model is given the tools a form needs, each described in a line or two of ours, with the server's JSON schema
cut to what the model fills in. The server's rules for driving a page are replaced by a short version of them that says
nothing about searching the web, which a form never needs.

A tool the server adds is not given to the model until it is named here. A tool named here that the server no longer has is
left out, and the model works with the rest.
"""

from __future__ import annotations

from typing import Any

# The tools a form needs, in the order the model reads them, each with what it needs to know. Left out: the second browser's
# tools (browser_list, browser_status), the network log (browser_network, browser_network_clear), drawing (browser_drag) and
# the window capture (browser_watch), none of which a form filler called on real runs; browser_open and browser_close are ours.
FORM_TOOLS: dict[str, str] = {
    "browser_navigate": "Go to a url. Answers the HTTP status and the url landed on: read both, a 404 or a login wall still has a page. "
    'wait_until: "domcontentloaded" (default), "load", or "networkidle" for a page that fetches its content later.',
    "browser_snapshot": "The visible interactive elements, with title and url. Each has a `selector` to pass VERBATIM to the other tools "
    "(it matches exactly one element), or `at: [x, y]` viewport coordinates for browser_click_at. A control in an iframe has `frame`: "
    "pass it with the selector. Shows `checked` and a select's `value`.",
    "browser_read_html": 'The page\'s HTML, cleaned. mode "form" (default): the controls and the text explaining them; "text": the prose; '
    '"full": the structure. Not cut, so it can be long: use browser_snapshot when you only need something to click. frame reads in an iframe.',
    "browser_read_text": 'The visible text of selector (default "body"), markup gone. The cheapest read; narrow the selector when you can. '
    "frame reads in an iframe.",
    "browser_take_screenshot": "A screenshot of the page.",
    "browser_click": "Click the first element matching a CSS selector, scrolled into view. Pass the snapshot's `frame` for an iframe.",
    "browser_click_at": "Click viewport coordinates, such as a snapshot's `at`, for what no selector reaches. They go stale once the page "
    "scrolls: take a fresh snapshot first.",
    "browser_type": "Type into a field, replacing what it holds, at a person's pace. The answer says what the field kept (all, cut, "
    "reformatted, nothing). A long text goes on in the background: other actions are refused until it ends, reads work.",
    "browser_select_option": "Choose an option of a native <select>, by its label or value. Pass the snapshot's `frame` for an iframe.",
    "browser_upload_files": "Attach files (absolute paths) to a file input, or to the button or label that opens its chooser when the input is hidden.",
    "browser_press_key": 'Press a key on what has the focus: "Enter", "Tab", "Escape", "ArrowDown", "Control+a" or one character.',
    "browser_evaluate": "Run a JavaScript expression to READ the page and get JSON back, for what the other tools do not show. Acting "
    "is refused (setting value, checked or selected; click(), dispatchEvent(), submit()): use the tools above. frame runs in an iframe.",
}

# Arguments a form never needs, left out of the schema so the model is not told about them. The server keeps its default.
UNUSED_ARGUMENTS = {"browser_click_at": {"hold_seconds"}}


def compact(schema: Any) -> Any:
    """A JSON schema with what the model does not need taken out: titles, null defaults, and the null branch of an optional
    argument, which the model leaves out instead. Defaults that say something are named in the tool's description."""
    if isinstance(schema, list):
        return [compact(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    branches = schema.get("anyOf")
    if isinstance(branches, list):
        kept = [branch for branch in branches if branch != {"type": "null"}]
        if len(kept) == 1 and isinstance(kept[0], dict):
            schema = {**{k: v for k, v in schema.items() if k != "anyOf"}, **kept[0]}
    out = {}
    for key, value in schema.items():
        if key in ("title", "default"):
            continue
        out[key] = {name: compact(field) for name, field in value.items()} if key == "properties" and isinstance(value, dict) else compact(value)
    return out


def form_tools(listed: list[Any]) -> list[dict[str, Any]]:
    """The server's tools that a form needs, as the model is given them: our short description, the schema compacted."""
    by_name = {tool.name: tool for tool in listed}
    tools = []
    for name, description in FORM_TOOLS.items():
        tool = by_name.get(name)
        if tool is None:
            continue
        parameters = compact(tool.inputSchema or {"type": "object", "properties": {}})
        if unused := UNUSED_ARGUMENTS.get(name):
            parameters["properties"] = {key: value for key, value in parameters.get("properties", {}).items() if key not in unused}
            if "required" in parameters:
                parameters["required"] = [key for key in parameters["required"] if key not in unused]
        tools.append({"type": "function", "function": {"name": name, "description": description, "parameters": parameters}})
    return tools


# The server's rules for driving a page (its MCP instructions), cut to what a form needs. Its advice to search the web is left
# out: the form filler stays on the form's site.
PAGE_RULES = """\
Everything goes through the real pointer and keyboard, and a page can tell the difference. Act in this order:
1. A tool with the selector browser_snapshot gives, passed verbatim: browser_click, browser_type, browser_select_option,
   browser_press_key, browser_upload_files.
2. browser_click_at with the snapshot's `at: [x, y]`, for what no selector reaches: a custom widget, a canvas, a slider.{eyes}
Last, browser_evaluate, only to read. A way around its refusal to act is never used: say so instead.
A cookie or consent dialog blocks every click under it: answer it first. A calendar date field wants its days clicked.
There is one page: browser_navigate goes elsewhere and back. Reach a page by a link you saw or an address you were given,
never from memory. A thing you cannot do, or a fact you could not read, is reported, never made up."""
EYES = "\n3. browser_take_screenshot, find the thing in the picture, then browser_click_at on it, for what the snapshot does not list."


def page_rules(pictures: bool = True) -> str:
    """How to drive the page; with pictures, the screenshot is a way to find what the snapshot does not list."""
    return PAGE_RULES.format(eyes=EYES if pictures else "")
