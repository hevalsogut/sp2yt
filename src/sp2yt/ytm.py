"""YouTube Music access via ytmusicapi, with login helpers, throttling, timeouts and retries.

Auth (file lives in .secrets/, chmod 600):
  browser.json — request headers copied from music.youtube.com (no Google Cloud project needed).
                 Create it with:  sp2yt ytm-login
  oauth.json   — optional: your own Google Cloud "TVs and Limited Input devices" OAuth client
                 (env YTM_CLIENT_ID / YTM_CLIENT_SECRET):  uv run ytmusicapi oauth --file .secrets/oauth.json
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import Any, Callable

import requests
from ytmusicapi import OAuthCredentials, YTMusic

from . import paths

LOGIN_HELP = """\
How to get fresh YouTube Music headers (takes 1 minute):
  1. Open a PRIVATE window — Firefox (Cmd/Ctrl+Shift+P) works best; Chrome Incognito also works
     but Chrome's copied logins expire within ~10 minutes, so run your command right after.
  2. Go to https://music.youtube.com and sign in.
  3. Open DevTools (Cmd+Option+I / F12) → Network tab → filter "browse" → click "Library".
  4. Click a POST "browse" request with status 200 and copy its REQUEST headers
     (Firefox: Request Headers → "Raw" → copy all; Chrome: right-click → Copy → Copy request headers).
  5. Run:  sp2yt ytm-login            (it reads the headers from your clipboard)
  6. Close the private window WITHOUT signing out.
"""

# Headers that break requests when replayed from Python: HTTP/2 pseudo-headers (:path, :authority),
# compression negotiation (Python can't decode br/zstd; a copied content-encoding makes YouTube
# reject the body), and connection-specific ones.
_BAD_HEADERS = {"content-encoding", "accept-encoding", "content-length", "priority", "host", "connection"}


class AuthExpired(SystemExit):
    def __init__(self, detail: str = ""):
        super().__init__(f"YouTube Music login is missing or expired. {detail}\n\n{LOGIN_HELP}")


class _TimeoutSession(requests.Session):
    """ytmusicapi sets no timeout; never hang forever on a stalled connection."""

    def request(self, *args, **kwargs):
        kwargs.setdefault("timeout", 30)
        return super().request(*args, **kwargs)


def _secure(path) -> None:
    try:
        os.chmod(paths.SECRETS, 0o700)
        os.chmod(path, 0o600)
    except FileNotFoundError:
        pass


def clean_headers(h: dict) -> dict:
    return {k: v for k, v in h.items()
            if k.lower() not in _BAD_HEADERS and not k.startswith(("/", ":")) and "." not in k}


def _clean_browser_headers() -> None:
    h = paths.read_json(paths.YTM_BROWSER_AUTH, {})
    clean = clean_headers(h)
    if clean != h:
        paths.write_json(paths.YTM_BROWSER_AUTH, clean)
    _secure(paths.YTM_BROWSER_AUTH)


def connect(check: bool = False) -> YTMusic:
    session = _TimeoutSession()
    if paths.YTM_BROWSER_AUTH.exists():
        _clean_browser_headers()
        yt = YTMusic(str(paths.YTM_BROWSER_AUTH), requests_session=session)
    elif paths.YTM_OAUTH_AUTH.exists():
        cid, secret = os.environ.get("YTM_CLIENT_ID"), os.environ.get("YTM_CLIENT_SECRET")
        if not (cid and secret):
            raise SystemExit("oauth.json found but YTM_CLIENT_ID / YTM_CLIENT_SECRET are not set.")
        _secure(paths.YTM_OAUTH_AUTH)
        yt = YTMusic(str(paths.YTM_OAUTH_AUTH), oauth_credentials=OAuthCredentials(cid, secret),
                     requests_session=session)
    else:
        raise AuthExpired("No login saved yet.")
    if check:
        require_login(yt)
    return yt


def is_logged_in(yt: YTMusic) -> bool:
    """A signed-in library always contains the 'Liked Music' (LM) playlist; logged out it's empty."""
    try:
        return any(p.get("playlistId") == "LM" for p in yt.get_library_playlists(limit=5))
    except Exception:
        return False


def require_login(yt: YTMusic) -> None:
    if not is_logged_in(yt):
        raise AuthExpired()


def _read_clipboard() -> str:
    for cmd in (["pbpaste"], ["wl-paste"], ["xclip", "-selection", "clipboard", "-o"],
                ["powershell", "-command", "Get-Clipboard"]):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=True).stdout
        except (FileNotFoundError, subprocess.SubprocessError):
            continue
    return ""


def login_from_headers(raw: str | None = None) -> None:
    """Save copied request headers (clipboard, or stdin when piped) and confirm the login works."""
    import ytmusicapi

    if raw is None:
        raw = sys.stdin.read() if not sys.stdin.isatty() else _read_clipboard()
    if "cookie" not in raw.lower() or "SAPISID" not in raw:
        raise SystemExit("The clipboard doesn't contain YouTube Music request headers "
                         "(no login cookie found).\n\n" + LOGIN_HELP)
    paths.SECRETS.mkdir(mode=0o700, parents=True, exist_ok=True)
    ytmusicapi.setup(filepath=str(paths.YTM_BROWSER_AUTH), headers_raw=raw)
    _clean_browser_headers()
    yt = connect()
    if not is_logged_in(yt):
        raise AuthExpired("Headers were saved, but YouTube says they're not signed in.")
    n = len(yt.get_library_playlists(limit=None))
    print(f"YouTube Music login OK ✓ ({n} playlists in your library). Saved to {paths.YTM_BROWSER_AUTH}")


def _transient(e: Exception) -> bool:
    msg = str(e)
    return (isinstance(e, (requests.ConnectionError, requests.Timeout))
            or "429" in msg or any(f"HTTP 50{d}" in msg for d in range(10)))


class Throttled:
    """Wraps YTMusic: spaces out calls and retries only transient failures (network, 429, 5xx)."""

    def __init__(self, yt: YTMusic, read_delay: float = 0.15, write_delay: float = 0.8):
        self.yt = yt
        self.read_delay, self.write_delay = read_delay, write_delay
        self._last = 0.0

    def call(self, fn: Callable[..., Any], *args, write: bool = False, **kwargs) -> Any:
        delay = self.write_delay if write else self.read_delay
        for attempt in range(6):
            wait = self._last + delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                return fn(*args, **kwargs)
            except Exception as e:  # ytmusicapi raises generic Exceptions for HTTP errors
                msg = str(e)
                if "HTTP 401" in msg or "HTTP 403" in msg or "must be signed in" in msg:
                    raise AuthExpired("(YouTube answered 401/403.) Progress is saved — after logging "
                                      "in again, re-run the same command to continue.") from None
                if not _transient(e) or attempt == 5:
                    raise
                backoff = min(60, 2 ** attempt * (5 if "429" in msg else 1))
                print(f"  YouTube Music busy/unreachable ({msg[:80]}); retrying in {backoff}s")
                time.sleep(backoff)
            finally:
                self._last = time.monotonic()

    def __getattr__(self, name: str):
        return getattr(self.yt, name)
