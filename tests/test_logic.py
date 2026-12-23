"""Fast tests: no microphone, network, or Claude sign-in needed."""
import asyncio
import json
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace as NS

import pytest
from claude_agent_sdk import AssistantMessage, RateLimitEvent, RateLimitInfo, ResultMessage, StreamEvent, TextBlock

from jarvis import brain as brain_module
from jarvis import phone, tools
from jarvis.brain import Brain
from jarvis.config import ROOT, merge
from jarvis.tools import Toolbox, best_match
from jarvis.voice_loop import is_yes

import tomllib

BASE = tomllib.loads((ROOT / "config.example.toml").read_text("utf-8"))


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "DATA", tmp_path)
    return merge(BASE, {"files": {"search_dirs": [str(tmp_path)]}})


def event(**data):
    return StreamEvent(uuid="u", session_id="s", event=data)


def text(*parts):
    deltas = [event(type="content_block_delta", delta={"type": "text_delta", "text": p}) for p in parts]
    return [event(type="message_start", message={"usage": {"input_tokens": 5}}), *deltas,
            event(type="content_block_stop"), event(type="message_stop")]


def result(subtype="success", is_error=False, **more):
    return ResultMessage(subtype=subtype, duration_ms=1, duration_api_ms=1, is_error=is_error,
                         num_turns=1, session_id="s", **more)


class FakeClaude:
    """Stands in for ClaudeSDKClient. Each turn is a list of messages; None waits for an interruption."""

    def __init__(self, *turns):
        self.turns, self.prompts, self.options = list(turns), [], []
        self.interrupted = False
        self.closed = 0

    def __call__(self, options):
        self.options.append(options)
        return self

    async def connect(self):
        pass

    async def disconnect(self):
        self.closed += 1

    async def query(self, prompt):
        self.prompts.append(prompt)

    async def interrupt(self):
        self.interrupted = True

    async def receive_response(self):
        for message in self.turns.pop(0):
            while message is None and not self.interrupted:
                await asyncio.sleep(0.01)
            if message is not None:
                yield message
        yield result("error_during_execution", True) if self.interrupted else result()


def test_reply_is_split_into_sentences(config):
    said = []
    claude = FakeClaude(text("Good eve", "ning. All is", " well."))
    assert Brain(config, Toolbox(config), claude).ask("hi", said.append) == "Good evening. All is well."
    assert said == ["Good evening.", "All is well."]


def test_claude_gets_only_our_tools_and_never_an_api_key(config):
    claude = FakeClaude(text("Hi."))
    Brain(config, Toolbox(config), claude).ask("hi")
    options = claude.options[0]
    assert options.tools == ["WebSearch"] and list(options.mcp_servers) == ["jarvis"]
    assert options.setting_sources == [] and options.strict_mcp_config
    assert options.permission_mode == "dontAsk" and "no-session-persistence" in options.extra_args
    assert options.disallowed_tools == [] and not any("claude_ai" in t for t in options.allowed_tools)
    assert options.env["ANTHROPIC_API_KEY"] == "" and options.env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"


def test_tools_run_and_stop_when_interrupted(config):
    box = Toolbox(config)
    brain = Brain(config, box, FakeClaude())
    timer = next(d for d in box.definitions() if d["name"] == "set_timer")
    call = brain._tool(timer).handler
    reply = brain._run(call({"seconds": 60, "label": "tea"}))
    assert not reply["is_error"] and "tea" in box.timers
    box.run("cancel_timer", {"label": "tea"})
    brain.cancel.set()
    assert brain._run(call({"seconds": 60, "label": "egg"}))["is_error"] and "egg" not in box.timers


def test_web_search_marks_the_conversation(config):
    box = Toolbox(config)
    brain = Brain(config, box, FakeClaude())
    hook = brain._options().hooks["PreToolUse"][0]
    assert hook.matcher == "WebSearch"
    brain._run(hook.hooks[0]({}, None, None))
    assert box.untrusted_seen


def test_interruption(config):
    cancel = threading.Event()
    claude = FakeClaude([*text("One. ", "Two. "), None])
    assert Brain(config, Toolbox(config), claude).ask("count", lambda s: cancel.set(), cancel) == "One."
    assert claude.interrupted


def test_stuck_interruption_starts_fresh(config, monkeypatch):
    monkeypatch.setattr(brain_module, "INTERRUPT_SECONDS", 0.1)
    cancel = threading.Event()
    claude = FakeClaude([*text("One. "), None], text("Hello."))

    async def ignored():
        pass
    claude.interrupt = ignored
    brain = Brain(config, Toolbox(config), claude)
    brain.ask("count", lambda s: cancel.set(), cancel)
    assert claude.closed == 1
    assert brain.ask("hi") == "Hello." and len(claude.options) == 2


def test_idle_conversation_starts_over(config):
    claude = FakeClaude(text("One."), text("Two."), text("Three."))
    box = Toolbox(config)
    brain = Brain(config, box, claude)
    brain.ask("a")
    box.untrusted_seen = True
    brain.ask("b")
    assert len(claude.options) == 1 and box.untrusted_seen
    brain.last_used = time.monotonic() - brain_module.IDLE_RESET_SECONDS - 1
    brain.ask("c")
    assert len(claude.options) == 2 and claude.closed == 1 and not box.untrusted_seen


def test_problems_are_spoken(config):
    def failed(error):
        return [AssistantMessage([TextBlock("raw text")], "m", error=error), result(is_error=True)]
    limit = RateLimitEvent(RateLimitInfo("rejected", resets_at=1797987600), "u", "s")
    claude = FakeClaude(failed("authentication_failed"), [limit, *failed("rate_limit")],
                        [result(stop_reason="refusal")], [result("error_max_turns", True)])
    brain = Brain(config, Toolbox(config), claude)
    assert "not signed in" in brain.ask("a")
    assert "reached its limit. It resets" in brain.ask("b")
    assert "can't help" in brain.ask("c")
    assert "more steps" in brain.ask("d")


def test_crash_is_spoken_and_recovered(config):
    claude = FakeClaude([NS()], text("Back."))
    claude.receive_response, good = None, claude.receive_response
    brain = Brain(config, Toolbox(config), claude)
    assert "went wrong" in brain.ask("a")
    claude.receive_response = good
    claude.turns.pop(0)
    assert brain.ask("b") == "Back."


def test_outside_text_makes_risky_tools_ask(config, monkeypatch):
    opened = []
    monkeypatch.setattr(tools.os, "startfile", opened.append, raising=False)
    box = Toolbox(config)
    box.run("open_website", {"url": "https://example.com"})
    box.untrusted_seen = True
    assert "did not confirm" in box.run("open_website", {"url": "https://bad.example"})[0]
    assert "did not confirm" in box.run("remember", {"fact": "x"})[0]
    assert "Only http" in box.run("open_website", {"url": "file:///C:/x.exe"})[0]
    assert opened == ["https://example.com"]


def test_files_only_open_when_found_and_safe(config, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(tools.os, "startfile", opened.append, raising=False)
    (tmp_path / "Tax Report.pdf").write_text("x")
    (tmp_path / "report.exe").write_text("x")
    box = Toolbox(config)
    assert "find_files first" in box.run("open_file", {"path": str(tmp_path / "Tax Report.pdf")})[0]
    box.run("find_files", {"words": "report"})
    assert box.run("open_file", {"path": str(tmp_path / "Tax Report.pdf")})[0] == "Opened."
    assert "isn't one" in box.run("open_file", {"path": str(tmp_path / "report.exe")})[0]
    assert len(opened) == 1


def test_memory(config):
    box = Toolbox(config)
    box.run("remember", {"fact": "Likes tea"})
    assert "Likes tea" in Brain(config, box, FakeClaude()).system
    box.run("forget", {"words": "tea"})
    assert box.notes() == ""


def test_tasks_stay_in_their_area(config):
    box = Toolbox(config)
    box.run("add_task", {"area": "work", "task": "Check the VM", "due": "4 PM"})
    box.run("add_task", {"area": "personal", "task": "Buy milk"})
    assert "milk" not in box.run("list_tasks", {"area": "work"})[0]
    assert box.run("finish_task", {"task_id": 1})[0] == "Removed."
    assert "VM" not in Toolbox(config).run("list_tasks", {})[0]


def test_optional_tools_follow_config(config):
    assert "control_home_device" not in Toolbox(config).tools
    on = merge(config, {"home_assistant": {"enabled": True}})
    box = Toolbox(on)
    assert "control_home_device" in box.tools
    assert "not allowed" in box.run("control_home_device", {"entity_id": "lock.front", "action": "turn_off"})[0]


def test_small_helpers():
    assert best_match("chrome", ["Google Chrome", "Paint"]) == "Google Chrome"
    assert best_match("zzz", ["Paint"]) is None
    assert is_yes("Yes, please.") and not is_yes("No, don't do it") and not is_yes("hmm")


def test_phone_needs_the_token():
    ears = NS(transcribe=lambda audio: "from audio")
    voice = NS(wav=lambda text: b"RIFF")
    server = phone.make_server(0, NS(ask=lambda heard: f"echo {heard}"), ears, voice, "secret")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"

    def post(path, token):
        request = urllib.request.Request(url + path, b"hello", {"X-Jarvis-Token": token})
        return json.load(urllib.request.urlopen(request))
    with pytest.raises(urllib.error.HTTPError) as error:
        post("/text", "wrong")
    assert error.value.code == 401
    assert post("/text", "secret")["reply"] == "echo hello"
    assert post("/audio", "secret")["heard"] == "from audio"
    server.shutdown()
