import csv

from sp2yt import paths, pipeline, ytm


def test_review_csv_neutralises_formulas(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "REVIEW_CSV", tmp_path / "review.csv")
    monkeypatch.setattr(paths, "DATA", tmp_path)
    lib = {"tracks": {"k": {"title": '=HYPERLINK("http://evil","x")', "artists": ["+cmd"], "album": "@SUM(A1)",
                            "duration_ms": 1000}},
           "liked": [{"key": "k"}], "playlists": []}
    matches = {"tracks": {"k": {"status": "unmatched", "score": 0.1, "candidate": {"label": "-2+3", "videoId": None}}}}
    pipeline.write_review(lib, matches)
    row = next(csv.DictReader(open(paths.REVIEW_CSV, encoding="utf-8")))
    for col in ("spotify_title", "spotify_artist", "spotify_album", "yt_match"):
        assert row[col].startswith("'"), col
    assert row["key"] == "k"


def test_override_with_apostrophe_prefix_still_applies(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "REVIEW_CSV", tmp_path / "review.csv")
    monkeypatch.setattr(paths, "MATCHES", tmp_path / "m.json")
    paths.REVIEW_CSV.write_text("key,override\nk,'https://music.youtube.com/watch?v=ABCDEFGHIJK\n")
    m = {"tracks": {"k": {"status": "unmatched"}}}
    assert pipeline.apply_review(m) == (1, 0)
    assert m["tracks"]["k"]["videoId"] == "ABCDEFGHIJK"


def test_clean_headers_drops_breaking_headers():
    h = {":authority": "music.youtube.com", "/youtubei/v1/browse?x": "", "music.youtube.com": "",
         "accept-encoding": "gzip, br, zstd", "content-encoding": "gzip", "priority": "u=1",
         "cookie": "SAPISID=x", "authorization": "SAPISIDHASH y", "x-goog-authuser": "0"}
    assert ytm.clean_headers(h) == {"cookie": "SAPISID=x", "authorization": "SAPISIDHASH y", "x-goog-authuser": "0"}


def test_only_transient_errors_are_retried():
    import requests
    assert ytm._transient(requests.ConnectionError())
    assert ytm._transient(Exception("Server returned HTTP 503: Service Unavailable"))
    assert ytm._transient(Exception("HTTP 429 Too Many Requests"))
    assert not ytm._transient(KeyError("contents"))
    assert not ytm._transient(Exception("Server returned HTTP 400: Bad Request"))


def test_auth_error_becomes_clear_message():
    t = ytm.Throttled(None, read_delay=0, write_delay=0)

    def boom():
        raise Exception("Server returned HTTP 401: Unauthorized. You must be signed in")
    try:
        t.call(boom)
    except ytm.AuthExpired as e:
        assert "expired" in str(e) and "sp2yt ytm-login" in str(e)
    else:
        raise AssertionError("expected AuthExpired")


def test_ytm_login_rejects_non_header_clipboard():
    try:
        ytm.login_from_headers("just some random text")
    except SystemExit as e:
        assert "request headers" in str(e)
    else:
        raise AssertionError


def test_spotify_login_survives_stray_requests_and_checks_state(tmp_path, monkeypatch):
    import threading
    import urllib.parse
    import urllib.request

    from sp2yt import spotify
    monkeypatch.setattr(paths, "SPOTIFY_TOKEN", tmp_path / "tok.json")
    monkeypatch.setattr(paths, "SECRETS", tmp_path)
    redirect = "http://127.0.0.1:18765/callback"

    def fake_browser(url):
        state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]

        def hit():
            for u in ("http://127.0.0.1:18765/favicon.ico",
                      "http://127.0.0.1:18765/callback?code=ATTACKER&state=WRONG"):
                try:
                    urllib.request.urlopen(u, timeout=5)
                except Exception:
                    pass
            urllib.request.urlopen(f"{redirect}?code=GOOD&state={state}", timeout=5)
        threading.Thread(target=hit, daemon=True).start()

    class Resp:
        status_code = 200
        def json(self):
            return {"access_token": "a", "refresh_token": "r", "expires_in": 3600}

    posted = {}
    monkeypatch.setattr(spotify.webbrowser, "open", fake_browser)
    monkeypatch.setattr(spotify.requests, "post", lambda url, data, timeout: posted.update(data) or Resp())
    tok = spotify.login("abc123", redirect)
    assert tok["access_token"] == "a"
    # PKCE: verifier sent, no client secret anywhere
    assert posted["code_verifier"] and "client_secret" not in posted
    assert posted["code"] == "GOOD"   # the forged callback with a wrong state was ignored


def test_spotify_login_rejects_localhost():
    from sp2yt import spotify
    try:
        spotify.login("abc", "http://localhost:8888/callback")
    except spotify.SpotifyError as e:
        assert "127.0.0.1" in str(e)
    else:
        raise AssertionError
