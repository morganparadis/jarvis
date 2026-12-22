"""Web app for talking to Jarvis from a phone.

It listens on this PC only. README explains how Tailscale makes it reachable
from your own devices over HTTPS, which phones require for microphone access."""
import base64
import hmac
import io
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import DATA

MAX_BODY = 15_000_000


def access_token():
    file = DATA / "phone_token.txt"
    if not file.exists():
        file.write_text(secrets.token_urlsafe(24), "utf-8")
    return file.read_text("utf-8").strip()


def make_server(port, brain, ears, voice, token):
    page = (Path(__file__).parent / "phone.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        timeout = 60

        def reply(self, status, body, kind="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/":
                self.reply(200, page, "text/html; charset=utf-8")
            else:
                self.reply(404, b"{}")

        def do_POST(self):
            if not hmac.compare_digest(self.headers.get("X-Jarvis-Token", "").encode(), token.encode()):
                return self.reply(401, b'{"error": "Wrong or missing access link."}')
            try:
                size = int(self.headers.get("Content-Length", 0))
            except ValueError:
                size = 0
            if not 0 < size <= MAX_BODY:
                return self.reply(413, b'{"error": "Recording is empty or too long."}')
            body = self.rfile.read(size)
            try:
                if self.path == "/audio":
                    heard = ears.transcribe(io.BytesIO(body))
                elif self.path == "/text":
                    heard = body.decode("utf-8").strip()
                else:
                    return self.reply(404, b"{}")
                answer = brain.ask(heard) if heard else "I didn't catch that."
                sound = base64.b64encode(voice.wav(answer)).decode()
                self.reply(200, json.dumps({"heard": heard, "reply": answer, "audio": sound}).encode())
            except Exception as error:
                print(f"[phone] {error!r}")
                self.reply(500, b'{"error": "Something went wrong on the PC."}')

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def start(port, brain, ears, voice):
    server = make_server(port, brain, ears, voice, access_token())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Phone app is on at http://localhost:{port}. The access token is in data/phone_token.txt.")
    return server
