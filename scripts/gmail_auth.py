#!/usr/bin/env python3
"""Connect Gmail, read-only, once. Run on your laptop (it opens a browser):

    python scripts/gmail_auth.py path/to/client_secret.json

Before that, in Google Cloud Console: create a project, enable the Gmail API,
configure the OAuth consent screen (External, add yourself as a test user),
and create an OAuth client of type "Desktop app". Download its JSON.

The script asks Google for the gmail.readonly permission only, then writes
GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET and GMAIL_REFRESH_TOKEN into .env in this
folder. It never prints the secrets. Copy those three lines to
/etc/jarvis/jarvis.env on the server and restart JARVIS.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path

import httpx

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


def pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def auth_url(client_id: str, redirect_uri: str, challenge: str, state: str) -> str:
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "code_challenge": challenge,
        "code_challenge_method": "S256", "state": state})


def write_env(path: Path, values: dict[str, str]) -> None:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    lines = [l for l in lines if l.split("=", 1)[0].strip() not in values]
    lines += [f"{k}={v}" for k, v in values.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    info = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    client = info.get("installed") or info.get("web") or {}
    client_id, client_secret = client.get("client_id"), client.get("client_secret")
    if not client_id or not client_secret:
        print("That file is not an OAuth client JSON (Desktop app).")
        return 2

    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            result.update(query)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("Gmail connected for JARVIS. You can close this tab.".encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect_uri = f"http://127.0.0.1:{server.server_port}"
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    url = auth_url(client_id, redirect_uri, challenge, state)
    print("Opening your browser to sign in to Google (read-only Gmail access)...")
    print("If it does not open, visit this address:\n" + url)
    thread = threading.Thread(target=server.handle_request)
    thread.start()
    webbrowser.open(url)
    thread.join(timeout=300)
    server.server_close()
    if result.get("state") != state or "code" not in result:
        print("Sign-in was cancelled or did not finish.")
        return 1
    r = httpx.post(TOKEN_URL, data={"code": result["code"], "client_id": client_id, "client_secret": client_secret,
                                    "redirect_uri": redirect_uri, "grant_type": "authorization_code",
                                    "code_verifier": verifier}, timeout=30)
    token = r.json()
    if r.status_code != 200 or "refresh_token" not in token:
        print(f"Google did not return a refresh token ({r.status_code}). Try again.")
        return 1
    env = Path(__file__).resolve().parent.parent / ".env"
    write_env(env, {"GMAIL_CLIENT_ID": client_id, "GMAIL_CLIENT_SECRET": client_secret,
                    "GMAIL_REFRESH_TOKEN": token["refresh_token"]})
    print(f"Saved GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET and GMAIL_REFRESH_TOKEN to {env}.")
    print("Copy those three lines to /etc/jarvis/jarvis.env on the server, then restart JARVIS.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
