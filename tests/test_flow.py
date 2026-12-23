"""Flow sign-in and calls against a stand-in server that follows the same public protocol."""
import base64
import hashlib
import json
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace as NS

import pytest

from jarvis import flow

TOOLS = [
    {"name": "list_computers", "description": "List.", "inputSchema": {"type": "object"},
     "annotations": {"readOnlyHint": True}},
    {"name": "run_command", "description": "Run.", "inputSchema": {"type": "object"}},
    {"name": "approve_action", "description": "Approve.", "inputSchema": {"type": "object"}},
    {"name": "take_screenshot", "description": "Look.", "inputSchema": {"type": "object"}},
]


@pytest.fixture
def server(tmp_path, monkeypatch):
    log = NS(calls=[], good="", refreshes=0, challenge="", session="s1")

    class Fake(BaseHTTPRequestHandler):
        def send(self, status, body, kind="application/json", **headers):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            for key, value in headers.items():
                self.send_header(key.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body.encode())

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
            if self.path == "/oauth/register":
                return self.send(201, '{"client_id": "c1"}')
            if self.path == "/oauth/token":
                form = dict(urllib.parse.parse_qsl(raw))
                if form["grant_type"] == "authorization_code":
                    digest = hashlib.sha256(form["code_verifier"].encode()).digest()
                    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == log.challenge
                else:
                    log.refreshes += 1
                    if form["refresh_token"] != f"r-{log.good}":
                        return self.send(400, '{"error": "invalid_grant"}')
                log.good = f"token{log.refreshes}"
                return self.send(200, json.dumps({"access_token": log.good, "expires_in": 3600,
                                                  "refresh_token": f"r-{log.good}"}))
            if self.headers["Authorization"] != f"Bearer {log.good}":
                return self.send(401, "{}")
            message = json.loads(raw)
            method = message["method"]
            if method == "initialize":
                result = {"protocolVersion": "2025-06-18", "capabilities": {}}
                return self.send(200, json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}),
                                 Mcp_Session_Id=log.session)
            if self.headers["Mcp-Session-Id"] != log.session:
                return self.send(404, "{}")
            if "id" not in message:
                return self.send(202, "")
            if method == "tools/list":
                result = {"tools": TOOLS}
            else:
                log.calls.append(message["params"])
                result = {"content": [{"type": "text", "text": "ok"}]}
            reply = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
            self.send(200, f"event: message\ndata: {reply}\n\n", "text/event-stream")

        def log_message(self, *args):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{http.server_port}"
    monkeypatch.setattr(flow, "BASE", base)
    monkeypatch.setattr(flow, "MCP", base + "/mcp")
    monkeypatch.setattr(flow, "DATA", tmp_path)

    def browser(url):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        log.challenge = query["code_challenge"]

        def visit():
            for state in ("forged", query["state"]):
                link = query["redirect_uri"] + "?" + urllib.parse.urlencode({"code": "x", "state": state})
                try:
                    urllib.request.urlopen(link).read()
                except urllib.error.HTTPError:
                    pass
        threading.Thread(target=visit, daemon=True).start()
    flow.sign_in(browser, timeout=10)
    yield log
    http.shutdown()


def test_sign_in_and_storage(server, tmp_path):
    assert flow.load()["access"] == "token0"
    assert b"token0" not in (tmp_path / "flow.bin").read_bytes()


def test_expired_access_and_session_recover(server):
    client = flow.FlowClient()
    client.state["access"] = "stale"
    assert len(client.list_tools()) == 4 and server.refreshes == 1
    server.session = "s2"
    assert client.call("list_computers", {}) == "ok"
    assert len(server.calls) == 1


def test_expired_sign_in_says_what_to_do(server):
    client = flow.FlowClient()
    client.state.update(access="stale", refresh="stale")
    with pytest.raises(flow.FlowError, match="--connect-flow"):
        client.list_tools()


def test_approval_rules(server):
    client = flow.FlowClient()
    specs = flow.usable(client.list_tools())
    assert [s["name"] for s in specs] == ["list_computers", "run_command"]
    asked = []
    box = NS(confirm=lambda q: asked.append(q) or False, untrusted_seen=False)
    look, run = (flow.FlowTool(client, s, box) for s in specs)
    assert look.call({}) == "ok" and asked == [] and box.untrusted_seen
    assert "Not sent" in run.call({"command": "whoami"})
    assert "whoami" in asked[0] and len(server.calls) == 1
    box.confirm = lambda question: True
    assert run.call({"command": "whoami"}) == "ok"


def test_real_tool_names_that_stay_out():
    kept = ["list_computers", "run_command", "request_reboot", "get_patch_status"]
    out = ["take_screenshot", "remote_input", "request_reimage", "decide_action_approval", "begin_remote_viewer",
           "show_my_computers"]
    specs = [{"name": n, "description": ""} for n in kept + out]
    specs.append({"name": "new_thing", "description": "App-only: something."})
    assert [s["name"] for s in flow.usable(specs)] == kept
