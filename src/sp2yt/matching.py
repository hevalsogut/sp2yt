"""Scoring Spotify tracks against YouTube Music search candidates.

Score in [0, 1] built from:
  title similarity (base title, with noise such as "Remastered 2011" stripped)
  artist similarity (best overlap between artist lists)
  duration closeness (strong signal when available)
  album similarity (small bonus)
plus penalties for version mismatches (live / remix / acoustic / karaoke / cover / ...) and for
plain videos (non-"song" results) so the official audio track is preferred.
"""

from __future__ import annotations

import re
import unicodedata

from anyascii import anyascii
from rapidfuzz import fuzz

# Markers that mean a *different recording*, with the penalty applied when only one side has it.
VERSION_TAGS = {
    "live": (r"\blive\b|\bconcert\b|\bunplugged\b", 0.25),
    "remix": (r"\bremix\b|\brmx\b|\bbootleg\b|\brework\b|\bvip mix\b", 0.25),
    "acoustic": (r"\bacoustic\b", 0.20),
    "instrumental": (r"\binstrumental\b", 0.30),
    "karaoke": (r"\bkaraoke\b|\bbacking track\b|\bin the style of\b|\bmade (popular|famous) by\b|"
                r"\boriginally (performed|by)\b|\bas performed by\b|\bvocal version\b", 0.40),
    "cover": (r"\bcover\b|\btribute\b", 0.30),
    "sped": (r"\bsped up\b|\bslowed\b|\bnightcore\b|\b8d audio\b", 0.30),
    "demo": (r"\bdemo\b", 0.15),
    "edit": (r"\bradio edit\b|\bextended\b|\bclub mix\b", 0.08),
    "arrangement": (r"\bsolo (guitar|piano|violin|cello)\b|\b(piano|guitar|orchestral|string|8.bit|lo.?fi) "
                    r"(version|cover|arrangement)\b|\barr\.|\barranged\b|\blullaby\b|\bmusic box\b", 0.25),
}
VERSION_RE = {k: (re.compile(v, re.I), w) for k, (v, w) in VERSION_TAGS.items()}

ACCEPT = 0.80   # confident match
REVIEW = 0.62   # used, but listed in review.csv for a human to double-check


def fold(s: str) -> str:
    """Comparable form: Unicode-normalised, case-folded and transliterated to ASCII, so
    'Гио Пика' == 'Gio Pika', 'Şımarık' == 'Simarik', 'Señorita' == 'Senorita'."""
    s = unicodedata.normalize("NFKC", s or "").casefold().replace("’", "'")
    s = anyascii(s).lower()
    return s.replace("&", " and ")


def version_tags(s: str) -> set[str]:
    return {k for k, (rx, _) in VERSION_RE.items() if rx.search(s or "")}


def base_title(s: str, artists: list[str] | None = None) -> str:
    """Title without noise: bracketed/dashed suffixes are dropped unless they mark a different
    version ("(Live)", "- Acoustic"); "feat. X" is dropped. "Song - 2011 Remaster" -> "song"."""
    s = fold(s)
    s = re.sub(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]",
               lambda m: f" {m.group(1)} " if version_tags(m.group(1)) else " ", s)
    parts = re.split(r"\s+[-\u2013\u2014]\s+", s, maxsplit=1)
    if len(parts) == 2:
        names = _artist_names(artists or [])
        head = re.sub(r"^the\s+", "", parts[0].strip())
        if names and any(fuzz.ratio(h, n) >= 85 for h in _artist_names([head]) or [head] for n in names):
            s = parts[1]          # "Artist - Song" form: keep the song
        elif not version_tags(parts[1]):
            s = parts[0]          # "Song - 2011 Remaster" form: keep the song
    s = re.sub(r"\b(feat\.?|ft\.?|featuring)\s.*$", "", s)
    s = re.sub(r"[^\w\s']", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _artist_names(names: list[str]) -> list[str]:
    out = []
    for n in names or []:
        for part in re.split(r"\s*(?:,|&| x | and |feat\.?|ft\.?)\s*", fold(n)):
            part = re.sub(r"\s*-\s*topic$", "", part).strip()
            part = re.sub(r"^the\s+", "", part)
            part = re.sub(r"\s*(vevo|official)$", "", part).strip() or part  # "QueenVEVO", "Queen Official"
            if part:
                out.append(part)
    return out


def artist_score(src: list[str], cand: list[str], cand_title: str = "") -> float:
    """Primary artist must be present; other credited artists should be too (they may appear in
    the candidate title as 'feat. X'). Classical: composer + performer both count."""
    a, b = _artist_names(src), _artist_names(cand)
    if not a or not b:
        return 0.5
    title = fold(cand_title)

    def in_artists(x: str) -> float:
        return max(fuzz.ratio(x, y) for y in b) / 100

    # Primary artist must be a credited artist (a title like "made popular by X" doesn't count).
    primary = in_artists(a[0])
    # Featured artists may be credited only in the title ("Song (feat. X)").
    coverage = sum(in_artists(x) >= 0.85 or (i > 0 and len(x) >= 3 and x in title)
                   for i, x in enumerate(a)) / len(a)
    return 0.6 * primary + 0.4 * coverage


def foreign_artists(src: list[str], cand: list[str], src_title: str = "") -> int:
    """Candidate artists that aren't credited on the Spotify side (nor named in its title)."""
    a, b, title = _artist_names(src), _artist_names(cand), fold(src_title)
    if not a:
        return 0
    return sum(not (max(fuzz.ratio(y, x) for x in a) >= 85 or (len(y) >= 3 and y in title)) for y in b)


def missing_artists(src: list[str], cand: list[str], cand_title: str = "") -> int:
    a, b, title = _artist_names(src), _artist_names(cand), fold(cand_title)
    if not b:
        return 0
    return sum(not (max(fuzz.ratio(x, y) for y in b) >= 85 or (len(x) >= 3 and x in title)) for x in a)


def duration_score(src_ms: int | None, cand_s: int | None) -> float | None:
    if not src_ms or not cand_s:
        return None
    diff = abs(src_ms / 1000 - cand_s)
    if diff <= 3:
        return 1.0
    if diff <= 15:
        return 1.0 - (diff - 3) / 12 * 0.5   # 1.0 -> 0.5
    if diff <= 45:
        return 0.5 - (diff - 15) / 30 * 0.5  # 0.5 -> 0.0
    return 0.0


def score(track: dict, cand: dict) -> float:
    st, ct = track["title"], cand.get("title") or ""
    cand_artists = [a.get("name", "") for a in cand.get("artists") or []]
    src_artists = track.get("artists") or []
    bs, bc = base_title(st, src_artists), base_title(ct, src_artists + cand_artists)
    t = max(fuzz.ratio(bs, bc), fuzz.token_sort_ratio(bs, bc)) / 100
    a = artist_score(src_artists, cand_artists, ct)
    d = duration_score(track.get("duration_ms"), cand.get("duration_seconds"))
    album = (cand.get("album") or {}).get("name") if isinstance(cand.get("album"), dict) else None
    al = fuzz.token_set_ratio(fold(track.get("album") or ""), fold(album or "")) / 100 if album and track.get("album") else None

    parts = [(t, 0.45), (a, 0.35)]
    if d is not None:
        parts.append((d, 0.20))
    if al is not None:
        parts.append((al, 0.05))
    s = sum(v * w for v, w in parts) / sum(w for _, w in parts)
    if d is not None and d < 0.4:
        s -= 0.10  # >~20s apart: very likely a different recording/edit
    if t < 0.7:
        s -= 0.15  # different song title is disqualifying regardless of artist
    missing = missing_artists(src_artists, cand_artists, ct)
    s -= 0.08 * min(2, missing)
    if missing and foreign_artists(src_artists, cand_artists, st):
        s -= 0.15  # a credited artist is replaced by someone else: other performer (e.g. classical)

    # Version mismatch: "Song (Live)" vs studio "Song" etc.
    # Titles only: an original track often sits on an album named e.g. "September (sped up + slowed)".
    sv, cv = version_tags(st), version_tags(ct)
    s -= sum(VERSION_RE[k][1] for k in sv ^ cv)
    if cand.get("resultType") != "song":
        s -= 0.04  # prefer official audio tracks over music videos
    if cand.get("isAvailable") is False:
        s -= 0.5
    if track.get("explicit") is not None and cand.get("isExplicit") is not None \
            and track["explicit"] != cand["isExplicit"]:
        s -= 0.03  # clean vs explicit — same song, slight preference for the same edition
    if not cand.get("videoId"):
        s = 0.0
    return max(0.0, min(1.0, s))


def best_candidate(track: dict, candidates: list[dict]) -> tuple[dict | None, float]:
    best, best_s = None, 0.0
    for c in candidates:
        s = score(track, c)
        if s > best_s:
            best, best_s = c, s
    return best, best_s


def search_queries(track: dict) -> list[tuple[str, str]]:
    """(query, filter) attempts in order; matcher stops once a confident match is found."""
    artist = (track.get("artists") or [""])[0]
    title = track["title"]
    clean = re.sub(r"\s+[-–—]\s+.*remaster.*$", "", title, flags=re.I)
    q = [(f"{artist} {clean}".strip(), "songs")]
    if track.get("isrc"):
        q.append((track["isrc"], "songs"))
    if track.get("album"):
        q.append((f"{clean} {artist} {track['album']}".strip(), "songs"))
    q.append((f"{artist} {clean}".strip(), "videos"))
    return q
