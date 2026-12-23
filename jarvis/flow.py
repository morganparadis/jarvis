"""Flow Personal (FlowRMM): see and manage the user's own computers through its MCP server.

Sign-in happens in the browser. The resulting tokens are encrypted for this
Windows account and kept in data/flow.bin."""
import base64
import hashlib
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

from .config import DATA

BASE = "https://personal.flowrmm.com"
MCP = f"{BASE}/api/v1/mcp"
SCOPE = "personal.mcp offline_access"
CALLBACK_PORT = 48714
# Approving stays with the user, in Flow. Screenshots could capture a client's
# screen and would be sent to Claude, so they stay out too.
# Wiping a PC and blind mouse control are too risky by voice, and viewers need Flow's own app.
NEVER = re.compile(r"approv|reject|screen|capture|reimage|remote_input|viewer|^show_", re.I)
MAX_RESULT = 20_000


class FlowError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # never carry the access token to another address


opener = urllib.request.build_opener(NoRedirect)


def post(url, body, headers=None, form=False):
    data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
    kind = "application/x-www-form-urlencoded" if form else "application/json"
    request = urllib.request.Request(url, data, {
        "Content-Type": kind, "Accept": "application/json, text/event-stream",
        "User-Agent": "jarvis-assistant/1.0", **(headers or {})})
    with opener.open(request, timeout=60) as reply:
        return reply.read().decode("utf-8"), reply.headers


def post_json(*args, **kwargs):
    return json.loads(post(*args, **kwargs)[0])


def save(state):
    import win32crypt
    DATA.mkdir(exist_ok=True)
    (DATA / "flow.bin").write_bytes(win32crypt.CryptProtectData(json.dumps(state).encode()))


def load():
    import win32crypt
    file = DATA / "flow.bin"
    if not file.exists():
        raise FlowError("Not signed in to Flow. Run .\\jarvis.ps1 --connect-flow")
    return json.loads(win32crypt.CryptUnprotectData(file.read_bytes())[1])


def store_tokens(client_id, reply, old_refresh=None):
    state = {"client_id": client_id, "access": reply["access_token"],
             "refresh": reply.get("refresh_token", old_refresh),
             "expires": time.time() + reply.get("expires_in", 3600)}
    save(state)
    return state


def sign_in(open_browser=webbrowser.open, timeout=300):
    """OAuth with PKCE: the browser signs in, then hands a one-time code to this PC."""
    redirect = f"http://127.0.0.1:{CALLBACK_PORT}/callback"
    verifier, expected = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
    answer = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            good = url.path == "/callback" and secrets.compare_digest(
                query.get("state", "").encode(), expected.encode())
            if good:
                answer.update(query)
            self.send_response(200 if good else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"You can close this tab and go back to Jarvis." if good else b"Not a valid sign-in.")

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", CALLBACK_PORT), Callback) as server:
        client_id = post_json(f"{BASE}/oauth/register", {
            "client_name": "Jarvis", "redirect_uris": [redirect], "scope": SCOPE,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none"})["client_id"]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        open_browser(f"{BASE}/oauth/authorize?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": redirect, "scope": SCOPE,
            "state": expected, "code_challenge": challenge, "code_challenge_method": "S256", "resource": MCP}))
        server.timeout = 1
        deadline = time.time() + timeout
        while not answer and time.time() < deadline:
            server.handle_request()
    if "code" not in answer:
        raise FlowError(f"Flow sign-in did not finish: {answer.get('error', 'timed out')}")
    if answer.get("iss", BASE).rstrip("/") != BASE:
        raise FlowError("The sign-in reply came from the wrong server.")
    store_tokens(client_id, post_json(f"{BASE}/oauth/token", {
        "grant_type": "authorization_code", "code": answer["code"], "redirect_uri": redirect,
        "client_id": client_id, "code_verifier": verifier, "resource": MCP}, form=True))


class FlowClient:
    """One connection, shared by every channel because refresh tokens may be single-use."""

    def __init__(self):
        self.lock = threading.RLock()
        self.state = load()
        self.headers = {}
        self.next_id = 0
        self._start()

    def _start(self):
        self.headers = {}
        reply = self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "jarvis", "version": "1.0"}})
        self.headers["MCP-Protocol-Version"] = reply["protocolVersion"]
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _refresh(self):
        if not self.state.get("refresh"):
            raise FlowError("Flow sign-in has expired. Run .\\jarvis.ps1 --connect-flow")
        try:
            reply = post_json(f"{BASE}/oauth/token", {
                "grant_type": "refresh_token", "refresh_token": self.state["refresh"],
                "client_id": self.state["client_id"], "resource": MCP}, form=True)
        except urllib.error.HTTPError as error:
            if error.code in (400, 401):
                raise FlowError("Flow sign-in has expired. Run .\\jarvis.ps1 --connect-flow") from None
            raise
        self.state = store_tokens(self.state["client_id"], reply, self.state["refresh"])

    def _send(self, message):
        if time.time() > self.state["expires"] - 60:
            self._refresh()
        for attempt in (1, 2):
            try:
                body, headers = post(MCP, message, {**self.headers, "Authorization": f"Bearer {self.state['access']}"})
                break
            except urllib.error.HTTPError as error:
                if error.code != 401 or attempt == 2:
                    raise
                self._refresh()  # a 401 was refused before running, so sending it again is safe
        if headers.get("Mcp-Session-Id"):
            self.headers["Mcp-Session-Id"] = headers["Mcp-Session-Id"]
        if "text/event-stream" in headers.get("Content-Type", ""):
            events = re.split(r"\r?\n\r?\n", body)
            return [json.loads(data) for event in events if (data := "\n".join(
                line[5:].strip() for line in event.splitlines() if line.startswith("data:")))]
        return [json.loads(body)] if body.strip() else []

    def _rpc(self, method, params):
        with self.lock:
            self.next_id += 1
            wanted = self.next_id
            for reply in self._send({"jsonrpc": "2.0", "id": wanted, "method": method, "params": params}):
                if reply.get("id") == wanted:
                    if "error" in reply:
                        raise FlowError(reply["error"].get("message", "Flow returned an error."))
                    return reply["result"]
            raise FlowError("Flow sent no answer.")

    def list_tools(self):
        tools, cursor = [], None
        while True:
            page = self._rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools += page["tools"]
            cursor = page.get("nextCursor")
            if not cursor:
                return tools

    def call(self, name, arguments):
        params = {"name": name, "arguments": arguments}
        with self.lock:
            try:
                result = self._rpc("tools/call", params)
            except urllib.error.HTTPError as error:
                if error.code != 404 or "Mcp-Session-Id" not in self.headers:
                    raise
                self._start()  # the session expired, so the call never ran
                result = self._rpc("tools/call", params)
        text = "\n".join(part["text"] for part in result.get("content", []) if part.get("type") == "text")
        text = text or json.dumps(result.get("structuredContent") or "No text result.")
        if len(text) > MAX_RESULT:
            text = text[:MAX_RESULT] + "\n[cut off: the result was too long]"
        if result.get("isError"):
            raise FlowError(text)
        return text


class FlowTool:
    """A Flow tool in the shape Toolbox expects."""

    def __init__(self, client, spec, toolbox):
        self.client, self.spec, self.toolbox = client, spec, toolbox
        self.name = f"flow_{spec['name']}"
        self.read_only = (spec.get("annotations") or {}).get("readOnlyHint") is True

    def to_dict(self):
        about = "Flow Personal, for the user's own computers. "
        if not self.read_only:
            about += "Asks the user first, and Flow may also hold it until they approve it there. "
        return {"name": self.name, "description": about + self.spec.get("description", ""),
                "input_schema": self.spec["inputSchema"]}

    def call(self, arguments):
        if not self.read_only:
            details = ", ".join(f"{k}: {v}" for k, v in arguments.items())
            print(f"[Flow request] {self.spec['name']} {json.dumps(arguments)}")
            if len(details) > 200:
                details = details[:200] + ". The rest is in my window"
            action = self.spec["name"].replace("_", " ")
            if not self.toolbox.confirm(f"Should I send this to Flow? {action}. {details}."):
                return "Not sent: the user did not confirm it. From a phone, only read-only Flow tools work."
        self.toolbox.untrusted_seen = True
        return self.client.call(self.spec["name"], arguments)


def usable(specs):
    return [s for s in specs if not NEVER.search(s["name"]) and re.fullmatch(r"[\w-]{1,100}", s["name"], re.A)
            and not s.get("description", "").startswith("App-only")]


_shared = None


def connect():
    """The shared (client, tools), or None if Flow can't be reached. Jarvis runs fine without it."""
    global _shared
    if _shared is None:
        try:
            client = FlowClient()
            _shared = (client, usable(client.list_tools()))
            print(f"Flow Personal is connected ({len(_shared[1])} tools).")
        except Exception as error:
            print(f"Flow Personal is off: {error}")
            _shared = ()
    return _shared or None
