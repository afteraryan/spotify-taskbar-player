"""
Spotify OAuth 2.0 with PKCE (Proof Key for Code Exchange).

No client_secret needed — safe for public repos. Only the client_id is required,
and Spotify considers it a public identifier (not a secret).

First run:  Opens browser -> user logs in -> redirect to localhost -> tokens saved.
After that: Tokens refresh silently in the background. No user interaction needed.
"""

import os
import json
import time
import secrets
import threading
import hashlib
import html
import base64
import webbrowser
import urllib.request
import urllib.error
from urllib.parse import urlencode, urlparse, parse_qs
from http.server import HTTPServer, BaseHTTPRequestHandler

# -- PASTE YOUR CLIENT ID HERE ------------------------------------------
# Get one at https://developer.spotify.com/dashboard
# This is safe to commit — it's a public identifier, not a secret.
CLIENT_ID = "470aea4274784a7ca4430941765b8f30"
# -----------------------------------------------------------------------

REDIRECT_URI = "http://127.0.0.1:8888/callback"
SCOPES = "user-modify-playback-state user-read-playback-state playlist-read-private"

_AUTH_URL = "https://accounts.spotify.com/authorize"
_TOKEN_URL = "https://accounts.spotify.com/api/token"
_TOKEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tokens.json")


class SpotifyAuth:
    """Manages Spotify OAuth tokens using the PKCE flow."""

    def __init__(self):
        self._access_token = None
        self._refresh_token = None
        self._expires_at = 0.0
        self._login_cancelled = threading.Event()  # set by cancel_login()
        self._load_tokens()

    # -- public API ------------------------------------------------------

    def is_authenticated(self):
        """True if we have a refresh token (may need refresh, but that's automatic)."""
        return self._refresh_token is not None

    def get_access_token(self):
        """
        Returns a valid access token, refreshing silently if expired.
        Returns None if not authenticated or refresh fails.
        """
        if not self._refresh_token:
            return None

        # Refresh 60 seconds early to avoid edge-case expiry during a request
        if time.time() >= self._expires_at - 60:
            if not self._do_refresh():
                return None

        return self._access_token

    def login(self):
        """
        Start the PKCE login flow. Opens a browser and waits for the callback.
        Returns True on success. BLOCKS the calling thread — run from a worker.
        """
        if not CLIENT_ID:
            print("[auth] No CLIENT_ID set — open spotify_auth.py and paste yours in.")
            return False

        verifier, challenge = _generate_pkce_pair()
        state = secrets.token_urlsafe(32)
        self._login_cancelled.clear()

        # Start the local callback server BEFORE opening the browser
        try:
            server = HTTPServer(("127.0.0.1", 8888), _CallbackHandler)
        except OSError as e:
            # Port 8888 is taken by another program. Fail cleanly instead of
            # crashing the login thread (which would leave the spinner stuck).
            print(f"[auth] Could not start the login callback server: {e}")
            return False
        # Wait in short slices so a cancel request is noticed within half a second
        server.timeout = 0.5
        server.got_request = False
        server.auth_code = None
        server.auth_state = None

        # Build the authorization URL and open it
        params = {
            "client_id": CLIENT_ID,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            "scope": SCOPES,
            "state": state,
        }
        webbrowser.open(f"{_AUTH_URL}?{urlencode(params)}")

        # Wait for one callback request, for up to 2 minutes, unless cancelled.
        # Closing the browser tab sends nothing, so the deadline or a cancel
        # from the widget is the only way to stop waiting in that case.
        deadline = time.time() + 120
        try:
            while (not server.got_request
                   and not self._login_cancelled.is_set()
                   and time.time() < deadline):
                server.handle_request()  # returns after 0.5s if nothing arrives
        finally:
            server.server_close()

        if self._login_cancelled.is_set():
            print("[auth] Login cancelled.")
            return False

        # Validate
        if not server.auth_code:
            print("[auth] No authorization code received.")
            return False
        if server.auth_state != state:
            print("[auth] State mismatch — possible CSRF. Aborting.")
            return False

        # Exchange authorization code for tokens
        return self._exchange_code(server.auth_code, verifier)

    def cancel_login(self):
        """Ask a running login() to stop waiting. It returns False within ~0.5s."""
        self._login_cancelled.set()

    def logout(self):
        """Delete stored tokens."""
        self._access_token = None
        self._refresh_token = None
        self._expires_at = 0.0
        try:
            os.remove(_TOKEN_FILE)
        except FileNotFoundError:
            pass

    # -- token exchange --------------------------------------------------

    def _exchange_code(self, code, verifier):
        """Exchange an authorization code for access + refresh tokens."""
        data = urlencode({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": CLIENT_ID,
            "code_verifier": verifier,
        }).encode()

        try:
            resp = _token_request(data)
        except Exception as e:
            print(f"[auth] Token exchange failed: {e}")
            return False

        self._access_token = resp["access_token"]
        self._refresh_token = resp["refresh_token"]
        self._expires_at = time.time() + resp["expires_in"]
        self._save_tokens()
        return True

    def _do_refresh(self):
        """Silently refresh the access token. Returns True on success."""
        data = urlencode({
            "grant_type": "refresh_token",
            "refresh_token": self._refresh_token,
            "client_id": CLIENT_ID,
        }).encode()

        try:
            resp = _token_request(data)
        except Exception as e:
            print(f"[auth] Token refresh failed: {e}")
            # If refresh token is revoked, clear everything
            if isinstance(e, urllib.error.HTTPError) and e.code in (400, 401):
                self.logout()
            return False

        self._access_token = resp["access_token"]
        # Spotify may issue a new refresh token — always save it
        if "refresh_token" in resp:
            self._refresh_token = resp["refresh_token"]
        self._expires_at = time.time() + resp["expires_in"]
        self._save_tokens()
        return True

    # -- token persistence -----------------------------------------------

    def _save_tokens(self):
        payload = {
            "access_token": self._access_token,
            "refresh_token": self._refresh_token,
            "expires_at": self._expires_at,
        }
        try:
            with open(_TOKEN_FILE, "w") as f:
                json.dump(payload, f)
        except OSError as e:
            print(f"[auth] Could not save tokens: {e}")

    def _load_tokens(self):
        try:
            with open(_TOKEN_FILE) as f:
                data = json.load(f)
            self._access_token = data.get("access_token")
            self._refresh_token = data.get("refresh_token")
            self._expires_at = data.get("expires_at", 0.0)
        except (FileNotFoundError, json.JSONDecodeError, KeyError):
            pass


# -- helpers (module-level) ----------------------------------------------

def _generate_pkce_pair():
    """Generate a PKCE code_verifier and its SHA-256 code_challenge."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _token_request(data):
    """POST to Spotify's token endpoint. Returns parsed JSON response."""
    req = urllib.request.Request(
        _TOKEN_URL,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


class _CallbackHandler(BaseHTTPRequestHandler):
    """Catches the OAuth redirect from Spotify after the user logs in."""

    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        self.server.got_request = True
        self.server.auth_code = query.get("code", [None])[0]
        self.server.auth_state = query.get("state", [None])[0]
        error = query.get("error", [None])[0]

        # Spotify sends the browser here after the user clicks Agree or Cancel.
        # Agree adds ?code=..., Cancel adds ?error=access_denied.
        if self.server.auth_code:
            heading, color = "Connected to Spotify", "#1ED760"
            text = "You can close this tab and return to the player."
        elif error == "access_denied":
            heading, color = "Spotify login cancelled", "white"
            text = ("The player was not given access to Spotify. You can close this tab. "
                    "To try again, click the search icon on the player.")
        else:
            heading, color = "Spotify login did not work", "white"
            reason = f"Spotify said: {html.escape(error)}. " if error else ""
            text = (f"{reason}You can close this tab. "
                    "To try again, click the search icon on the player.")

        page = (
            "<!DOCTYPE html><html><head><meta charset='utf-8'>"
            f"<title>{heading}</title></head>"
            "<body style='font-family:Segoe UI,sans-serif;text-align:center;"
            "padding:60px;background:#181818;color:white'>"
            f"<h2 style='color:{color}'>{heading}</h2>"
            f"<p>{text}</p>"
            "<script>setTimeout(function(){window.close()},2000)</script>"
            "</body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(page.encode("utf-8"))

    def log_message(self, format, *args):
        pass  # suppress server access logs
