# sp2yt: Spotify → YouTube Music

[![tests](../../actions/workflows/tests.yml/badge.svg)](../../actions/workflows/tests.yml)

Move your **liked songs, playlists, saved albums and followed artists** from Spotify to YouTube
Music, without wrong songs, without duplicates, and with a report that proves what arrived.

```
$ sp2yt verify
## Liked songs
Spotify: 1203 · matched: 1188 · liked on YT Music: 1188 · missing: 0
## Library
Albums saved: 12/12 · Artists subscribed: 30/30
```

* **Accurate.** Every song is scored on title, *all* credited artists, duration and album. Live,
  remix, karaoke, cover, sped-up, lullaby and "made popular by" versions are rejected unless that's
  what you had. Cyrillic, Turkish, accented and other non-Latin names are transliterated, so
  `Гио Пика` matches `Gio Pika`.
* **Safe.** Uncertain matches are **not** added until you approve them in a spreadsheet. A wrong
  song in your library is worse than a missing one. All playlists it creates are private.
* **Resumable.** Stop it at any point (Ctrl-C, Wi-Fi drop, expired login) and run the same command
  again. It continues where it stopped and never adds anything twice.
* **Verified.** `sp2yt verify` reads YouTube Music back and lists exactly what's missing and why.

> Unofficial tool, not affiliated with Spotify or Google. YouTube Music access uses the community
> library [ytmusicapi](https://github.com/sigma67/ytmusicapi).

---

## Before you start: important facts (2026)

| | |
|---|---|
| 🔴 **Spotify Premium is required while migrating.** Since Feb 2026 Spotify's developer API only works for apps whose owner has Premium. | Migrate **first**, cancel Premium **last**. |
| 🟡 **Playlists by other people can't be read.** Spotify only gives apps the songs of playlists you created or collaborate on. | Copy the ones you want into your own playlist first (see [Followed playlists](#followed-playlists)). |
| 🟡 **YouTube Music logins expire.** The tool logs in with your browser's request headers. Chrome's copies expire within ~10 minutes. | Use a Firefox private window, or run the command right after logging in. Progress is saved either way. |

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) (a Python installer). On
macOS: `brew install uv`.

```bash
git clone https://github.com/hevalsogut/sp2yt.git
cd sp2yt
uv sync
```

Run commands as `uv run sp2yt <command>`. At any time, **`uv run sp2yt`** on its own shows where
you are and what to do next.

## Step by step

### 1. Log in to Spotify (once)

1. Open https://developer.spotify.com/dashboard → **Create app**.
2. **Redirect URI:** `http://127.0.0.1:8888/callback` (it must be `127.0.0.1`; `localhost` is rejected) → **Add**.
3. Tick **Web API** → **Save**. Open **Settings** and copy the **Client ID**. No secret is needed.
4. Run the command below and paste the Client ID when asked. A browser tab opens: click **Agree**.

```bash
uv run sp2yt spotify-login
```

### 2. Log in to YouTube Music

1. Open a **private window**. Firefox (`Cmd/Ctrl+Shift+P`) is best.
2. Go to https://music.youtube.com and sign in.
3. Open DevTools (`Cmd+Option+I` / `F12`) → **Network** → type `browse` in the filter → click **Library**.
4. Click a **POST** `browse` request with status **200** and copy its **request headers**:
   * Firefox: *Request Headers* → toggle **Raw** → select all → copy
   * Chrome: right-click the request → **Copy → Copy request headers**
5. Run the command below. It reads the headers from your clipboard and checks that they work.

```bash
uv run sp2yt ytm-login
```

6. Close the private window **without signing out**.

### 3. Export your Spotify library

```bash
uv run sp2yt export
```

This saves everything to `data/spotify_library.json`, which is also your permanent backup.

### 4. Find everything on YouTube Music

```bash
uv run sp2yt match
```

This takes about 1–2 seconds per song and is cached, so re-running it only searches new songs.

### 5. Check the doubtful ones

Open `data/review.csv` in Excel, Numbers or Google Sheets. For each row, write one of these in the
**override** column:

| Write | Meaning |
|---|---|
| `ok` | the suggested match is right (listen via the `yt_url` column) |
| a `music.youtube.com/watch?v=…` link | use this song instead |
| `skip` | leave the song out |

Save as CSV, then run:

```bash
uv run sp2yt review --apply
```

Tips: `sp2yt review --liked-only` lists only your liked songs. `sp2yt review --apply --accept-suggestions`
accepts all `review` rows you didn't touch.

### 6. Transfer

```bash
uv run sp2yt transfer --dry-run   # shows what would happen, changes nothing
uv run sp2yt transfer
```

This creates your playlists (private), likes your liked songs (oldest first, so YouTube Music shows
them newest first like Spotify), also keeps an ordered **"Spotify Liked Songs"** playlist, saves
albums and follows artists. Liking takes about 1 second per song.

### 7. Verify

```bash
uv run sp2yt verify
```

This writes `data/verification_report.md`. Then spot-check YouTube Music → **Library → Liked music**.

### 8. Cancel Spotify Premium (optional)

Only when you're happy with the result:

```bash
uv run sp2yt cancel-guide
```

In short: if you pay through Apple, Google Play or a carrier, cancel there. Otherwise go to
https://www.spotify.com/account/subscription/ → **Change plan** → **Cancel Premium**. Fixing songs
and re-running `transfer` still works afterwards, since only `export` needs Spotify.

---

## Followed playlists

Spotify won't give apps the songs of playlists made by other people (editorial ones like *Today's
Top Hits*, or a friend's). To include one:

1. In the Spotify **desktop** app, open it, click a song, press **Cmd/Ctrl + A**.
2. Right-click → **Add to playlist → New playlist**.
3. Remove the original from your library, then run `sp2yt export` and `sp2yt match` again.

Alternative: request your data at https://www.spotify.com/account/privacy/ (*Account data*), unzip
it and run `uv run sp2yt import-export ~/Downloads/my_spotify_data`.

## Troubleshooting

| Problem | Fix |
|---|---|
| `YouTube Music login is missing or expired` | Repeat [step 2](#2-log-in-to-youtube-music), then re-run the same command. It resumes. |
| Login keeps expiring after a few minutes | Use a **Firefox** private window and close it without signing out. Chrome ties logins to your device, so copies expire quickly. |
| `ytm-login` says the clipboard has no headers | You copied the *response* or only part of it. Copy the **request** headers of a `browse` POST request. |
| Spotify `403` | The app owner's Premium has lapsed, or you're using a different Spotify account than the one that created the app. |
| A playlist shows `incomplete source (not owned)` | It's someone else's playlist; see [Followed playlists](#followed-playlists), or ignore it. |
| Some liked songs are "missing from Liked music" | They matched a plain YouTube *video*, which lands in YouTube's "Liked videos" instead. The report lists them: give each an official song link in `review.csv`. |
| I deleted a playlist on YouTube Music | That's respected: later runs won't recreate it. |
| Want the full error | `SP2YT_DEBUG=1 uv run sp2yt <command>` |

## Privacy and security

Everything stays on your computer. See [SECURITY.md](SECURITY.md). The important part:
**`.secrets/browser.json` contains your YouTube login cookies. Treat it like a password and
delete `.secrets/` when you're finished.** `.secrets/` and `data/` are git-ignored.

## Command reference

| Command | What it does |
|---|---|
| `sp2yt` / `sp2yt status` | where you are and the next step |
| `sp2yt spotify-login [--client-id ID]` | Spotify login (PKCE, read-only scopes) |
| `sp2yt ytm-login [--file headers.txt]` | YouTube Music login from copied headers |
| `sp2yt export` | save your Spotify library |
| `sp2yt import-export DIR` | merge Spotify's privacy data download |
| `sp2yt match [--rematch] [--songs-only]` | find matches (cached) |
| `sp2yt review [--liked-only] [--all]` / `--apply [--accept-suggestions]` | review doubtful matches |
| `sp2yt transfer [--dry-run] [--only playlists,liked,albums,artists] [--no-liked-playlist]` | write to YouTube Music |
| `sp2yt verify` | compare and write the report |
| `sp2yt cancel-guide` | how to cancel Premium safely |

## How matching works

For each song the tool searches YouTube Music (`artist + title` among *songs*, then ISRC, then
with album, then *videos*) and scores every result from 0 to 1:

* **title** similarity (45%), with noise like `- 2011 Remaster` or `(feat. X)` removed
* **artists** (35%): the primary artist must be *credited*. "Made popular by X" in a title doesn't count.
* **duration** (20%): within 3 s is perfect; more than ~20 s apart is a strong penalty
* **album** (small bonus)
* penalties for a different version (live, remix, acoustic, karaoke, cover, sped-up, arrangement…),
  a different performer (e.g. another pianist for the same classical piece), or a video instead of a song

Results of 0.80 or more are transferred. Results from 0.62 to 0.80 go to `review.csv`. Anything
lower is reported as not found.

## Development

```bash
uv run pytest
```

The tests cover matching rules (including real false matches found while building this), resume
and idempotency, dedupe, ordering, playlist splitting, the review flow, header cleaning, CSV
formula escaping, and the Spotify login server.

## License

[MIT](LICENSE)
