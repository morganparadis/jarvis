"""Fast tests: no microphone, network, or API key needed."""
import json
import threading
import urllib.error
import urllib.request
from types import SimpleNamespace as NS

import pytest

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


class FakeStream:
    def __init__(self, texts, blocks, stop):
        self.texts, self.blocks, self.stop = texts, blocks, stop

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def __iter__(self):
        for text in self.texts:
            yield NS(type="text", text=text)

    def get_final_message(self):
        return NS(content=self.blocks, stop_reason=self.stop, container=None,
                  usage=NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                           cache_creation_input_tokens=0))


def fake_client(*streams):
    calls, left = [], list(streams)

    def stream(**kwargs):
        calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return left.pop(0)
    return NS(beta=NS(messages=NS(stream=stream)), calls=calls)


def text(*parts):
    return FakeStream(parts, [NS(type="text", text="".join(parts))], "end_turn")


def test_reply_is_split_into_sentences(config):
    said = []
    client = fake_client(text("Good eve", "ning. All is", " well."))
    assert Brain(config, Toolbox(config), client).ask("hi", said.append) == "Good evening. All is well."
    assert said == ["Good evening.", "All is well."]


def test_tool_round_trip(config):
    use = NS(type="tool_use", id="t1", name="set_timer", input={"seconds": 60, "label": "tea"})
    client = fake_client(FakeStream([], [use], "tool_use"), text("Timer set."))
    box = Toolbox(config)
    Brain(config, box, client).ask("one minute tea timer")
    result = client.calls[1]["messages"][-1]["content"][0]
    assert result["tool_use_id"] == "t1" and not result["is_error"] and "tea" in box.timers
    box.run("cancel_timer", {"label": "tea"})


def test_interruption_drops_the_turn(config):
    cancel = threading.Event()
    client = fake_client(text("One. ", "Two. "), text("Hello."))
    brain = Brain(config, Toolbox(config), client)
    assert brain.ask("count", lambda s: cancel.set(), cancel) == "One."
    brain.ask("hi")
    assert len(client.calls[1]["messages"]) == 1
    assert "cut off" in client.calls[1]["messages"][0]["content"]


def test_refusal_is_spoken_and_dropped(config):
    brain = Brain(config, Toolbox(config), fake_client(FakeStream([], [], "refusal")))
    assert "can't help" in brain.ask("x") and brain.messages == []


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
    assert "Likes tea" in Brain(config, box, fake_client()).system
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
    assert "read_email" not in Toolbox(config).tools
    on = merge(config, {"outlook": {"enabled": True}, "home_assistant": {"enabled": True}})
    box = Toolbox(on)
    assert {"read_email", "draft_email", "control_home_device"} <= set(box.tools)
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
