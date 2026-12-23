"""Personal Gmail and Google Calendar, signed in directly rather than through the Claude account.

The user makes their own Google app (README explains how), so the sign-in is
between them and Google. It is encrypted for this Windows account in data/google.bin."""
import base64
import html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

from anthropic import beta_tool

from . import oauth, vault

SIGN_IN = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR = "https://www.googleapis.com/calendar/v3"
PORT = 48715
# Google has no drafts-only permission: gmail.compose could also send. Nothing here does.
SCOPES = ["gmail.readonly", "gmail.compose", "calendar.calendarlist.readonly", "calendar.events.readonly",
          "calendar.events.owned"]
PREFIX = "https://www.googleapis.com/auth/"


class GoogleError(Exception):
    pass


def fetch(url, body=None, token=None, form=False):
    data = None
    if body is not None:
        data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
    headers = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=20) as reply:
        return json.load(reply)


def explain(error):
    """Google's own message, from its two error formats."""
    try:
        body = json.load(error)
    except ValueError:
        return f"error {error.code}"
    detail = body.get("error")
    return detail.get("message", "") if isinstance(detail, dict) else f"{detail}: {body.get('error_description', '')}"


def find_app_file(folder=None):
    """The newest client file downloaded from Google."""
    files = sorted((folder or Path.home() / "Downloads").glob("client_secret*.json"), key=lambda f: f.stat().st_mtime)
    if not files:
        raise GoogleError("There's no client_secret file from Google in your Downloads folder. README has the steps.")
    return files[-1]


def sign_in(file, app_file, open_browser=webbrowser.open, timeout=300):
    app = json.loads(app_file.read_text("utf-8")).get("installed")
    if not app:
        raise GoogleError("That file isn't for a Desktop app. Create the client again and choose Desktop app.")
    answer, verifier = oauth.browser_code(SIGN_IN, {
        "client_id": app["client_id"], "scope": " ".join(PREFIX + s for s in SCOPES),
        "access_type": "offline", "prompt": "consent"}, PORT, open_browser, timeout)
    if "code" not in answer:
        raise GoogleError(f"Google sign-in did not finish: {answer.get('error', 'timed out')}")
    try:
        reply = fetch(TOKEN, {"grant_type": "authorization_code", "code": answer["code"], "code_verifier": verifier,
                              "redirect_uri": oauth.redirect(PORT), "client_id": app["client_id"],
                              "client_secret": app.get("client_secret", "")}, form=True)
    except urllib.error.HTTPError as error:
        raise GoogleError(f"Google refused the sign-in: {explain(error)}") from None
    missing = [s for s in SCOPES if PREFIX + s not in reply.get("scope", "").split()]
    if missing:
        raise GoogleError("Some boxes were left unticked on Google's page. Run this again and tick them all.")
    vault.save(file, {"id": app["client_id"], "secret": app.get("client_secret", ""),
                      "refresh": reply["refresh_token"]})


class Google:
    """One signed-in account. Access tokens stay in memory only."""

    def __init__(self, file):
        self.file, self.state = file, vault.load(file)
        self.lock = threading.Lock()
        self.access, self.expires = None, 0

    def token(self):
        with self.lock:
            if time.time() > self.expires - 60:
                try:
                    reply = fetch(TOKEN, {"grant_type": "refresh_token", "refresh_token": self.state["refresh"],
                                          "client_id": self.state["id"], "client_secret": self.state["secret"]}, form=True)
                except urllib.error.HTTPError as error:
                    if error.code in (400, 401):
                        raise GoogleError("The Google sign-in has ended. Run .\\jarvis.ps1 --connect-google") from None
                    raise GoogleError(f"Google said: {explain(error)}") from None
                self.access, self.expires = reply["access_token"], time.time() + reply["expires_in"]
            return self.access

    def __call__(self, url, body=None, **query):
        address = url + ("?" + urllib.parse.urlencode(query, doseq=True) if query else "")
        try:
            return fetch(address, body, self.token())
        except urllib.error.HTTPError as error:
            raise GoogleError(f"Google said: {explain(error)}") from None

    def check(self):
        """Fails with Google's message if either service is off. Returns the account's address."""
        self(f"{CALENDAR}/users/me/calendarList", maxResults=1)
        return self(f"{GMAIL}/profile")["emailAddress"]


def body_text(part):
    """The readable text of a message, preferring its plain version."""
    found = {}

    def walk(part):
        data = part.get("body", {}).get("data")
        if data and part.get("mimeType") in ("text/plain", "text/html"):
            found.setdefault(part["mimeType"], base64.urlsafe_b64decode(data + "==").decode("utf-8", "replace"))
        for inner in part.get("parts", []):
            walk(inner)
    walk(part)
    if "text/plain" in found:
        return found["text/plain"].strip()
    page = re.sub(r"(?is)<(style|script|head).*?</\1>", " ", found.get("text/html", ""))
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page))).strip()


def spoken_time(event):
    start, end = event["start"], event["end"]
    if "date" in start:
        last = datetime.strptime(end["date"], "%Y-%m-%d") - timedelta(days=1)
        first = datetime.strptime(start["date"], "%Y-%m-%d")
        return f"{first:%A %B %d}, all day" + (f" through {last:%A %B %d}" if last > first else "")
    first, last = (datetime.fromisoformat(t["dateTime"]).astimezone() for t in (start, end))
    return f"{first:%A %B %d}, {first:%I:%M %p} to {last:%I:%M %p}"


def tools(file, toolbox):
    if not file.exists():
        return []
    google = Google(file)

    @beta_tool
    def search_gmail(query: str = "in:inbox is:unread", count: int = 5) -> str:
        """Search the user's personal Gmail and read the matching messages, newest first.

        Args:
            query: A Gmail search, for example "from:alex newer_than:7d". The default finds unread mail.
            count: How many, up to 15.
        """
        toolbox.untrusted_seen = True
        out = []
        for item in google(f"{GMAIL}/messages", q=query, maxResults=max(1, min(count, 15))).get("messages", []):
            message = google(f"{GMAIL}/messages/{item['id']}", format="full")
            about = {h["name"].lower(): h["value"] for h in message["payload"].get("headers", [])}
            when = datetime.fromtimestamp(int(message["internalDate"]) / 1000)
            out.append(f"From: {about.get('from', '')}\nReceived: {when:%A %B %d %I:%M %p}\n"
                       f"Subject: {about.get('subject', '')}\n{body_text(message['payload'])[:2000]}")
        return "\n---\n".join(out) or "No messages."

    @beta_tool
    def draft_gmail(to: str, subject: str, body: str) -> str:
        """Save a draft in the user's personal Gmail for them to review and send.

        Args:
            to: Recipient's email address.
            subject: Subject line.
            body: Plain text message.
        """
        message = EmailMessage()
        message["To"], message["Subject"] = to, subject
        message.set_content(body)
        google(f"{GMAIL}/drafts", {"message": {"raw": base64.urlsafe_b64encode(message.as_bytes()).decode()}})
        return "Saved to Gmail drafts. It has not been sent."

    @beta_tool
    def read_google_calendar(start_date: str, days: int = 1) -> str:
        """Read the user's personal Google calendars.

        Args:
            start_date: First day, as YYYY-MM-DD.
            days: Number of days, up to 31.
        """
        toolbox.untrusted_seen = True
        start = datetime.strptime(start_date, "%Y-%m-%d").astimezone()
        end = start + timedelta(days=max(1, min(days, 31)))
        events = []
        for calendar in google(f"{CALENDAR}/users/me/calendarList").get("items", []):
            if not calendar.get("selected"):
                continue
            where = f"{CALENDAR}/calendars/{urllib.parse.quote(calendar['id'], safe='')}/events"
            for event in google(where, timeMin=start.isoformat(), timeMax=end.isoformat(), singleEvents="true",
                                orderBy="startTime", maxResults=50).get("items", []):
                place = f" at {event['location']}" if event.get("location") else ""
                events.append((event["start"].get("dateTime") or event["start"]["date"],
                               f"{spoken_time(event)}: {event.get('summary', 'Busy')}{place} "
                               f"({calendar.get('summary', '')})"))
        return "\n".join(line for _, line in sorted(events)) or "Nothing scheduled."

    @beta_tool
    def add_google_event(title: str, start: str, end: str, location: str = "") -> str:
        """Add an event to the user's personal Google calendar. The user is asked first, and nobody is invited.

        Args:
            title: Event name.
            start: Local time as YYYY-MM-DDTHH:MM.
            end: Local time as YYYY-MM-DDTHH:MM.
            location: Optional place.
        """
        first, last = (datetime.strptime(t, "%Y-%m-%dT%H:%M").astimezone() for t in (start, end))
        if last <= first:
            return "The end has to be after the start."
        if not toolbox.confirm(f"Should I add {title} to your personal calendar on {first:%A, %B %d at %I:%M %p}?"):
            return "Not added: the user did not confirm it. From a phone, this can't be done."
        google(f"{CALENDAR}/calendars/primary/events", {
            "summary": title, "location": location, "start": {"dateTime": first.isoformat()},
            "end": {"dateTime": last.isoformat()}})
        return "Added."

    return [search_gmail, draft_gmail, read_google_calendar, add_google_event]
