"""Everything Jarvis can do on this PC."""
import ctypes
import difflib
import json
import os
import subprocess
import threading
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from anthropic import beta_tool

from .config import DATA

MEDIA_KEYS = {"play_pause": 0xB3, "next_track": 0xB0, "previous_track": 0xB1,
              "mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF}
# Only file types that open in a viewer or editor, never ones that run code.
SAFE_FILES = {".pdf", ".txt", ".md", ".csv", ".docx", ".xlsx", ".pptx", ".jpg", ".jpeg",
              ".png", ".gif", ".webp", ".mp3", ".wav", ".mp4", ".mkv", ".mov"}
# Locks, garage doors, and alarms are left out on purpose.
HOME_ACTIONS = {
    "light": {"turn_on", "turn_off", "toggle"}, "switch": {"turn_on", "turn_off", "toggle"},
    "fan": {"turn_on", "turn_off", "toggle"}, "scene": {"turn_on"},
    "climate": {"set_temperature", "turn_on", "turn_off"},
    "media_player": {"media_play", "media_pause", "volume_up", "volume_down", "turn_on", "turn_off"},
}
NO_WINDOW = 0x08000000
TASK_LOCK = threading.Lock()  # the PC and phone share one list


class Toolbox:
    """One per channel. `confirm(question) -> bool` asks the user; `announce(text)` speaks up later."""

    def __init__(self, config, announce=print, confirm=None):
        self.config = config
        self.announce = announce
        self.confirm = confirm or (lambda question: False)
        self.untrusted_seen = False  # True once email, calendar, or web text is in the conversation
        self.timers = {}
        self.found = set()
        self.memory_file = DATA / "memory.txt"
        self.task_file = DATA / "tasks.json"
        self.tools = {t.name: t for t in self._build()}

    def definitions(self):
        return [t.to_dict() for t in self.tools.values()]

    def run(self, name, arguments):
        """Returns (text for Claude, failed)."""
        if name not in self.tools:
            return f"No tool named {name}.", True
        try:
            return str(self.tools[name].call(arguments)), False
        except Exception as error:
            print(f"[tool {name} failed] {error!r}")
            return f"Failed: {error}", True

    def notes(self):
        return self.memory_file.read_text("utf-8").strip() if self.memory_file.exists() else ""

    def _tasks(self):
        return json.loads(self.task_file.read_text("utf-8")) if self.task_file.exists() else []

    def _save_tasks(self, tasks):
        self.task_file.write_text(json.dumps(tasks, indent=1), "utf-8")

    def _needs_ok(self, question):
        """Outside text could be steering Claude, so check with the user first."""
        return self.untrusted_seen and not self.confirm(question)

    def _build(self):
        tools = self._pc_tools()
        if self.config["outlook"]["enabled"]:
            tools += self._outlook_tools()
        if self.config["home_assistant"]["enabled"]:
            tools += self._home_tools()
        if self.config["flow"]["enabled"]:
            from . import flow
            if connection := flow.connect():
                client, specs = connection
                tools += [flow.FlowTool(client, spec, self) for spec in specs]
        return tools

    def _pc_tools(self):
        @beta_tool
        def open_app(name: str) -> str:
            """Open an app installed on the user's PC.

            Args:
                name: App name as it appears in the Start menu, for example Spotify.
            """
            apps = start_menu_apps()
            match = best_match(name, list(apps))
            if not match:
                return f"No installed app matches {name}."
            subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + apps[match]])
            return f"Asked Windows to open {match}."

        @beta_tool
        def open_website(url: str) -> str:
            """Open a web page in the user's browser.

            Args:
                url: Full address starting with https://
            """
            parts = urlparse(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                return "Only http and https addresses are allowed."
            if self._needs_ok(f"Should I open {parts.hostname}?"):
                return "Not opened: the user did not confirm it."
            os.startfile(url)
            return "Opened."

        @beta_tool
        def media_control(action: str, presses: int = 1) -> str:
            """Control music, video, and the PC's volume.

            Args:
                action: One of play_pause, next_track, previous_track, mute, volume_up, volume_down.
                presses: Times to press the key. Each volume press changes it by about 2 percent.
            """
            key = MEDIA_KEYS[action]
            for _ in range(max(1, min(presses, 50))):
                ctypes.windll.user32.keybd_event(key, 0, 0, 0)
                ctypes.windll.user32.keybd_event(key, 0, 2, 0)
            return "Done."

        @beta_tool
        def set_timer(seconds: int, label: str) -> str:
            """Set a timer or reminder that is announced on the PC. It is lost if Jarvis is closed.

            Args:
                seconds: Seconds from now.
                label: What it is for, for example pasta.
            """
            if not 0 < seconds <= 7 * 86400:
                return "Timers must be between one second and seven days."

            def fire():
                self.timers.pop(label, None)
                self.announce(f"Your {label} timer is done.")

            if label in self.timers:
                self.timers[label][0].cancel()
            timer = threading.Timer(seconds, fire)
            timer.daemon = True
            due = datetime.now() + timedelta(seconds=seconds)
            self.timers[label] = (timer, due)
            timer.start()
            return f"Set for {due:%I:%M:%S %p}."

        @beta_tool
        def list_timers() -> str:
            """List the timers that are running."""
            return "\n".join(f"{k}: due {d:%I:%M:%S %p}" for k, (_, d) in list(self.timers.items())) or "None."

        @beta_tool
        def cancel_timer(label: str) -> str:
            """Cancel a running timer.

            Args:
                label: The timer's label, from list_timers.
            """
            entry = self.timers.pop(label, None)
            if not entry:
                return "No timer has that label."
            entry[0].cancel()
            return "Canceled."

        @beta_tool
        def find_files(words: str) -> str:
            """Find the user's files by name, newest first.

            Args:
                words: Words that all appear in the file name.
            """
            wanted = words.lower().split()
            hits = []
            for folder in self.config["files"]["search_dirs"]:
                for base, dirs, names in os.walk(Path(folder).expanduser()):
                    dirs[:] = [d for d in dirs if not d.startswith(".") and d != "node_modules"]
                    hits += [Path(base, n) for n in names if all(w in n.lower() for w in wanted)]
            hits = sorted((h for h in hits if h.exists()), key=lambda h: h.stat().st_mtime, reverse=True)[:10]
            self.found.update(str(h) for h in hits)
            return "\n".join(map(str, hits)) or "No files found."

        @beta_tool
        def open_file(path: str) -> str:
            """Open a document, picture, or media file that find_files returned.

            Args:
                path: Exact path from find_files.
            """
            if path not in self.found:
                return "Use find_files first, then pass one of its paths."
            if Path(path).suffix.lower() not in SAFE_FILES:
                return "That file type isn't one I open."
            os.startfile(path)
            return "Opened."

        @beta_tool
        def remember(fact: str) -> str:
            """Save a lasting fact when the user asks you to remember something.

            Args:
                fact: One short sentence.
            """
            fact = " ".join(fact.split())
            if self._needs_ok(f"Should I remember this: {fact}"):
                return "Not saved: the user did not confirm it."
            with self.memory_file.open("a", encoding="utf-8") as file:
                file.write(f"- {fact}\n")
            return "Saved."

        @beta_tool
        def forget(words: str) -> str:
            """Delete remembered facts containing the given words.

            Args:
                words: Text that appears in the fact.
            """
            lines = self.notes().splitlines()
            keep = [line for line in lines if not words.strip() or words.lower() not in line.lower()]
            self.memory_file.write_text("".join(f"{line}\n" for line in keep), "utf-8")
            return f"Deleted {len(lines) - len(keep)}."

        @beta_tool
        def add_task(area: str, task: str, due: str = "") -> str:
            """Add to the user's task list. Work tasks must stay generic: no client names, account
            details, or other confidential information. If the user includes some, leave it out and say so.

            Args:
                area: personal or work.
                task: One short sentence.
                due: Optional date or time in plain words, for example Friday December 25 at 3 PM.
            """
            if area not in ("personal", "work"):
                return "area must be personal or work."
            if self._needs_ok(f"Should I add this {area} task: {task}"):
                return "Not added: the user did not confirm it."
            with TASK_LOCK:
                tasks = self._tasks()
                number = max((t["id"] for t in tasks), default=0) + 1
                self._save_tasks([*tasks, {"id": number, "area": area, "task": task, "due": due}])
            return f"Added as task {number}."

        @beta_tool
        def list_tasks(area: str = "all") -> str:
            """Read the user's open tasks.

            Args:
                area: personal, work, or all.
            """
            return "\n".join(f"{t['id']} | {t['area']} | {t['task']} | due: {t['due'] or 'none'}"
                             for t in self._tasks() if area in ("all", t["area"])) or "No open tasks."

        @beta_tool
        def finish_task(task_id: int) -> str:
            """Remove a task that is done or no longer wanted.

            Args:
                task_id: The number from list_tasks.
            """
            with TASK_LOCK:
                tasks = self._tasks()
                keep = [t for t in tasks if t["id"] != task_id]
                self._save_tasks(keep)
            return "Removed." if len(keep) < len(tasks) else "No task has that number."

        return [add_task, list_tasks, finish_task, open_app, open_website, media_control, set_timer, list_timers, cancel_timer,
                find_files, open_file, remember, forget]

    def _outlook_tools(self):
        @beta_tool
        def read_calendar(start_date: str, days: int = 1) -> str:
            """Read the user's Outlook calendar.

            Args:
                start_date: First day, as YYYY-MM-DD.
                days: Number of days, up to 14.
            """
            self.untrusted_seen = True
            start = datetime.strptime(start_date, "%Y-%m-%d")
            end = start + timedelta(days=max(1, min(days, 14)))
            items = outlook().GetNamespace("MAPI").GetDefaultFolder(9).Items
            items.Sort("[Start]")
            items.IncludeRecurrences = True
            fmt = "%m/%d/%Y %I:%M %p"
            items = items.Restrict(f"[Start] < '{end.strftime(fmt)}' AND [End] > '{start.strftime(fmt)}'")
            lines = []
            item = items.GetFirst()
            while item is not None and len(lines) < 60:
                when = "all day" if item.AllDayEvent else f"{item.Start:%I:%M %p} to {item.End:%I:%M %p}"
                lines.append(f"{item.Start:%A %B %d}, {when}: {item.Subject} ({item.Location or 'no location'})")
                item = items.GetNext()
            return "\n".join(lines) or "Nothing scheduled."

        @beta_tool
        def read_email(count: int = 5, unread_only: bool = True) -> str:
            """Read the newest messages in the user's Outlook inbox.

            Args:
                count: How many, up to 15.
                unread_only: Whether to skip messages already read.
            """
            self.untrusted_seen = True
            items = outlook().GetNamespace("MAPI").GetDefaultFolder(6).Items
            if unread_only:
                items = items.Restrict("[UnRead] = True")
            items.Sort("[ReceivedTime]", True)
            out = []
            item = items.GetFirst()
            while item is not None and len(out) < max(1, min(count, 15)):
                if item.Class == 43:  # an email, not a meeting request or receipt
                    out.append(f"From: {item.SenderName}\nReceived: {item.ReceivedTime:%A %B %d %I:%M %p}\n"
                               f"Subject: {item.Subject}\n{(item.Body or '')[:2000]}")
                item = items.GetNext()
            return "\n---\n".join(out) or "No messages."

        @beta_tool
        def draft_email(to: str, subject: str, body: str) -> str:
            """Save an email in Outlook's Drafts folder for the user to review and send.

            Args:
                to: Recipient address or name.
                subject: Subject line.
                body: Plain text message.
            """
            mail = outlook().CreateItem(0)
            mail.To, mail.Subject, mail.Body = to, subject, body
            mail.Save()
            return "Saved to Drafts. It has not been sent."

        return [read_calendar, read_email, draft_email]

    def _home_tools(self):
        base = self.config["home_assistant"]["url"].rstrip("/")

        def call(path, body=None):
            request = urllib.request.Request(
                base + path, data=None if body is None else json.dumps(body).encode(),
                headers={"Authorization": f"Bearer {os.environ['HASS_TOKEN']}",
                         "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=10) as reply:
                return json.load(reply)

        @beta_tool
        def list_home_devices() -> str:
            """List the smart home devices, with their entity IDs and current states."""
            return "\n".join(
                f"{s['entity_id']} | {s['attributes'].get('friendly_name', '')} | {s['state']}"
                for s in call("/api/states") if s["entity_id"].split(".")[0] in HOME_ACTIONS) or "None."

        @beta_tool
        def control_home_device(entity_id: str, action: str, temperature: float = 0,
                                brightness_percent: int = 0) -> str:
            """Control a smart home device.

            Args:
                entity_id: ID from list_home_devices, for example light.kitchen.
                action: turn_on, turn_off, or toggle for lights, switches, and fans; turn_on for scenes;
                    set_temperature for climate; media_play, media_pause, volume_up, or volume_down for players.
                temperature: Target temperature, for set_temperature only.
                brightness_percent: 1 to 100, when turning on a light. 0 leaves it unchanged.
            """
            domain = entity_id.split(".")[0]
            if action not in HOME_ACTIONS.get(domain, ()):
                return f"{action} is not allowed for {entity_id}."
            if self._needs_ok(f"Should I run {action.replace('_', ' ')} on {entity_id.split('.')[-1].replace('_', ' ')}?"):
                return "Not done: the user did not confirm it."
            body = {"entity_id": entity_id}
            if action == "set_temperature":
                body["temperature"] = temperature
            if domain == "light" and action == "turn_on" and brightness_percent:
                body["brightness_pct"] = max(1, min(brightness_percent, 100))
            call(f"/api/services/{domain}/{action}", body)
            return "Done."

        return [list_home_devices, control_home_device]


def outlook():
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()  # tools run on worker threads
    return win32com.client.Dispatch("Outlook.Application")


def start_menu_apps():
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json"],
        capture_output=True, encoding="utf-8", timeout=20, creationflags=NO_WINDOW)
    apps = json.loads(result.stdout)
    return {a["Name"]: a["AppID"] for a in (apps if isinstance(apps, list) else [apps])}


def best_match(wanted, names):
    wanted = wanted.lower().strip()
    lowered = {n.lower(): n for n in names}
    if wanted in lowered:
        return lowered[wanted]
    inside = [n for n in names if wanted and wanted in n.lower() and "uninstall" not in n.lower()]
    if inside:
        return min(inside, key=len)
    close = difflib.get_close_matches(wanted, lowered, 1, 0.75)
    return lowered[close[0]] if close else None
