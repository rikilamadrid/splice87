"""Account linking. A person runs it in a Terminal; the secret goes from their hands or browser straight to the Keychain."""
from __future__ import annotations

import base64
import getpass
import hashlib
import secrets
import sys
import time
import urllib.parse as url
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from . import core, transport, youtube
from .adapters import adapter
from .core import Stop


def person():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Stop("Run this yourself in Terminal. It asks for something only you may give, never through the chat")


def pin(brand, network, found, ask):
    """First link: the person types the handle to fix this exact account. Later links must match the pinned id."""
    want = brand.accounts[network]
    if want["id"]:
        if str(found["id"]) != str(want["id"]):
            raise Stop("That is not the account pinned for this brand. Nothing was saved")
        return
    print(f"Found: {found['label']} @{found['handle']}, id {found['id']}")
    if ask(f"Type {want['handle']} to link this account to {brand.name}: ").strip().lstrip("@").casefold() != want["handle"].casefold():
        raise Stop("Not confirmed. Nothing was saved")
    if found["handle"].casefold() != want["handle"].casefold():
        raise Stop(f"The account is @{found['handle']}, but the brand is configured for @{want['handle']}. Nothing was saved")
    brand.pin(network, found["id"])


def google(brand, store, client_json, *, request=transport.request, ask=input, wait=300, browser=print):
    """Desktop OAuth with PKCE, a one-time state and a return address on this Mac only."""
    person()
    path = Path(client_json).expanduser().resolve(strict=True)
    client = core.read(path).get("installed", {})
    if not client.get("client_id", "").endswith(".apps.googleusercontent.com"):
        raise Stop("That file is not a Desktop OAuth client from Google Cloud")
    state, verifier, code = secrets.token_urlsafe(32), secrets.token_urlsafe(64), []
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")

    class Return(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            q = url.parse_qs(url.urlsplit(self.path).query)
            ok = self.headers.get("Host") == host and secrets.compare_digest(q.get("state", [""])[0], state) and q.get("code")
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Done. Go back to Terminal." if ok else b"Access was not granted.")
            if ok:
                code.append(q["code"][0])
    with HTTPServer(("127.0.0.1", 0), Return) as server:
        host = f"127.0.0.1:{server.server_port}"
        print(f"Open this address and choose only the {brand.name} channel (@{brand.accounts['youtube']['handle']}):")
        browser("https://accounts.google.com/o/oauth2/v2/auth?" + url.urlencode({
            "client_id": client["client_id"], "response_type": "code", "redirect_uri": f"http://{host}/", "state": state,
            "scope": " ".join(youtube.SCOPES.values()), "access_type": "offline", "prompt": "consent",
            "code_challenge_method": "S256", "code_challenge": challenge}))
        end, server.timeout = time.monotonic() + wait, 1
        while not code and time.monotonic() < end:
            server.handle_request()
    if not code:
        raise Stop("No consent was given in time. Nothing was saved")
    fields = {k: client[k] for k in ("client_id", "client_secret") if k in client}
    answer = request(youtube.TOKEN, method="POST", form=dict(fields, grant_type="authorization_code", code=code[0],
                     redirect_uri=f"http://{host}/", code_verifier=verifier))
    scopes = answer.get("scope", "").split()
    missing = [k for k, v in youtube.SCOPES.items() if v not in scopes]
    if missing or not answer.get("refresh_token"):
        raise Stop("Consent is incomplete: " + (", ".join(missing) or "no renewable access") + ". Nothing was saved")
    remote = adapter("youtube")(brand, store, request=request)
    remote.token = answer["access_token"]
    pin(brand, "youtube", remote.who(), ask)
    store.put("youtube", dict(fields, refresh_token=answer["refresh_token"], scopes=scopes, channel=brand.accounts["youtube"]["id"]))
    print("YouTube is linked. Publishing is still off.")


def instagram(brand, store, *, request=transport.request, ask=input, secret=getpass.getpass):
    person()
    token = secret("Paste the long-lived access token (hidden): ").strip()
    if not token:
        raise Stop("No token was given")
    remote = adapter("instagram")(brand, store, request=request)
    remote.token = token
    pin(brand, "instagram", remote.who(), ask)
    store.put("instagram", {"token": token, "id": brand.accounts["instagram"]["id"], "saved": int(time.time())})
    print("Instagram is linked. Publishing is still off.")


LINKERS = {"youtube": google, "instagram": instagram}
