"""The browser part of signing in: OAuth with PKCE, ending with a one-time code sent to this PC."""
import base64
import hashlib
import secrets
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer


def redirect(port):
    return f"http://127.0.0.1:{port}/callback"


def browser_code(address, params, port, open_browser, timeout):
    """Open the sign-in page and wait. Returns (what the site sent back, the PKCE verifier)."""
    verifier, expected = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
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

    with HTTPServer(("127.0.0.1", port), Callback) as server:
        open_browser(f"{address}?" + urllib.parse.urlencode({
            **params, "response_type": "code", "redirect_uri": redirect(port), "state": expected,
            "code_challenge": challenge, "code_challenge_method": "S256"}))
        server.timeout = 1
        deadline = time.time() + timeout
        while not answer and time.time() < deadline:
            server.handle_request()
    return answer, verifier
