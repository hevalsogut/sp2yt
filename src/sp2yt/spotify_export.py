"""Merge Spotify's "Download your data" export (Account data) into the library.

Why: since Feb 2026 the Web API only returns songs of playlists you own/collaborate on.
The privacy export (spotify.com/account/privacy -> "Account data") contains Playlist*.json and
YourLibrary.json, which may cover more. The export has no durations, so matches for these tracks
rely on title/artist/album only (and are a bit less certain).

Format (as observed; parsed defensively):
  Playlist1.json: {"playlists": [{"name", "items": [{"track": {"trackName","artistName","albumName","trackUri"},
                                                       "episode": ..., "localTrack": ...}]}]}
  YourLibrary.json: {"tracks": [{"artist","album","track","uri"}], "albums": [...], "artists": [...]}
"""

from __future__ import annotations

import json
from pathlib import Path


def _rec(title: str, artist: str, album: str | None, uri: str | None) -> dict:
    sid = uri.split(":")[-1] if uri and uri.startswith("spotify:track:") else None
    key = sid or f"local:{artist.lower()}|{title.lower()}"
    return {"key": key, "spotify_id": sid, "title": title, "artists": [artist] if artist else [],
            "album": album, "duration_ms": None, "isrc": None, "explicit": None, "is_local": sid is None}


def load_export(folder: Path) -> dict:
    playlists: list[dict] = []
    for f in sorted(folder.glob("Playlist*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        for p in data.get("playlists", []):
            items = []
            for it in p.get("items", []):
                t = it.get("track") or it.get("localTrack")
                if not t:
                    continue
                title = t.get("trackName") or t.get("name")
                artist = t.get("artistName") or t.get("artist") or ""
                if title:
                    items.append(_rec(title, artist, t.get("albumName"), t.get("trackUri") or t.get("uri")))
            playlists.append({"name": p.get("name") or "Untitled", "items": items})

    liked: list[dict] = []
    lib_file = folder / "YourLibrary.json"
    if lib_file.exists():
        lib = json.loads(lib_file.read_text(encoding="utf-8"))
        for t in lib.get("tracks", []):
            if t.get("track"):
                liked.append(_rec(t["track"], t.get("artist", ""), t.get("album"), t.get("uri")))
    return {"playlists": playlists, "liked": liked}


def merge_into_library(library: dict, export: dict, log=print) -> dict:
    """Fill playlists that the API returned incomplete; add export-only playlists. Never overwrites
    complete API data (API data has durations and ISRCs, which match better)."""
    tracks = library["tracks"]
    by_name: dict[str, list[dict]] = {}
    for p in library["playlists"]:
        by_name.setdefault(p["name"].strip().lower(), []).append(p)

    for ep in export["playlists"]:
        keys = []
        for r in ep["items"]:
            # If the API already gave us this track (by Spotify ID), keep the richer API record.
            tracks.setdefault(r["key"], r)
            keys.append(r["key"])
        candidates = by_name.get(ep["name"].strip().lower(), [])
        target = next((p for p in candidates if not p["complete"]), None)
        if target:
            target["items"] = keys
            target["complete"] = True
            target["source"] = "data-export"
            target.pop("note", None)
            log(f"Filled '{ep['name']}' from export: {len(keys)} songs")
        elif not candidates:
            library["playlists"].append({
                "id": f"export:{ep['name']}", "name": ep["name"], "description": "", "owner": None,
                "owned": True, "collaborative": False, "public": None, "total": len(keys),
                "items": keys, "skipped": [], "complete": True, "source": "data-export"})
            log(f"Added export-only playlist '{ep['name']}': {len(keys)} songs")

    if not library["liked"] and export["liked"]:
        for r in export["liked"]:
            tracks.setdefault(r["key"], r)
        library["liked"] = [{"key": r["key"], "added_at": None} for r in export["liked"]]
        log(f"Liked songs taken from export: {len(library['liked'])}")
    return library
