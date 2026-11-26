# Security

## What this tool stores, and where

Everything stays on your computer. Nothing is sent anywhere except to Spotify and YouTube.

| File | Contains | Sensitivity |
|---|---|---|
| `.secrets/browser.json` | your YouTube Music **login cookies** | **like a password**: anyone with it can act as your Google account on YouTube |
| `.secrets/spotify_token.json` | Spotify access + refresh token (read-only scopes) | private |
| `data/` | your exported library, matches, progress, reports | personal |

* `.secrets/` is created with permissions `700` and its files `600`. Both folders are in `.gitignore`.
* Spotify login uses Authorization Code + **PKCE** (no client secret). The callback server listens
  on `127.0.0.1` only, verifies the random `state`, and ignores every other request.
* Spotify scopes are read-only: `user-library-read playlist-read-private playlist-read-collaborative user-follow-read`.
* All YouTube Music playlists this tool creates are **private**.
* `review.csv` cells that could be read as spreadsheet formulas (song titles starting with `=`, `+`,
  `-` or `@`) are escaped.

**When you're done migrating:** delete `.secrets/` and sign out of that YouTube session
(Google Account → Security → Your devices) to invalidate the copied cookies.

## Reporting a vulnerability

Please open a private security advisory on GitHub (*Security → Report a vulnerability*) instead of
a public issue.
