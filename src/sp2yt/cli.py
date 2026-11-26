"""sp2yt — move your Spotify library to YouTube Music.

Run `sp2yt` on its own at any time to see where you are and what to do next.

  sp2yt spotify-login           log in to Spotify (asks for your app's Client ID)
  sp2yt ytm-login               log in to YouTube Music (reads copied headers from your clipboard)
  sp2yt export                  save your whole Spotify library to data/spotify_library.json
  sp2yt import-export DIR       (optional) fill followed playlists from Spotify's data download
  sp2yt match                   find each song/album/artist on YouTube Music
  sp2yt review [--apply]        list doubtful matches in data/review.csv / apply your edits
  sp2yt transfer [--dry-run]    create playlists, like songs, save albums, follow artists
  sp2yt verify                  read YouTube Music back and compare -> data/verification_report.md
  sp2yt cancel-guide            how to cancel Spotify Premium safely (only after verify passes)
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import paths


def _lib() -> dict:
    lib = paths.read_json(paths.LIBRARY)
    if not lib:
        sys.exit("No Spotify export yet. Run: sp2yt export")
    return lib


def _matches() -> dict:
    m = paths.read_json(paths.MATCHES)
    if not m:
        sys.exit("Nothing matched yet. Run: sp2yt match")
    return m


def _yt(check: bool = True):
    from .ytm import Throttled, connect
    return Throttled(connect(check=check))


# --------------------------------------------------------------------------- commands

def cmd_spotify_login(a):
    from .spotify import login
    cid = a.client_id or os.environ.get("SPOTIFY_CLIENT_ID")
    if not cid:
        print("Create an app at https://developer.spotify.com/dashboard with redirect URI\n"
              f"  {a.redirect_uri}\nand tick 'Web API'. Then copy its Client ID from Settings.\n")
        cid = input("Spotify Client ID: ").strip()
    if not cid or not cid.isalnum():
        sys.exit("That doesn't look like a Client ID (32 letters/digits).")
    login(cid, a.redirect_uri)
    print("Spotify login OK ✓  Next: sp2yt ytm-login")


def cmd_ytm_login(a):
    from .ytm import login_from_headers
    raw = Path(a.file).read_text(encoding="utf-8") if a.file else None
    login_from_headers(raw)
    print("Next: " + _next_step())


def cmd_export(a):
    from .spotify import Spotify, export_library
    lib = export_library(Spotify())
    paths.write_json(paths.LIBRARY, lib)
    inc = [p["name"] for p in lib["playlists"] if not p["complete"]]
    print(f"\nSaved to {paths.LIBRARY}: {len(lib['tracks'])} unique songs, "
          f"{len(lib['liked'])} liked, {len(lib['playlists'])} playlists.")
    if inc:
        print(f"\n{len(inc)} playlist(s) are by other people, so Spotify won't give their songs to apps:")
        for n in inc:
            print(f"  - {n}")
        print("To include one: in the Spotify desktop app open it, click a song, Cmd/Ctrl+A, right-click →\n"
              "Add to playlist → New playlist; remove the original from your library; run 'sp2yt export' again.\n"
              "Or just ignore them — everything else still transfers.")
    print("\nNext: sp2yt match")


def cmd_import_export(a):
    from .spotify_export import load_export, merge_into_library
    folder = Path(a.folder).expanduser()
    if not folder.is_dir():
        sys.exit(f"Not a folder: {folder}")
    lib = merge_into_library(_lib(), load_export(folder))
    paths.write_json(paths.LIBRARY, lib)


def cmd_match(a):
    from .pipeline import match_albums_artists, match_tracks, write_review
    lib, yt = _lib(), _yt(check=False)   # searching works without login
    m = match_tracks(yt, lib, rematch=a.rematch)
    if not a.songs_only:
        m = match_albums_artists(yt, lib)
    n = write_review(lib, m)
    _print_status(lib, m)
    if n:
        print(f"\n{n} song(s) need a decision → {paths.REVIEW_CSV}\n"
              "Next: open it, fill the 'override' column, then run: sp2yt review --apply")
    else:
        print("\nEverything matched. Next: sp2yt transfer --dry-run")


def cmd_review(a):
    from .pipeline import apply_review, write_review
    lib, m = _lib(), _matches()
    if a.apply:
        applied, skipped = apply_review(m, accept_suggestions=a.accept_suggestions)
        print(f"Applied {applied} fixes, {skipped} skips.\nNext: sp2yt transfer --dry-run")
        return
    n = write_review(lib, m, include_all=a.all, liked_only=a.liked_only)
    print(f"Wrote {n} rows to {paths.REVIEW_CSV}\n\n"
          "Fill the 'override' column:\n"
          "  ok                        accept the suggested match (listen via yt_url)\n"
          "  <music.youtube.com link>  use this song instead\n"
          "  skip                      leave it out\n"
          "Save as CSV, then run: sp2yt review --apply\n"
          "('review' rows are NOT transferred until accepted. If the suggestions look right,\n"
          " 'sp2yt review --apply --accept-suggestions' accepts all untouched 'review' rows.)")


def cmd_transfer(a):
    from .pipeline import transfer
    lib, m = _lib(), _matches()
    what = set(a.only.split(",")) if a.only else {"playlists", "liked", "albums", "artists"}
    bad = what - {"playlists", "liked", "albums", "artists"}
    if bad:
        sys.exit(f"Unknown --only value(s): {', '.join(bad)}")
    transfer(_yt(), lib, m, what=what, dry=a.dry_run, liked_playlist=not a.no_liked_playlist)
    print("\nDry run finished — nothing was changed. Next: sp2yt transfer" if a.dry_run
          else "\nDone. Next: sp2yt verify")


def cmd_verify(a):
    from .pipeline import verify
    ok = verify(_yt(), _lib(), _matches())
    print("\nVERIFIED ✓ — everything that was matched is on YouTube Music.\n"
          "When you're happy, see: sp2yt cancel-guide" if ok else
          "\nNot everything is there — see the report above. Lines marked 'incomplete source' are\n"
          "playlists by other people that you chose not to copy; those are expected.\n"
          "Otherwise re-run 'sp2yt transfer' (it resumes) and fix songs via data/review.csv.")
    sys.exit(0 if ok else 1)


def _print_status(lib, m):
    from .pipeline import needed_track_keys
    keys = needed_track_keys(lib)
    c: dict[str, int] = {}
    for k in keys:
        s = ((m or {}).get("tracks", {}).get(k) or {}).get("status", "pending")
        c[s] = c.get(s, 0) + 1
    print(f"\nSongs: {len(keys)} unique — " + ", ".join(f"{k}: {v}" for k, v in sorted(c.items())))
    print(f"Playlists: {len(lib['playlists'])} ({sum(not p['complete'] for p in lib['playlists'])} by others)"
          f" · Liked: {len(lib['liked'])} · Albums: {len(lib['albums'])} · Artists: {len(lib['artists'])}")


def _next_step() -> str:
    if not paths.SPOTIFY_TOKEN.exists():
        return "sp2yt spotify-login"
    if not (paths.YTM_BROWSER_AUTH.exists() or paths.YTM_OAUTH_AUTH.exists()):
        return "sp2yt ytm-login"
    if not paths.LIBRARY.exists():
        return "sp2yt export"
    lib, m = paths.read_json(paths.LIBRARY), paths.read_json(paths.MATCHES)
    from .pipeline import needed_track_keys
    if not m or any(k not in m["tracks"] for k in needed_track_keys(lib)):
        return "sp2yt match"
    if not paths.STATE.exists():
        return "sp2yt review  (optional: check doubtful matches)  →  sp2yt transfer --dry-run  →  sp2yt transfer"
    if not paths.REPORT.exists():
        return "sp2yt verify"
    return "check data/verification_report.md; when happy: sp2yt cancel-guide"


def cmd_status(a):
    lib = paths.read_json(paths.LIBRARY)
    if lib:
        _print_status(lib, paths.read_json(paths.MATCHES))
    print(f"\nNext step: {_next_step()}")


CANCEL_GUIDE = """
Cancelling Spotify Premium — do this ONLY after `sp2yt verify` looks good and you've spot-checked
YouTube Music. Spotify apps in Development Mode only work while the owner has Premium, so this
tool can't read Spotify any more afterwards. (Fixing matches and re-running transfer still works —
they only use the saved export.)

1. Keep a backup: copy data/spotify_library.json somewhere safe (it's your whole library).
   Optionally also request https://www.spotify.com/account/privacy/ → "Account data".
2. Check how you pay. If you subscribed through Apple (App Store), Google Play, or a phone carrier /
   bundle, you must cancel THERE, not on spotify.com.
3. Otherwise: log in at https://www.spotify.com/account/subscription/ → "Change plan" →
   scroll to "Spotify Free" → "Cancel Premium" and confirm.
4. Premium lasts until the end of the billing period; then the account becomes Spotify Free.
   Your Spotify playlists are not deleted.
5. Family / Duo plan owners: cancelling removes Premium for every member.

This tool deliberately does not cancel for you: Spotify has no API for it, and it's a billing
decision you should confirm yourself.
"""


def main(argv=None):
    p = argparse.ArgumentParser(prog="sp2yt", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("spotify-login", help="log in to Spotify")
    s.add_argument("--client-id")
    s.add_argument("--redirect-uri", default="http://127.0.0.1:8888/callback")
    s.set_defaults(fn=cmd_spotify_login)

    s = sub.add_parser("ytm-login", help="log in to YouTube Music from copied request headers")
    s.add_argument("--file", help="read headers from this file instead of the clipboard")
    s.set_defaults(fn=cmd_ytm_login)

    sub.add_parser("export", help="save your Spotify library").set_defaults(fn=cmd_export)

    s = sub.add_parser("import-export", help="merge Spotify's data download")
    s.add_argument("folder", help="unzipped 'my_spotify_data' folder")
    s.set_defaults(fn=cmd_import_export)

    s = sub.add_parser("match", help="find everything on YouTube Music")
    s.add_argument("--rematch", action="store_true", help="re-search songs already matched (keeps your overrides)")
    s.add_argument("--songs-only", action="store_true")
    s.set_defaults(fn=cmd_match)

    s = sub.add_parser("review", help="check doubtful matches")
    s.add_argument("--apply", action="store_true", help="apply the edits you made in review.csv")
    s.add_argument("--all", action="store_true", help="include confident matches too")
    s.add_argument("--liked-only", action="store_true", help="only list your liked songs")
    s.add_argument("--accept-suggestions", action="store_true",
                   help="with --apply: accept every 'review' suggestion you didn't mark otherwise")
    s.set_defaults(fn=cmd_review)

    s = sub.add_parser("transfer", help="write everything to YouTube Music")
    s.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    s.add_argument("--only", help="comma list: playlists,liked,albums,artists")
    s.add_argument("--no-liked-playlist", action="store_true",
                   help="don't also create a 'Spotify Liked Songs' playlist (likes are still applied)")
    s.set_defaults(fn=cmd_transfer)

    sub.add_parser("verify", help="check YouTube Music against your export").set_defaults(fn=cmd_verify)
    sub.add_parser("status", help="where am I / what's next").set_defaults(fn=cmd_status)
    sub.add_parser("cancel-guide", help="how to cancel Spotify Premium").set_defaults(
        fn=lambda a: print(CANCEL_GUIDE))

    a = p.parse_args(argv)
    if not a.cmd:
        p.print_usage()
        cmd_status(a)
        return
    try:
        a.fn(a)
    except KeyboardInterrupt:
        sys.exit("\nInterrupted — progress is saved; re-run the same command to resume.")
    except SystemExit:
        raise
    except Exception as e:  # show a readable message, not a traceback, unless debugging
        if os.environ.get("SP2YT_DEBUG"):
            raise
        sys.exit(f"\nError: {type(e).__name__}: {str(e)[:500]}\n"
                 "Progress is saved — re-run the same command to resume. "
                 "(Set SP2YT_DEBUG=1 to see the full traceback.)")


if __name__ == "__main__":
    main()
