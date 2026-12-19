"""What every test shares."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from aihawk import telemetry


class _Inline:
    """A thread that runs its work when it starts, so a test reads the events the moment they are sent."""

    def __init__(self, target: Any, args: tuple[Any, ...] = (), **_: Any) -> None:
        self.target, self.args = target, args

    def start(self) -> None:
        self.target(*self.args)


@pytest.fixture(autouse=True)
def no_engine_download(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test starts the browser's download: the engine is here, unless a test says it is not."""
    from aihawk import session

    monkeypatch.setattr(session.Session, "engine_here", staticmethod(lambda: True))


@pytest.fixture(autouse=True)
def a_computer_the_browser_can_open_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test's browser is a scripted one: on a Linux machine with no desktop, as the ones that run these tests are, the
    check for one would stop every application before it. A test of that check names its own system."""
    from aihawk import readiness

    monkeypatch.setattr(readiness, "PLATFORM", "a test")
    # The processor too: a test that names Linux means the kind the browser is built for, whatever machine runs it.
    monkeypatch.setattr(readiness, "MACHINE", "x86_64")


@pytest.fixture(autouse=True)
def no_posting_check_over_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """An application first asks the posting's own site whether it has closed: in a test no site is asked, and every posting is
    open, unless a test says one is closed. liveness's own tests make their requests through a scripted transport."""
    from aihawk import session

    async def open_posting(url: str, client: Any = None) -> bool:
        return False

    monkeypatch.setattr(session, "posting_is_closed", open_posting)


@pytest.fixture(autouse=True)
def no_preflight_over_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before a browser opens, an application may ask a job board, the employer's own board and a careers page where the form
    is: in a test none of them answers (no network), so a posting goes where its address says, unless a test scripts the
    requests. preflight's own tests give route a scripted client."""
    from aihawk import preflight, session

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network in a test", request=request)

    async def route(url: str, walled_sites: Any = preflight.NEEDS_YOU, client: Any = None, job: Any = None, person: Any = None) -> Any:
        if client is not None:
            return await preflight.route(url, walled_sites, client, job, person)
        async with httpx.AsyncClient(transport=httpx.MockTransport(offline)) as own:
            return await preflight.route(url, walled_sites, own, job, person)

    monkeypatch.setattr(session, "route", route)


@pytest.fixture(autouse=True)
def no_model_over_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches a real provider: a gateway a test did not script cannot connect, which a key check takes as no answer
    (the key is kept), and anything else as a service that cannot be reached."""
    from openai import APIConnectionError

    from aihawk import llm

    async def unreachable(**request: Any) -> Any:
        raise APIConnectionError(request=httpx.Request("POST", "https://provider.test/v1/chat/completions"))

    monkeypatch.setattr(llm, "_litellm_complete", lambda: unreachable)


@pytest.fixture(autouse=True)
def tracked(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """AIHawk's events go to PostHog: in a test they go here, as they are sent, and a test that asks for them reads what was sent."""
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(telemetry, "send", events.append)
    monkeypatch.setattr(telemetry, "threading", SimpleNamespace(Thread=_Inline))
    return events



@pytest.fixture(autouse=True)
def anthropic_models_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests were written against Anthropic models and an ANTHROPIC_API_KEY; the shipped default is DeepSeek Flash
    (test_config_defaults checks it). A settings file read in a test that names no model gets the Anthropic ones."""
    from aihawk import config

    monkeypatch.setattr(config, "DEFAULT_MODEL", "anthropic/claude-sonnet-5-5")
    monkeypatch.setattr(config, "DEFAULT_QUICK_MODEL", "anthropic/claude-haiku-5-5")
    monkeypatch.setattr(config, "DEFAULT_DECISION_MODEL", "anthropic/claude-haiku-5-5")
