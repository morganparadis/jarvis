"""Fast tests for connectors, lights, and calls. Stand-ins replace every outside service."""
import base64
import email
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace as NS

import pytest

from jarvis import calls, connectors, google, nanoleaf, vault
from jarvis.brain import Brain
from jarvis.tools import Toolbox
from test_logic import FakeClaude, config, merge, text  # noqa: F401

OUTLOOK = "mcp__claude_ai_Microsoft_365__"
ACCOUNT = [
    {"name": "claude.ai Microsoft 365", "status": "connected", "tools": [{"name": n, "annotations": a} for n, a in (
        ("outlook_email_search", {"readOnly": True}), ("outlook_calendar_search", {"readOnly": True}),
        ("read_resource", {"readOnly": True}), ("sharepoint_search", {"readOnly": True}),
        ("outlook_create_draft", {}), ("outlook_create_event", {}), ("outlook_send_mail", {"destructive": True}))]},
    {"name": "claude.ai Slack", "status": "connected", "tools": [{"name": "slack_send_message"}]},
]


class FakeAccount(FakeClaude):
    async def get_mcp_status(self):
        return {"mcpServers": ACCOUNT}


@pytest.fixture
def account(config, monkeypatch):
    monkeypatch.setattr(connectors, "_found", {})
    find = connectors.find
    monkeypatch.setattr(connectors, "find", lambda c, e: find(c, e, FakeAccount()))
    return merge(config, {"microsoft365": {"enabled": True}})


def test_only_email_and_calendar_tools_get_in(account):
    claude = FakeAccount(text("Hi."))
    Brain(account, Toolbox(account), claude).ask("hi")
    options = claude.options[0]
    mine = {t.split("claude_ai_")[1] for t in options.allowed_tools if "claude_ai" in t}
    assert mine == {f"Microsoft_365__{n}" for n in ("outlook_email_search", "outlook_calendar_search", "read_resource",
                    "outlook_create_draft", "outlook_create_event")} 
    assert "mcp__claude_ai_Slack" in options.disallowed_tools and OUTLOOK + "outlook_send_mail" in options.disallowed_tools


def test_connector_guard(account):
    answers = []
    box = Toolbox(account, confirm=lambda question: answers.append(question) or len(answers) > 1)
    brain = Brain(account, box, FakeAccount(text("Hi.")))
    brain.ask("hi")

    def denied(name, **arguments):
        reply = brain._run(brain._connector({"tool_name": name, "tool_input": arguments}, None, None))
        return bool(reply)
    assert denied("mcp__claude_ai_Slack__slack_send_message") and denied(OUTLOOK + "outlook_send_mail")
    assert not denied(OUTLOOK + "outlook_email_search", query="x") and box.untrusted_seen
    assert denied(OUTLOOK + "read_resource", uri="file:///drive/secret.docx")
    assert not denied(OUTLOOK + "read_resource", uri="mail:///messages/1")
    event = {"subject": "Lunch", "start": {"dateTime": "2026-12-24T12:00:00"}, "attendees": [{}, {}]}
    assert denied(OUTLOOK + "outlook_create_event", **event)  # the user said no
    assert not denied(OUTLOOK + "outlook_create_event", **event)  # and then yes
    assert answers[0] == "Should I add Lunch on 2026-12-24 at 12:00 and email an invitation to 2 people?"


def test_warm_conversation_picks_up_new_memories(config):
    claude = FakeClaude(text("One."))
    box = Toolbox(config)
    brain = Brain(config, box, claude)
    brain._run(brain._open())
    box.run("remember", {"fact": "Likes tea"})
    brain.ask("hi")
    assert len(claude.options) == 2 and "Likes tea" in claude.options[1].system_prompt


def test_nanoleaf(tmp_path, monkeypatch):
    seen = []

    class Panels(BaseHTTPRequestHandler):
        def do_PUT(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Panels)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = urllib.request.Request
    monkeypatch.setattr(nanoleaf.urllib.request, "Request", lambda url, *a, **k: real(
        url.replace(":16021", f":{server.server_port}"), *a, **k))
    assert nanoleaf.tools(tmp_path / "none.bin") == []
    vault.save(tmp_path / "n.bin", [{"id": "A", "address": "127.0.0.1", "token": "tok", "name": "Lines F7"},
                                   {"id": "B", "address": "127.0.0.1", "token": "two", "name": "Canvas"}])
    assert b"tok" not in (tmp_path / "n.bin").read_bytes()
    control = nanoleaf.tools(tmp_path / "n.bin")[0]
    assert control.call({"lights": "lines", "power": "on", "color": "blue", "brightness": 40}) == "Done."
    assert seen == [("/api/v1/tok/state", {"on": {"value": True}, "hue": {"value": 225}, "sat": {"value": 100},
                                           "brightness": {"value": 40}})]
    seen.clear()
    control.call({"power": "off"})
    assert [path for path, _ in seen] == ["/api/v1/tok/state", "/api/v1/two/state"]
    with pytest.raises(nanoleaf.NanoleafError, match="There are: Lines F7, Canvas"):
        control.call({"lights": "disco", "power": "on"})
    assert "Pick a color" in control.call({"color": "plaid"})
    server.shutdown()


@pytest.fixture
def line(tmp_path, monkeypatch):
    monkeypatch.setattr(calls, "DATA", tmp_path)
    monkeypatch.setattr(calls, "WAIT_SECONDS", 0.3)
    settings = {"url": "https://pc.example.ts.net:8443", "sid": "AC1", "token": "secret", "number": "+15550001111",
                "mine": "+15552223333", "pin": "246810"}

    def ask(heard, say):
        say(f"You said {heard}.")
        if "slow" in heard:
            threading.Event().wait(0.5)
        say("Done.")
    line = calls.Line(settings, NS(ask=ask), NS(wav=lambda t: t.encode()), announce=lambda t: line.said.append(t))
    line.said = []
    server = calls.make_server(0, line)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def twilio(path, signed=True, **form):
        params = [(k, v) for k, v in form.items()]
        key = "secret" if signed else "wrong"
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", urllib.parse.urlencode(params).encode(),
                                         {"X-Twilio-Signature": calls.signature(key, settings["url"] + path, params)})
        reply = urllib.request.urlopen(request).read().decode()
        spoken = []
        for part in reply.split("/sound/")[1:]:
            address = f"http://127.0.0.1:{server.server_port}/sound/{part.split('<')[0]}"
            spoken.append(urllib.request.urlopen(address).read().decode())
        return reply, spoken
    line.twilio = twilio
    yield line
    server.shutdown()


def test_signature_matches_twilios_published_example():
    url = "https://example.com/myapp.php?foo=1&bar=2"
    params = {"CallSid": "CA1234567890ABCDE", "Caller": "+14158675310", "Digits": "1234", "From": "+14158675310",
              "To": "+18005551212"}
    assert calls.signature("12345", url, params.items()) == "L/OH5YylLD5NRKLltdqwSvS0BnU="


def test_incoming_call_needs_twilio_the_right_phone_and_the_pin(line):
    me = {"CallSid": "C1", "From": "+15552223333"}
    with pytest.raises(urllib.error.HTTPError) as error:
        line.twilio("/voice", signed=False, **me)
    assert error.value.code == 403
    assert "<Reject/>" in line.twilio("/voice", CallSid="C2", From="+15559999999")[0]
    assert "PIN" in line.twilio("/voice", **me)[1][0]
    assert "<Hangup/>" in line.twilio("/heard", SpeechResult="open the garage", **me)[0]
    assert "not it" in line.twilio("/pin", Digits="000000", **me)[1][0]
    assert 'input="speech"' in line.twilio("/pin", Digits="246810", **me)[0]
    assert line.twilio("/heard", SpeechResult="hello", **me)[1][0] == "You said hello."
    assert "<Hangup/>" in line.twilio("/heard", SpeechResult="Goodbye.", **me)[0]


def test_too_many_wrong_pins_locks_the_line(line):
    for n in range(4):
        me = {"CallSid": f"C{n}", "From": "+15552223333"}
        line.twilio("/voice", **me)
        for _ in range(3):
            line.twilio("/pin", Digits="1", **me)
    assert "<Reject/>" in line.twilio("/voice", CallSid="C9", From="+15552223333")[0]


def test_slow_answers_play_as_they_come(line):
    me = {"CallSid": "C1", "From": "+15552223333"}
    line.twilio("/voice", **me)
    line.twilio("/pin", Digits="246810", **me)
    reply, heard = line.twilio("/heard", SpeechResult="slow", **me)
    for _ in range(5):
        if "<Redirect" not in reply:
            break
        reply, more = line.twilio("/more", **me)
        heard += more
    assert heard == ["You said slow.", "Done."] and "<Gather" in reply


def test_scheduled_calls(line, monkeypatch):
    placed = []
    monkeypatch.setattr(calls, "twilio", lambda settings, path, form=None: placed.append(form))
    call_me, list_calls, cancel_call = calls.tools()
    later = datetime.now() + timedelta(hours=1)
    assert "1 is set" in call_me.call({"message": "Dentist soon.", "when": f"{later:%Y-%m-%dT%H:%M}"})
    line.check_schedule()
    assert not placed and "Dentist" in list_calls.call({})
    assert cancel_call.call({"call_id": 1}) == "Canceled." and list_calls.call({}) == "None."
    call_me.call({"message": "Take out the trash."})
    line.check_schedule()
    line.check_schedule()
    assert len(placed) == 1 and placed[0]["To"] == "+15552223333"
    path = placed[0]["Url"].removeprefix(line.settings["url"])
    assert "Take out the trash." in line.twilio(path, CallSid="C5", From="+15550001111")[1]
    assert "<Reject/>" in line.twilio(path, CallSid="C6", From="+15550001111")[0]  # the code works once
    state = calls.read_list()
    state["waiting"] = [{"id": 9, "when": (datetime.now() - timedelta(hours=2)).isoformat(), "message": "Old."}]
    state["made"] = [datetime.now().isoformat()] * calls.CALLS_PER_DAY
    calls.write_list(state)
    line.check_schedule()
    call_me.call({"message": "One too many."})
    line.check_schedule()
    assert len(placed) == 1 and "Old." in line.said[0] and "daily limit" in line.said[1]


def test_phone_numbers():
    assert calls.phone_number("(555) 222-3333") == "+15552223333"
    with pytest.raises(calls.CallError):
        calls.phone_number("911")


@pytest.fixture
def fake_google(tmp_path, monkeypatch):
    log = NS(posts=[], good="a0", scopes=google.SCOPES, seen=[])

    def encoded(words):
        return {"data": base64.urlsafe_b64encode(words.encode()).decode().rstrip("=")}
    pages = {
        "/mail/profile": {"emailAddress": "me@example.com"},
        "/mail/messages": {"messages": [{"id": "m1"}, {"id": "m2"}]},
        "/mail/messages/m1": {"internalDate": "1797987600000", "payload": {
            "headers": [{"name": "From", "value": "Alex"}, {"name": "Subject", "value": "Dinner"}],
            "mimeType": "multipart/alternative", "parts": [
                {"mimeType": "text/html", "body": encoded("<p>wrong one</p>")},
                {"mimeType": "text/plain", "body": encoded("Seven works.")}]}},
        "/mail/messages/m2": {"internalDate": "1797987600000", "payload": {
            "headers": [], "mimeType": "text/html", "body": encoded("<style>x{}</style><b>Sale &amp; more</b>")}},
        "/cal/users/me/calendarList": {"items": [{"id": "a@b.c", "summary": "Home", "selected": True}, {"id": "off"}]},
        "/cal/calendars/a%40b.c/events": {"items": [
            {"summary": "Trip", "start": {"date": "2026-12-26"}, "end": {"date": "2026-12-28"}},
            {"summary": "Dentist", "location": "Main St", "start": {"dateTime": "2026-12-24T15:30:00Z"},
             "end": {"dateTime": "2026-12-24T16:30:00Z"}}]},
    }

    class Fake(BaseHTTPRequestHandler):
        def send(self, status, body):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def allowed(self):
            return self.headers["Authorization"] == f"Bearer {log.good}"

        def do_GET(self):
            log.seen.append(self.path)
            page = pages.get(self.path.split("?")[0])
            self.send(200, page) if self.allowed() and page else self.send(403, {"error": {"message": "API is off"}})

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
            if self.path != "/token":
                log.posts.append((self.path, json.loads(raw)))
                return self.send(200 if self.allowed() else 401, {})
            form = dict(urllib.parse.parse_qsl(raw))
            if form["grant_type"] == "refresh_token" and form["refresh_token"] != "r0":
                return self.send(400, {"error": "invalid_grant"})
            assert form["client_secret"] == "shh"
            self.send(200, {"access_token": log.good, "expires_in": 3600, "refresh_token": "r0",
                            "scope": " ".join(google.PREFIX + s for s in log.scopes)})

        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    for name, path in (("TOKEN", "/token"), ("GMAIL", "/mail"), ("CALENDAR", "/cal")):
        monkeypatch.setattr(google, name, base + path)
    app = tmp_path / "client_secret_1.json"
    app.write_text('{"installed": {"client_id": "c", "client_secret": "shh"}}')

    def browser(url):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        link = query["redirect_uri"] + "?" + urllib.parse.urlencode({"code": "x", "state": query["state"]})
        threading.Thread(target=lambda: urllib.request.urlopen(link).read(), daemon=True).start()
    log.file = tmp_path / "google.bin"
    log.sign_in = lambda: google.sign_in(log.file, google.find_app_file(tmp_path), browser, timeout=10)
    yield log
    server.shutdown()


def test_google(fake_google):
    fake_google.sign_in()
    assert google.Google(fake_google.file).check() == "me@example.com"
    assert b"shh" not in fake_google.file.read_bytes()
    said = []
    box = NS(untrusted_seen=False, confirm=lambda question: said.append(question) or len(said) > 1)
    search, draft, read, add = google.tools(fake_google.file, box)
    mail = search.call({})
    assert "From: Alex" in mail and "Seven works." in mail and "wrong one" not in mail and "Sale & more" in mail
    assert box.untrusted_seen
    days = read.call({"start_date": "2026-12-24", "days": 5}).splitlines()
    assert "Dentist at Main St (Home)" in days[0] and "all day through Sunday December 27: Trip" in days[1]
    assert not any("off" in path for path in fake_google.seen)
    assert "not been sent" in draft.call({"to": "a@example.com", "subject": "Hi", "body": "See you."})
    path, body = fake_google.posts.pop()
    message = email.message_from_bytes(base64.urlsafe_b64decode(body["message"]["raw"]))
    assert path == "/mail/drafts" and message["To"] == "a@example.com" and "See you." in message.get_payload()
    event = {"title": "Lunch", "start": "2026-12-24T12:00", "end": "2026-12-24T13:00"}
    assert "Not added" in add.call(event) and not fake_google.posts
    assert add.call(event) == "Added." and fake_google.posts[0][0] == "/cal/calendars/primary/events"


def test_google_problems_are_explained(fake_google, tmp_path):
    with pytest.raises(google.GoogleError, match="Downloads"):
        google.find_app_file(tmp_path / "empty")
    fake_google.scopes = google.SCOPES[1:]
    with pytest.raises(google.GoogleError, match="tick them all"):
        fake_google.sign_in()
    fake_google.scopes = google.SCOPES
    fake_google.sign_in()
    account = google.Google(fake_google.file)
    account.token()
    account.access = "stale"
    with pytest.raises(google.GoogleError, match="API is off"):
        account.check()
    account.state["refresh"], account.expires = "gone", 0
    with pytest.raises(google.GoogleError, match="--connect-google"):
        account.check()


def test_pairing_keeps_earlier_panels(tmp_path, monkeypatch):
    file = tmp_path / "n.bin"
    vault.save(file, [{"id": "A", "address": "1", "token": "old"}, {"id": "B", "address": "2", "token": "stale"}])
    monkeypatch.setattr(nanoleaf, "discover", lambda seconds=6: [("B", "3", "Canvas")])
    monkeypatch.setattr(nanoleaf, "request", lambda *args: {"auth_token": "new"})
    monkeypatch.setattr(nanoleaf.time, "sleep", lambda seconds: None)
    nanoleaf.pair(file)
    assert vault.load(file) == [{"id": "A", "address": "1", "token": "old"}, {"id": "B", "address": "3", "name": "Canvas",
                                 "token": "new"}]


def test_both_kinds_of_nanoleaf_announcement():
    aurora = b"HTTP/1.1 200 OK\r\nnl-deviceid: AA:BB\r\nnl-devicename: Light Panels 1\r\n\r\n"
    assert nanoleaf.identify(aurora) == ("AA:BB", "Light Panels 1")
    assert nanoleaf.identify(b"HTTP/1.1 200 OK\r\nSERVER: a speaker\r\n\r\n") is None
    question = nanoleaf.MDNS_QUESTION[12:]
    canvas = (b"\0\0\x84\0\0\1\0\1\0\0\0\1" + question + b"\xc0\x0c\0\x0c\0\1\0\0\0\x78\0\x0e\x0bCanvas ABCD\xc0\x0c"
              + b"\xc0\x30\0\x10\x80\1\0\0\0\x78\0\x15\x14id=12:34:56:78:9A:BC")
    assert nanoleaf.identify(canvas) == ("12:34:56:78:9A:BC", "Canvas ABCD")
    assert nanoleaf.identify(canvas.replace(b"_nanoleafapi", b"_other_thing")) is None
