"""Phone calls through Twilio: Jarvis can call the user, and the user can call Jarvis.

Twilio has to reach this PC from the internet, so this server is separate from
the phone app and answers only requests that carry Twilio's signature."""
import base64
import getpass
import hashlib
import hmac
import json
import queue
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import quoteattr

from anthropic import beta_tool

from . import vault
from .config import DATA

API = "https://api.twilio.com/2010-04-01/Accounts/"
TAILSCALE = r"C:\Program Files\Tailscale\tailscale.exe"
PUBLIC_PORT = 8443
WAIT_SECONDS = 8        # Twilio gives up on a request after 15
LATE = timedelta(minutes=15)
CALLS_PER_DAY = 10      # calls cost money, so a mistake can't run up a bill
PIN_FAILURES = 10       # per hour, across all calls
BYE = re.compile(r"^\W*(that's all|that is all|hang up|(good)?bye|goodbye jarvis|bye jarvis)\W*$", re.I)
FILE_LOCK = threading.RLock()


class CallError(Exception):
    pass


# The list of calls to make. It is a file, so it survives a restart.

def read_list():
    file = DATA / "calls.json"
    with FILE_LOCK:
        return json.loads(file.read_text("utf-8")) if file.exists() else {"next": 1, "waiting": [], "made": []}


def write_list(state):
    (DATA / "calls.json").write_text(json.dumps(state, indent=1), "utf-8")


def tools():
    @beta_tool
    def call_me(message: str, when: str = "") -> str:
        """Phone the user, now or at a set time, and tell them something. Only ever calls the user's own number.
        Use it when they ask for a call. Jarvis must be running at that time.

        Args:
            message: What to say when they pick up, in one or two spoken sentences.
            when: Local time as YYYY-MM-DDTHH:MM. Leave empty to call right away.
        """
        due = datetime.strptime(when, "%Y-%m-%dT%H:%M") if when else datetime.now()
        if due < datetime.now() - timedelta(minutes=1):
            return "That time has already passed."
        with FILE_LOCK:
            state = read_list()
            state["waiting"].append({"id": state["next"], "when": due.isoformat(), "message": message[:1000]})
            state["next"] += 1
            write_list(state)
        return f"Call {state['next'] - 1} is set for {due:%A, %B %d at %I:%M %p}." if when else "Calling now."

    @beta_tool
    def list_calls() -> str:
        """List the phone calls that are scheduled."""
        return "\n".join(f"{c['id']}: {datetime.fromisoformat(c['when']):%A, %B %d at %I:%M %p}: {c['message']}"
                         for c in read_list()["waiting"]) or "None."

    @beta_tool
    def cancel_call(call_id: int) -> str:
        """Cancel a scheduled phone call.

        Args:
            call_id: Number from list_calls.
        """
        with FILE_LOCK:
            state = read_list()
            left = [c for c in state["waiting"] if c["id"] != call_id]
            if len(left) == len(state["waiting"]):
                return "There is no call with that number."
            state["waiting"] = left
            write_list(state)
        return "Canceled."

    return [call_me, list_calls, cancel_call]


def twilio(settings, path, form=None):
    login = base64.b64encode(f"{settings['sid']}:{settings['token']}".encode()).decode()
    data = None if form is None else urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(f"{API}{settings['sid']}/{path}", data, {"Authorization": f"Basic {login}"})
    try:
        with urllib.request.urlopen(request, timeout=15) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        try:
            detail = json.load(error).get("message", "")
        except ValueError:
            detail = ""
        raise CallError(f"Twilio said no ({error.code}): {detail}") from None
    except OSError as error:
        raise CallError(f"Can't reach Twilio: {error}") from None


def signature(token, url, params):
    text = url + "".join(k + v for k, v in sorted(params))
    return base64.b64encode(hmac.new(token.encode(), text.encode(), hashlib.sha1).digest()).decode()


class Call:
    def __init__(self):
        self.started = time.monotonic()
        self.allowed = False
        self.tries = 0
        self.silences = 0
        self.sounds = queue.Queue()  # sound addresses ready to play; None ends a reply
        self.thinking = False


class Line:
    """Answers and places calls. `brain` is this line's own conversation."""

    def __init__(self, settings, brain, voice, announce=print):
        self.settings, self.brain, self.voice, self.announce = settings, brain, voice, announce
        self.calls = {}
        self.outgoing = {}  # one-time code in the call's address -> what to play
        self.audio = {}     # one-time code -> (time, WAV)
        self.failures = []
        self.lock = threading.Lock()

    # Placing calls

    def place(self, message):
        code = secrets.token_urlsafe(16)
        self.outgoing[code] = self.play("Hello, it's Jarvis.", message)  # ready before the phone rings
        twilio(self.settings, "Calls.json", {
            "To": self.settings["mine"], "From": self.settings["number"], "Timeout": 30,
            "Url": f"{self.settings['url']}/voice?code={code}"})

    def check_schedule(self):
        now = datetime.now()
        with FILE_LOCK:
            state = read_list()
            due = [c for c in state["waiting"] if datetime.fromisoformat(c["when"]) <= now]
            if not due:
                return
            state["waiting"] = [c for c in state["waiting"] if c not in due]
            state["made"] = [t for t in state["made"] if now - datetime.fromisoformat(t) < timedelta(days=1)]
            go = []
            for call in due:
                if now - datetime.fromisoformat(call["when"]) > LATE:
                    self.announce(f"I was closed when I should have called you. The message was: {call['message']}")
                elif len(state["made"]) >= CALLS_PER_DAY:
                    self.announce(f"I've hit my daily limit for calls. The message was: {call['message']}")
                else:
                    state["made"].append(now.isoformat())
                    go.append(call)
            write_list(state)
        for call in go:
            try:
                self.place(call["message"])
            except CallError as error:
                print(f"[calls] {error}")
                self.announce(f"I couldn't call you. The message was: {call['message']}")

    def run_schedule(self):
        while True:
            try:
                self.check_schedule()
            except Exception as error:
                print(f"[calls] {error!r}")
            time.sleep(3)

    # Answering Twilio. Each step returns TwiML, Twilio's instructions for the call.

    def sound(self, text):
        code = secrets.token_urlsafe(16)
        old = time.monotonic() - 900
        with self.lock:
            self.audio = {k: v for k, v in self.audio.items() if v[0] > old}
            self.audio[code] = (time.monotonic(), self.voice.wav(text))
        return f"{self.settings['url']}/sound/{code}.wav"

    def play(self, *texts):
        return "".join(f"<Play>{self.sound(t)}</Play>" for t in texts)

    def link(self, path):
        return quoteattr(f"{self.settings['url']}/{path}")

    def listen(self, inside=""):
        return (f'<Gather input="speech" action={self.link("heard")} speechTimeout="auto" timeout="6" '
                f'language="en-US" actionOnEmptyResult="true">{inside}</Gather>')

    def ask_pin(self, inside):
        return (f'<Gather input="dtmf" action={self.link("pin")} numDigits="{len(self.settings["pin"])}" '
                f'timeout="12">{inside}</Gather><Hangup/>')

    def step(self, path, query, form):
        sid = form.get("CallSid", "")
        if path == "/voice":
            now = time.monotonic()
            self.calls = {k: c for k, c in self.calls.items() if now - c.started < 4 * 3600}
            call = self.calls[sid] = Call()
            greeting = self.outgoing.pop(query.get("code", ""), None)
            if greeting:  # Jarvis dialed the user's own number
                call.allowed = True
                return self.listen(greeting)
            self.failures = [t for t in self.failures if now - t < 3600]
            if form.get("From") != self.settings["mine"] or len(self.failures) >= PIN_FAILURES:
                return "<Reject/>"
            return self.ask_pin(self.play("Jarvis here. Please enter your PIN."))  # caller ID can be faked
        call = self.calls.get(sid)
        if not call:
            return "<Hangup/>"
        if path == "/pin":
            if hmac.compare_digest(form.get("Digits", "").encode(), self.settings["pin"].encode()):
                call.allowed = True
                return self.listen(self.play("Good to hear from you. What can I do?"))
            call.tries += 1
            self.failures.append(time.monotonic())
            if call.tries >= 3 or len(self.failures) >= PIN_FAILURES:
                return "<Hangup/>"
            return self.ask_pin(self.play("That's not it. Try again."))
        if not call.allowed:
            return "<Hangup/>"
        if path == "/heard" and not call.thinking:
            text = form.get("SpeechResult", "").strip()
            if not text:
                call.silences += 1
                return self.play("I'll let you go. Goodbye.") + "<Hangup/>" if call.silences > 1 else self.listen(
                    self.play("Are you still there?"))
            call.silences = 0
            if BYE.match(text):
                return self.play("Goodbye.") + "<Hangup/>"
            call.thinking = True
            threading.Thread(target=self.think, args=(call, text), daemon=True).start()
        return self.answer(call)

    def think(self, call, text):
        try:
            self.brain.ask(text, lambda sentence: call.sounds.put(self.sound(sentence)))
        except Exception as error:
            print(f"[calls] {error!r}")
        call.sounds.put(None)

    def answer(self, call):
        """Play what is ready, then come back for the rest."""
        ready = []
        try:
            item = call.sounds.get(timeout=WAIT_SECONDS)
            while item:
                ready.append(f"<Play>{item}</Play>")
                item = call.sounds.get_nowait()
            call.thinking = False
            return self.listen("".join(ready))
        except queue.Empty:
            return "".join(ready) + f'<Redirect method="POST">{self.settings["url"]}/more</Redirect>'


def make_server(port, line):
    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def reply(self, status, body=b"", kind="text/xml"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def signed(self, params=()):
            url = line.settings["url"] + self.path
            plain = url.replace(f":{PUBLIC_PORT}/", "/", 1)  # Twilio may leave the port out
            given = self.headers.get("X-Twilio-Signature", "").encode()
            return any([hmac.compare_digest(signature(line.settings["token"], u, params).encode(), given)
                        for u in (url, plain)])

        def do_GET(self):
            code = re.fullmatch(r"/sound/([\w-]+)\.wav", self.path)
            found = code and line.audio.get(code[1])  # the random name is the key
            self.reply(200, found[1], "audio/wav") if found else self.reply(403)

        def do_POST(self):
            size = self.headers.get("Content-Length", "")
            if not size.isdigit() or int(size) > 50_000:
                return self.reply(413)
            params = urllib.parse.parse_qsl(self.rfile.read(int(size)).decode("utf-8", "replace"), keep_blank_values=True)
            if not self.signed(params):
                return self.reply(403)
            url = urllib.parse.urlparse(self.path)
            try:
                steps = line.step(url.path, dict(urllib.parse.parse_qsl(url.query)), dict(params))
            except Exception as error:
                print(f"[calls] {error!r}")
                steps = "<Hangup/>"
            self.reply(200, f'<?xml version="1.0" encoding="UTF-8"?><Response>{steps}</Response>'.encode())

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def start(port, line):
    server = make_server(port, line)
    for job in (server.serve_forever, line.run_schedule):
        threading.Thread(target=job, daemon=True).start()
    print(f"Calls are on. Jarvis's number is {line.settings['number']}.")
    return server


def tailscale_name():
    """This PC's address on Tailscale, such as pc.tail1234.ts.net."""
    try:
        reply = subprocess.run([TAILSCALE, "status", "--json"], capture_output=True, text=True, encoding="utf-8",
                               timeout=20)
        return json.loads(reply.stdout)["Self"]["DNSName"].rstrip(".")
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        raise CallError("Tailscale isn't installed or signed in on this PC yet.") from None


def phone_number(text):
    digits = re.sub(r"\D", "", text)
    digits = "1" + digits if len(digits) == 10 else digits
    if not 11 <= len(digits) <= 15:
        raise CallError("That doesn't look like a phone number.")
    return "+" + digits


def connect():
    """Ask for the Twilio details and point the number at this PC."""
    url = f"https://{tailscale_name()}:{PUBLIC_PORT}"
    settings = {"url": url, "sid": input("Twilio Account SID (starts with AC): ").strip(),
                "token": getpass.getpass("Twilio Auth Token (stays hidden): ").strip(),
                "number": phone_number(input("Your Twilio phone number: ")),
                "mine": phone_number(input("Your own cell number: ")),
                "pin": getpass.getpass("Choose a PIN of 6 to 10 digits for calling Jarvis (stays hidden): ").strip()}
    if not re.fullmatch(r"AC[0-9a-f]{32}", settings["sid"]):
        raise CallError("The Account SID should be AC followed by 32 letters and numbers.")
    if not re.fullmatch(r"[0-9]{6,10}", settings["pin"]):
        raise CallError("The PIN has to be 6 to 10 digits.")
    query = urllib.parse.urlencode({"PhoneNumber": settings["number"]})
    owned = twilio(settings, f"IncomingPhoneNumbers.json?{query}")["incoming_phone_numbers"]
    if not owned:
        raise CallError(f"{settings['number']} isn't a number on that Twilio account.")
    twilio(settings, f"IncomingPhoneNumbers/{owned[0]['sid']}.json", {"VoiceUrl": f"{url}/voice", "VoiceMethod": "POST"})
    vault.save(DATA / "twilio.bin", settings)
    return settings
