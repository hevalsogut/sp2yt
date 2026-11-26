"""match -> review -> transfer -> verify. Every step is resumable and idempotent."""

from __future__ import annotations

import csv
import time
from typing import Iterable

from ytmusicapi.models.content.enums import LikeStatus

from . import matching, paths
from .ytm import Throttled

YT_PLAYLIST_MAX = 5000  # YouTube playlist size limit
ADD_CHUNK = 50


def _save_every(n: int):
    count = {"i": 0}

    def tick(path, data):
        count["i"] += 1
        if count["i"] % n == 0:
            paths.write_json(path, data)
    return tick


# =========================================================================== match

def needed_track_keys(lib: dict) -> list[str]:
    seen, out = set(), []
    for k in [e["key"] for e in lib["liked"]] + [k for p in lib["playlists"] for k in p["items"]]:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def match_tracks(yt: Throttled, lib: dict, *, rematch: bool = False, log=print) -> dict:
    matches: dict = paths.read_json(paths.MATCHES, {"tracks": {}, "albums": {}, "artists": {}})
    tick = _save_every(25)
    keys = needed_track_keys(lib)
    todo = [k for k in keys if rematch or k not in matches["tracks"]
            or matches["tracks"][k].get("status") == "error"]
    log(f"Tracks to match: {len(todo)} (of {len(keys)} unique; {len(keys) - len(todo)} cached)")

    for i, key in enumerate(todo, 1):
        old = matches["tracks"].get(key, {})
        if old.get("override"):
            continue  # user decision always wins
        t = lib["tracks"][key]
        best, best_s, tried = None, 0.0, []
        try:
            for query, flt in matching.search_queries(t):
                results = yt.call(yt.search, query, filter=flt, limit=10)
                tried.append(f"{flt}:{query}")
                cand, s = matching.best_candidate(t, results or [])
                if s > best_s:
                    best, best_s = cand, s
                if best_s >= matching.ACCEPT:
                    break
        except Exception as e:  # keep going; error entries are retried next run
            matches["tracks"][key] = {"status": "error", "error": str(e)[:300]}
            log(f"  [{i}/{len(todo)}] ERROR {t['title']}: {e}")
            continue

        status = ("matched" if best_s >= matching.ACCEPT else
                  "review" if best_s >= matching.REVIEW else "unmatched")
        matches["tracks"][key] = {
            "status": status,
            "score": round(best_s, 3),
            "videoId": best.get("videoId") if best and status != "unmatched" else None,
            "candidate": _cand_summary(best) if best else None,
            "queries": tried,
        }
        mark = {"matched": "✓", "review": "?", "unmatched": "✗"}[status]
        log(f"  [{i}/{len(todo)}] {mark} {best_s:.2f}  {', '.join(t['artists'])} — {t['title']}"
            + (f"  →  {matches['tracks'][key]['candidate']['label']}" if best else ""))
        tick(paths.MATCHES, matches)

    paths.write_json(paths.MATCHES, matches)
    return matches


def _cand_summary(c: dict) -> dict:
    artists = ", ".join(a.get("name", "") for a in c.get("artists") or [])
    return {"videoId": c.get("videoId"), "title": c.get("title"), "artists": artists,
            "album": (c.get("album") or {}).get("name") if isinstance(c.get("album"), dict) else None,
            "duration_s": c.get("duration_seconds"), "type": c.get("resultType"),
            "label": f"{artists} — {c.get('title')} [{c.get('resultType')}]"}


def match_albums_artists(yt: Throttled, lib: dict, log=print) -> dict:
    from rapidfuzz import fuzz
    matches = paths.read_json(paths.MATCHES, {"tracks": {}, "albums": {}, "artists": {}})

    for a in lib["albums"]:
        key = a["id"] or a["name"]
        if key in matches["albums"]:
            continue
        res = yt.call(yt.search, f"{a['name']} {' '.join(a['artists'][:1])}", filter="albums", limit=10) or []
        best, best_s = None, 0.0
        for r in res:
            ra = [x.get("name", "") for x in r.get("artists") or []]
            s = (0.6 * fuzz.ratio(matching.base_title(a["name"]), matching.base_title(r.get("title", ""))) / 100
                 + 0.4 * matching.artist_score(a["artists"], ra))
            if a.get("year") and r.get("year") and str(r["year"]) != a["year"]:
                s -= 0.05
            if s > best_s and r.get("playlistId"):
                best, best_s = r, s
        ok = best_s >= 0.80
        matches["albums"][key] = {"status": "matched" if ok else "unmatched", "score": round(best_s, 3),
                                  "playlistId": best["playlistId"] if ok else None,
                                  "label": f"{best.get('title')} — {', '.join(x.get('name','') for x in best.get('artists') or [])}" if best else None}
        log(f"  album {'✓' if ok else '✗'} {best_s:.2f} {a['name']}")
    paths.write_json(paths.MATCHES, matches)

    for ar in lib["artists"]:
        key = ar["id"] or ar["name"]
        if key in matches["artists"]:
            continue
        res = yt.call(yt.search, ar["name"], filter="artists", limit=5) or []
        best, best_s = None, 0.0
        for r in res:
            s = fuzz.ratio(matching.fold(ar["name"]), matching.fold(r.get("artist", ""))) / 100
            if s > best_s and r.get("browseId"):
                best, best_s = r, s
        ok = best_s >= 0.90
        matches["artists"][key] = {"status": "matched" if ok else "unmatched", "score": round(best_s, 3),
                                   "browseId": best["browseId"] if ok else None,
                                   "label": best.get("artist") if best else None}
        log(f"  artist {'✓' if ok else '✗'} {best_s:.2f} {ar['name']}")
    paths.write_json(paths.MATCHES, matches)
    return matches


# =========================================================================== review

REVIEW_COLS = ["key", "status", "score", "spotify_artist", "spotify_title", "spotify_album",
               "spotify_duration", "yt_match", "yt_url", "override"]


def _cell(v) -> str:
    """Song titles come from third parties; a title like '=HYPERLINK(...)' would run as a formula
    when review.csv is opened in Excel/Numbers/Sheets. Prefix such cells with an apostrophe."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def write_review(lib: dict, matches: dict, include_all: bool = False, liked_only: bool = False) -> int:
    rows = []
    liked = {e["key"] for e in lib["liked"]}
    for key in needed_track_keys(lib):
        if liked_only and key not in liked:
            continue
        m = matches["tracks"].get(key)
        if not m:
            continue
        if not include_all and m["status"] == "matched" and not m.get("override"):
            continue
        t = lib["tracks"][key]
        dur = t.get("duration_ms")
        rows.append({
            "key": key, "status": m["status"], "score": m.get("score"),
            "spotify_artist": ", ".join(t["artists"]), "spotify_title": t["title"],
            "spotify_album": t.get("album") or "",
            "spotify_duration": f"{dur // 60000}:{dur // 1000 % 60:02d}" if dur else "",
            "yt_match": (m.get("candidate") or {}).get("label", ""),
            "yt_url": (f"https://music.youtube.com/watch?v={vid}"
                       if (vid := m.get("videoId") or (m.get("candidate") or {}).get("videoId")) else ""),
            "override": m.get("override", ""),
        })
    rows.sort(key=lambda r: ({"error": 0, "unmatched": 1, "review": 2}.get(r["status"], 3), r["score"] or 0))
    paths.DATA.mkdir(parents=True, exist_ok=True)
    with open(paths.REVIEW_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=REVIEW_COLS)
        w.writeheader()
        w.writerows({k: (v if k in ("key", "score") else _cell(v)) for k, v in r.items()} for r in rows)
    return len(rows)


def apply_review(matches: dict, accept_suggestions: bool = False) -> tuple[int, int]:
    """override column: a YT Music URL / videoId to force a match, 'ok' to accept the suggestion,
    or 'skip' to leave the song out. accept_suggestions: treat empty overrides on 'review' rows as 'ok'."""
    import re
    applied = skipped = 0
    with open(paths.REVIEW_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            o = (row.get("override") or "").strip().lstrip("'")
            m = matches["tracks"].get(row["key"])
            if not o and accept_suggestions and row.get("status") == "review":
                o = "ok"
            if not o or not m:
                continue
            if o.lower() == "skip":
                m.update(status="skipped", videoId=None, override="skip")
                skipped += 1
            elif o.lower() == "ok":
                vid = m.get("videoId") or (m.get("candidate") or {}).get("videoId")
                if vid:
                    m.update(status="matched", videoId=vid, override="ok")
                    applied += 1
            else:
                vid = re.search(r"(?:v=|youtu\.be/|^)([A-Za-z0-9_-]{11})(?:\b|$)", o)
                if vid:
                    m.update(status="matched", videoId=vid.group(1), override=o)
                    applied += 1
    paths.write_json(paths.MATCHES, matches)
    return applied, skipped


# =========================================================================== transfer

def resolved(matches: dict, keys: Iterable[str]) -> list[str]:
    """Video ids for confidently matched (or user-approved) keys, in order, deduped.
    'review' matches are NOT transferred until approved in review.csv — a missing song is listed
    in the report, a wrong song would silently end up in your playlist."""
    out, seen = [], set()
    for k in keys:
        m = matches["tracks"].get(k) or {}
        if m.get("status") == "matched" and m.get("videoId") and m["videoId"] not in seen:
            seen.add(m["videoId"])
            out.append(m["videoId"])
    return out


def _existing_video_ids(yt: Throttled, playlist_id: str) -> list[str]:
    pl = yt.call(yt.get_playlist, playlist_id, limit=None)
    return [t["videoId"] for t in pl.get("tracks") or [] if t.get("videoId")]


def _add(yt: Throttled, playlist_id: str, vids: list[str], dry: bool, log) -> int:
    added = 0
    for i in range(0, len(vids), ADD_CHUNK):
        chunk = vids[i:i + ADD_CHUNK]
        if dry:
            added += len(chunk)
            continue
        res = yt.call(yt.add_playlist_items, playlist_id, chunk, duplicates=False, write=True)
        if isinstance(res, dict) and "SUCCEEDED" in str(res.get("status")):
            added += len(chunk)
        else:
            # A bad videoId can fail the whole batch; fall back to one at a time.
            log(f"    batch failed ({str(res)[:150]}); adding individually")
            for v in chunk:
                r = yt.call(yt.add_playlist_items, playlist_id, [v], duplicates=False, write=True)
                if isinstance(r, dict) and "SUCCEEDED" in str(r.get("status")):
                    added += 1
                else:
                    log(f"    could not add {v}")
    return added


def sync_playlist(yt: Throttled, state: dict, sid: str, title: str, description: str,
                  vids: list[str], dry: bool, log) -> None:
    """Create (or resume) the YT playlist(s) for one Spotify playlist and add missing songs."""
    entry = state["playlists"].setdefault(sid, {"title": title, "yt_ids": []})
    if entry.get("deleted_by_user"):
        log(f"  skip '{title}' (you deleted it on YouTube Music)")
        return
    parts = [vids[i:i + YT_PLAYLIST_MAX] for i in range(0, max(len(vids), 1), YT_PLAYLIST_MAX)]
    for n, part in enumerate(parts):
        name = title if n == 0 else f"{title} ({n + 1})"
        pid = None
        if n < len(entry["yt_ids"]) and not dry:
            try:
                pid = entry["yt_ids"][n]
                have = set(_existing_video_ids(yt, pid))
            except KeyError:
                # Empty browse response = the playlist no longer exists: the user deleted it.
                # Respect that and never recreate it.
                log(f"  '{name}' was deleted on YouTube Music — leaving it deleted")
                entry["deleted_by_user"] = True
                paths.write_json(paths.STATE, state)
                return
        elif n < len(entry["yt_ids"]):
            pid, have = entry["yt_ids"][n], set()
        if pid is None:
            if dry:
                log(f"  [dry-run] would create '{name}' with {len(part)} songs")
                continue
            pid = yt.call(yt.create_playlist, name[:150], description[:5000], "PRIVATE", write=True)
            if not isinstance(pid, str):
                raise RuntimeError(f"create_playlist failed for '{name}': {str(pid)[:200]}")
            entry["yt_ids"].append(pid)
            paths.write_json(paths.STATE, state)  # persist id immediately → no duplicate playlists on resume
            have = set()
        missing = [v for v in part if v not in have]
        if missing:
            _add(yt, pid, missing, dry, log)
            if dry:
                log(f"  [dry-run] '{name}': would add {len(missing)}")
            else:
                now = set(_existing_video_ids(yt, pid))  # read back: report what's really there
                log(f"  '{name}': {len(set(part) & now)}/{len(part)} songs on YouTube Music")
        else:
            log(f"  '{name}': already complete ({len(part)})")
        paths.write_json(paths.STATE, state)


def transfer(yt: Throttled, lib: dict, matches: dict, *, what: set[str], dry: bool,
             liked_playlist: bool, log=print) -> None:
    state = paths.read_json(paths.STATE, {"playlists": {}, "liked": [], "albums": [], "artists": []})
    state.setdefault("liked", [])

    if "playlists" in what:
        log("== Playlists")
        for p in lib["playlists"]:
            vids = resolved(matches, p["items"])
            if not vids:
                log(f"  skip '{p['name']}' (no matched songs{'; incomplete export' if not p['complete'] else ''})")
                continue
            desc = (p.get("description") or "") + "\n\nImported from Spotify."
            sync_playlist(yt, state, p["id"], p["name"], desc.strip(), vids, dry, log)

    if "liked" in what:
        log("== Liked songs")
        # Spotify lists newest first; like oldest first so YT Music's "Liked music" ends up newest-first too.
        vids = resolved(matches, [e["key"] for e in reversed(lib["liked"])])
        done = set(state["liked"])
        todo = [v for v in vids if v not in done]
        log(f"  {len(todo)} to like ({len(done)} already done)")
        tick = _save_every(20)
        start = time.monotonic()
        for i, v in enumerate(todo, 1):
            if not dry:
                yt.call(yt.rate_song, v, LikeStatus.LIKE, write=True)
                state["liked"].append(v)
                tick(paths.STATE, state)
            if i % 25 == 0 or i == len(todo):
                eta = (time.monotonic() - start) / i * (len(todo) - i)
                log(f"  liked {i}/{len(todo)}" + (f"  (~{eta / 60:.0f} min left)" if i < len(todo) else ""))
        paths.write_json(paths.STATE, state)
        if liked_playlist:
            # Also keep an exact, ordered copy (newest first, like Spotify).
            ordered = resolved(matches, [e["key"] for e in lib["liked"]])
            sync_playlist(yt, state, "__liked__", "Spotify Liked Songs",
                          "Liked Songs imported from Spotify (newest first).", ordered, dry, log)

    if "albums" in what:
        log("== Saved albums")
        for a in lib["albums"]:
            m = matches["albums"].get(a["id"] or a["name"]) or {}
            pid = m.get("playlistId")
            if not pid or pid in state["albums"]:
                continue
            if not dry:
                yt.call(yt.rate_playlist, pid, LikeStatus.LIKE, write=True)
                state["albums"].append(pid)
                paths.write_json(paths.STATE, state)
            log(f"  saved {a['name']}")

    if "artists" in what:
        log("== Followed artists")
        for ar in lib["artists"]:
            m = matches["artists"].get(ar["id"] or ar["name"]) or {}
            bid = m.get("browseId")
            if not bid or bid in state["artists"]:
                continue
            if not dry:
                # ytmusicapi docs: subscribe with the channelId returned by get_artist, not the search id.
                info = yt.call(yt.get_artist, bid)
                cid = info.get("channelId") or bid
                yt.call(yt.subscribe_artist, cid, write=True)
                state["artists"].append(bid)
                paths.write_json(paths.STATE, state)
            log(f"  subscribed {ar['name']}")


# =========================================================================== verify

def verify(yt: Throttled, lib: dict, matches: dict, log=print) -> bool:
    state = paths.read_json(paths.STATE, {"playlists": {}, "liked": [], "albums": [], "artists": []})
    lines = ["# Spotify → YouTube Music verification report", ""]
    ok_all = True

    lines += ["## Playlists", "", "| Spotify playlist | Spotify songs | Matched | On YT Music | Status |",
              "|---|---|---|---|---|"]
    for p in lib["playlists"]:
        expected = resolved(matches, p["items"])
        st = state["playlists"].get(p["id"]) or {}
        if st.get("deleted_by_user"):
            lines.append(f"| {p['name']} | {p.get('total') or len(p['items'])} | {len(expected)} | – | skipped (you deleted it) |")
            continue
        ids = st.get("yt_ids", [])
        actual: list[str] = []
        gone = False
        for pid in ids:
            try:
                actual += _existing_video_ids(yt, pid)
            except KeyError:
                gone = True
        missing = set(expected) - set(actual)
        if gone:
            status = "✗ deleted on YouTube Music (run transfer to mark it skipped)"
            ok_all = False
        elif not p["complete"]:
            status = "⚠ incomplete source (not owned)"
            ok_all = False
        elif expected and not ids:
            status = "✗ not created"
            ok_all = False
        elif missing:
            status = f"✗ {len(missing)} missing"
            ok_all = False
        else:
            status = "✓"
        lines.append(f"| {p['name']} | {p.get('total') or len(p['items'])} | {len(expected)} | {len(set(actual))} | {status} |")

    liked_expected = set(resolved(matches, [e["key"] for e in lib["liked"]]))
    liked_actual = set()
    if liked_expected:
        ls = yt.call(yt.get_liked_songs, limit=None)
        liked_actual = {t["videoId"] for t in ls.get("tracks") or [] if t.get("videoId")}
    lm = liked_expected - liked_actual
    ok_all &= not lm
    lines += ["", "## Liked songs", "",
              f"Spotify: {len(lib['liked'])} · matched: {len(liked_expected)} · liked on YT Music: "
              f"{len(liked_expected & liked_actual)} · missing: {len(lm)}"]
    if lm:
        by_vid = {v.get("videoId"): (k, v) for k, v in matches["tracks"].items() if v.get("videoId")}
        lines += ["", "Missing from 'Liked music'. Usually the match is a plain YouTube *video* (these "
                  "land in YouTube 'Liked videos' instead); give it an official song link in review.csv:", ""]
        for v in sorted(lm):
            k, m = by_vid.get(v, (None, {}))
            t = lib["tracks"].get(k) or {}
            kind = (m.get("candidate") or {}).get("type") or "?"
            lines.append(f"- {', '.join(t.get('artists') or [])} — {t.get('title')} "
                         f"(matched a {kind}: https://music.youtube.com/watch?v={v})")

    total_keys = needed_track_keys(lib)
    by_status: dict[str, int] = {}
    for k in total_keys:
        s = (matches["tracks"].get(k) or {}).get("status", "not matched yet")
        by_status[s] = by_status.get(s, 0) + 1
    lines += ["", "## Song matching", "", f"Unique songs: {len(total_keys)}", ""]
    lines += [f"- {k}: {v}" for k, v in sorted(by_status.items())]

    not_moved = []
    for k in total_keys:
        m = matches["tracks"].get(k) or {}
        if m.get("status") != "matched":
            t = lib["tracks"][k]
            not_moved.append(f"- {', '.join(t['artists'])} — {t['title']} ({m.get('status', 'not matched')})")
    if not_moved:
        lines += ["", "## Songs NOT on YouTube Music (fix in data/review.csv or add by hand)", ""] + not_moved

    a_ok = sum(1 for a in lib["albums"] if (matches["albums"].get(a["id"] or a["name"]) or {}).get("playlistId") in state["albums"])
    r_ok = sum(1 for r in lib["artists"] if (matches["artists"].get(r["id"] or r["name"]) or {}).get("browseId") in state["artists"])
    lines += ["", "## Library", "", f"Albums saved: {a_ok}/{len(lib['albums'])}",
              f"Artists subscribed: {r_ok}/{len(lib['artists'])}"]

    paths.REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("\n".join(lines))
    log(f"\nReport written to {paths.REPORT}")
    return ok_all
