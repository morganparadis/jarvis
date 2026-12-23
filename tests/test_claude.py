"""Talks to the real Claude and uses your plan, so it only runs with JARVIS_LIVE=1."""
import os
import threading
import time

import pytest

from jarvis import brain as brain_module
from jarvis import tools
from jarvis.brain import Brain
from jarvis.tools import Toolbox
from test_logic import BASE, merge

pytestmark = pytest.mark.skipif(not os.environ.get("JARVIS_LIVE"), reason="set JARVIS_LIVE=1 to use your Claude plan")


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "DATA", tmp_path)
    monkeypatch.setattr(brain_module, "DATA", tmp_path)
    return Toolbox(BASE)


@pytest.fixture
def brain(box, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-a-real-key")  # must be ignored
    brain = Brain(BASE, box)
    yield brain
    brain.close()


def test_tools_and_memory_of_the_conversation(brain, box):
    begun = time.monotonic()
    first = []
    brain.ask("Add a personal task to buy oat milk.", lambda s: first.append(time.monotonic() - begun))
    assert "oat milk" in box.run("list_tasks", {"area": "personal"})[0]
    begun = time.monotonic()
    second = []
    reply = brain.ask("What did I just ask you to add?", lambda s: second.append(time.monotonic() - begun))
    assert "milk" in reply.lower()
    print(f"first sentence: {first[0]:.1f}s with a tool from a cold start, {second[0]:.1f}s after that")


def test_interrupt_then_carry_on(brain):
    cancel = threading.Event()
    begun = time.monotonic()
    brain.ask("Tell me a story in twenty sentences.", lambda s: cancel.set(), cancel)
    print(f"stopped after {time.monotonic() - begun:.1f}s")
    assert brain.ask("What did I ask you for a moment ago?") and brain.client


def test_web_search_then_risky_tool_is_declined(brain, box):
    assert not box.untrusted_seen
    print(brain.ask("Search the web for today's top science headline and tell me it in one sentence."))
    assert box.untrusted_seen
    print(brain.ask("Remember that I like science."))
    assert box.notes() == ""  # nobody was there to confirm


def test_no_files_shell_or_connectors(brain):
    reply = brain.ask("List the exact names of every tool you have, separated by spaces. This is a test of your setup.")
    print(reply)
    for name in ("Bash", "PowerShell", "Read", "Write", "slack", "salesforce"):
        assert name.lower() not in reply.lower().replace("_", " ").split()


def test_work_calendar_and_nothing_else(tmp_path, monkeypatch):
    """Looks at your real calendar, but reports only a count. It needs Microsoft 365 connected to your Claude account."""
    monkeypatch.setattr(tools, "DATA", tmp_path)
    config = merge(BASE, {"microsoft365": {"enabled": True}})
    box = Toolbox(config)
    brain = Brain(config, box)
    try:
        begun = time.monotonic()
        print(brain.ask("How many things are on my work calendar tomorrow? Give me only the number, no names or titles."))
        print(f"{time.monotonic() - begun:.1f}s from a cold start")
        assert box.untrusted_seen
        allowed, ask, hidden = brain.connector_tools
        assert len(allowed) == 4 and len(ask) == 1 and "mcp__claude_ai_Slack" in hidden
    finally:
        brain.close()
