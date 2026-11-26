"""Minimal Spotify Web API client (Authorization Code + PKCE, no client secret needed).

Written against the post-February-2026 Web API:
  * playlist contents come from GET /playlists/{id}/items (``/tracks`` was removed), and only for
    playlists the user owns or collaborates on; other playlists return metadata only;
  * playlist objects use ``items`` where they used to use ``tracks`` (both are handled);
  * redirect URIs must use the loopback IP literal (127.0.0.1), never ``localhost``;
  * Development Mode apps only work while the app owner has Spotify Premium.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import secrets
import threading
import time
import urllib.parse
import webbrowser
from typing import Any, Iterator

import requests

from . import paths

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
SCOPES = "user-library-read playlist-read-private playlist-read-collaborative user-follow-read"
DEFAULT_REDIRECT = "http://127.0.0.1:8888/callback"


class SpotifyError(RuntimeError):
    pass


# --------------------------------------------------------------------------- auth

def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:128]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def login(client_id: str, redirect_uri: str = DEFAULT_REDIRECT) -> dict:
    """Interactive browser login; stores the token (with refresh token) in .secrets/."""
    parsed = urllib.parse.urlparse(redirect_uri)
    if parsed.hostname not in ("127.0.0.1", "[::1]", "::1"):
        raise SpotifyError("Redirect URI must use 127.0.0.1 (Spotify rejects 'localhost').")

    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(16)
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            # Only the genuine redirect (right path AND our random state) may finish the login;
            # anything else (favicon, another web page poking the port) is ignored.
            if (urllib.parse.urlparse(self.path).path != parsed.path
                    or not secrets.compare_digest(q.get("state", [""])[0], state)):
                self.send_response(404)
                self.end_headers()
                return
            result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Spotify login complete. You can close this tab." if "code" in q else "Login failed."
            self.wfile.write(f"<h2>{msg}</h2>".encode())

        def log_message(self, *args):  # silence
            pass

    # Bind to the loopback interface only, and keep serving until the real callback arrives (a stray
    # request such as /favicon.ico must not end the login) or 5 minutes pass.
    server = http.server.HTTPServer((parsed.hostname.strip("[]"), parsed.port or 80), Handler)
    server.timeout = 1
    deadline = time.time() + 300

    def serve():
        while "code" not in result and "error" not in result and time.time() < deadline:
            server.handle_request()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "scope": SCOPES,
        "state": state,
    })
    print(f"Opening browser for Spotify login. If it doesn't open, visit:\n{url}\n")
    webbrowser.open(url)
    thread.join(timeout=310)
    server.server_close()

    if result.get("state") != state:
        raise SpotifyError("Login failed: state mismatch or timed out.")
    if "code" not in result:
        raise SpotifyError(f"Login failed: {result.get('error', 'no code returned')}")

    r = requests.post(TOKEN_URL, data={
        "grant_type": "authorization_code",
        "code": result["code"],
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": verifier,
    }, timeout=30)
    if r.status_code != 200:
        raise SpotifyError(f"Token exchange failed: {r.status_code} {r.text}")
    token = r.json()
    token["expires_at"] = time.time() + token["expires_in"] - 60
    token["client_id"] = client_id
    paths.write_json(paths.SPOTIFY_TOKEN, token)
    return token


# --------------------------------------------------------------------------- client

class Spotify:
    def __init__(self) -> None:
        self.token = paths.read_json(paths.SPOTIFY_TOKEN)
        if not self.token:
            raise SpotifyError("Not logged in to Spotify. Run: sp2yt spotify-login")
        self.session = requests.Session()

    def _refresh(self) -> None:
        r = requests.post(TOKEN_URL, data={
            "grant_type": "refresh_token",
            "refresh_token": self.token["refresh_token"],
            "client_id": self.token["client_id"],
        }, timeout=30)
        if r.status_code != 200:
            raise SpotifyError(f"Token refresh failed ({r.status_code}). Run: sp2yt spotify-login")
        new = r.json()
        self.token.update(new)  # refresh_token may or may not be rotated
        self.token["expires_at"] = time.time() + new["expires_in"] - 60
        paths.write_json(paths.SPOTIFY_TOKEN, self.token)

    def get(self, url: str, params: dict | None = None, *, allow_403: bool = False) -> dict | None:
        if not url.startswith("http"):
            url = API + url
        for attempt in range(8):
            if time.time() >= self.token["expires_at"]:
                self._refresh()
            r = self.session.get(url, params=params, timeout=30,
                                 headers={"Authorization": f"Bearer {self.token['access_token']}"})
            if r.status_code == 200:
                return r.json()
            if r.status_code == 401:
                self._refresh()
                continue
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After", "5")) + 1
                body = r.text
                if "QUOTA_EXCEEDED" in body:
                    print(f"  Spotify quota exceeded; waiting {wait}s…")
                time.sleep(min(wait, 3600))
                continue
            if r.status_code >= 500:
                time.sleep(2 ** attempt)
                continue
            if r.status_code in (403, 404) and allow_403:
                return None
            if r.status_code == 403:
                raise SpotifyError(
                    "Spotify returned 403. Common causes: the app owner no longer has Premium, "
                    "or your account isn't added under 'User Management' in the developer dashboard. "
                    f"Details: {r.text}")
            raise SpotifyError(f"GET {url} failed: {r.status_code} {r.text}")
        raise SpotifyError(f"GET {url} failed after retries")

    def paginate(self, url: str, params: dict | None = None, *, key: str | None = None,
                 allow_403: bool = False) -> Iterator[dict]:
        page = self.get(url, params, allow_403=allow_403)
        while page:
            if key:
                page = page.get(key, page)
            yield from page.get("items") or []
            nxt = page.get("next")
            page = self.get(nxt, allow_403=allow_403) if nxt else None

    def me(self) -> dict:
        return self.get("/me")


# --------------------------------------------------------------------------- export

def track_record(t: dict) -> dict | None:
    """Normalise a Spotify track object into the fields we need for matching."""
    if not t or t.get("type", "track") != "track":
        return None
    artists = [a.get("name") for a in t.get("artists") or [] if a.get("name")]
    title = t.get("name") or ""
    if not title:
        return None
    sid = t.get("id")
    key = sid or f"local:{'|'.join(artists).lower()}|{title.lower()}"
    album = t.get("album") or {}
    return {
        "key": key,
        "spotify_id": sid,
        "title": title,
        "artists": artists,
        "album": album.get("name"),
        "duration_ms": t.get("duration_ms"),
        "isrc": (t.get("external_ids") or {}).get("isrc"),
        "explicit": t.get("explicit"),
        "is_local": bool(t.get("is_local")),
    }


def _entry_track(entry: dict) -> dict | None:
    # Feb 2026 renamed playlist entry "track" -> "item"; saved-tracks still uses "track".
    return entry.get("item") or entry.get("track")


def export_library(sp: Spotify, log=print) -> dict:
    user = sp.me()
    uid = user["id"]
    tracks: dict[str, dict] = {}

    def add(t: dict | None) -> str | None:
        rec = track_record(t) if t else None
        if not rec:
            return None
        tracks.setdefault(rec["key"], rec)
        return rec["key"]

    # Liked songs (newest first from API)
    liked = []
    for e in sp.paginate("/me/tracks", {"limit": 50}):
        k = add(_entry_track(e))
        if k:
            liked.append({"key": k, "added_at": e.get("added_at")})
    log(f"Liked songs: {len(liked)}")

    # Playlists
    playlists = []
    for p in sp.paginate("/me/playlists", {"limit": 50}):
        if not p:
            continue
        owned = (p.get("owner") or {}).get("id") == uid
        collab = bool(p.get("collaborative"))
        total = (p.get("items") or p.get("tracks") or {}).get("total")
        rec = {
            "id": p["id"], "name": p.get("name") or "Untitled", "description": p.get("description") or "",
            "owner": (p.get("owner") or {}).get("display_name") or (p.get("owner") or {}).get("id"),
            "owned": owned, "collaborative": collab, "public": p.get("public"),
            "total": total, "items": [], "skipped": [], "complete": False,
        }
        entries = sp.paginate(f"/playlists/{p['id']}/items", {"limit": 50}, allow_403=True)
        for e in entries:
            t = _entry_track(e)
            k = add(t)
            if k:
                rec["items"].append(k)
            elif t:
                rec["skipped"].append({"reason": t.get("type", "unknown"), "name": t.get("name")})
        got = len(rec["items"]) + len(rec["skipped"])
        rec["complete"] = total is None or got >= total
        if not rec["complete"]:
            rec["note"] = ("Spotify only returns songs for playlists you own or collaborate on. "
                           "Use 'sp2yt import-export' with your Spotify data download to fill this in.")
        log(f"Playlist '{rec['name']}': {len(rec['items'])}/{total} songs"
            + ("" if rec["complete"] else "  [INCOMPLETE — not owned by you]"))
        playlists.append(rec)

    # Saved albums
    albums = []
    for e in sp.paginate("/me/albums", {"limit": 50}):
        a = e.get("album") or {}
        if a.get("name"):
            albums.append({"id": a.get("id"), "name": a["name"],
                           "artists": [x["name"] for x in a.get("artists") or []],
                           "year": (a.get("release_date") or "")[:4], "total_tracks": a.get("total_tracks")})
    log(f"Saved albums: {len(albums)}")

    # Followed artists (cursor-paginated)
    artists = []
    for a in sp.paginate("/me/following", {"type": "artist", "limit": 50}, key="artists"):
        artists.append({"id": a.get("id"), "name": a.get("name")})
    log(f"Followed artists: {len(artists)}")

    return {
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "user_id": uid,
        "tracks": tracks,
        "liked": liked,
        "playlists": playlists,
        "albums": albums,
        "artists": artists,
    }
