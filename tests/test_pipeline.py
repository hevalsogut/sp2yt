import json

import pytest

from sp2yt import paths, pipeline, spotify, spotify_export


@pytest.fixture(autouse=True)
def tmp_paths(tmp_path, monkeypatch):
    for name in ("MATCHES", "STATE", "REVIEW_CSV", "REPORT", "LIBRARY"):
        monkeypatch.setattr(paths, name, tmp_path / getattr(paths, name).name)
    monkeypatch.setattr(paths, "DATA", tmp_path)
    return tmp_path


class FakeYT:
    """Records writes; behaves like ytmusicapi for the calls pipeline uses."""

    def __init__(self):
        self.playlists, self.liked, self.albums, self.subs, self.creates = {}, [], [], [], 0

    def call(self, fn, *a, write=False, **k):
        return fn(*a, **k)

    def create_playlist(self, title, desc, privacy):
        self.creates += 1
        pid = f"PL{self.creates}"
        self.playlists[pid] = []
        return pid

    def add_playlist_items(self, pid, vids, duplicates=False):
        assert len(vids) == len(set(vids)), "must not send duplicates"
        self.playlists[pid] += vids
        return {"status": "STATUS_SUCCEEDED"}

    def get_playlist(self, pid, limit=None):
        return {"tracks": [{"videoId": v} for v in self.playlists[pid]]}

    def rate_song(self, v, rating):
        self.liked.append(v)

    def get_liked_songs(self, limit=None):
        return {"tracks": [{"videoId": v} for v in self.liked]}

    def rate_playlist(self, pid, rating):
        self.albums.append(pid)

    def get_artist(self, bid):
        return {"channelId": "UCreal"}

    def subscribe_artist(self, cid):
        self.subs.append(cid)


def lib_and_matches():
    tracks = {f"t{i}": {"key": f"t{i}", "title": f"S{i}", "artists": ["A"], "album": None,
                        "duration_ms": 1000} for i in range(5)}
    lib = {"tracks": tracks,
           "liked": [{"key": "t0"}, {"key": "t1"}, {"key": "t4"}],   # newest first
           "playlists": [{"id": "p1", "name": "Mix", "description": "", "items": ["t0", "t1", "t2", "t1", "t3"],
                          "complete": True, "total": 5}],
           "albums": [{"id": "al1", "name": "Alb", "artists": ["A"]}],
           "artists": [{"id": "ar1", "name": "A"}]}
    matches = {"tracks": {"t0": {"status": "matched", "videoId": "v0"}, "t1": {"status": "matched", "videoId": "v1"},
                          "t2": {"status": "unmatched", "videoId": None}, "t3": {"status": "matched", "videoId": "v3"},
                          "t4": {"status": "matched", "videoId": "v4"}},
               "albums": {"al1": {"playlistId": "OLAK1"}}, "artists": {"ar1": {"browseId": "UCsearch"}}}
    return lib, matches


ALL = {"playlists", "liked", "albums", "artists"}


def test_transfer_dedupes_orders_and_is_idempotent():
    lib, matches = lib_and_matches()
    yt = FakeYT()
    pipeline.transfer(yt, lib, matches, what=ALL, dry=False, liked_playlist=True, log=lambda *a: None)
    assert yt.playlists["PL1"] == ["v0", "v1", "v3"]          # unmatched skipped, duplicate removed
    assert yt.liked == ["v4", "v1", "v0"]                      # oldest liked first
    assert yt.playlists["PL2"] == ["v0", "v1", "v4"]           # liked playlist keeps Spotify order
    assert yt.albums == ["OLAK1"] and yt.subs == ["UCreal"]

    # Second run (resume) must not create or add anything new.
    pipeline.transfer(yt, lib, matches, what=ALL, dry=False, liked_playlist=True, log=lambda *a: None)
    assert yt.creates == 2 and yt.playlists["PL1"] == ["v0", "v1", "v3"]
    assert yt.liked == ["v4", "v1", "v0"] and len(yt.albums) == 1 and len(yt.subs) == 1

    assert pipeline.verify(yt, lib, matches, log=lambda *a: None) is True


def test_resume_adds_only_missing():
    lib, matches = lib_and_matches()
    yt = FakeYT()
    pipeline.transfer(yt, lib, matches, what={"playlists"}, dry=False, liked_playlist=False, log=lambda *a: None)
    yt.playlists["PL1"].remove("v3")   # simulate interrupted add
    pipeline.transfer(yt, lib, matches, what={"playlists"}, dry=False, liked_playlist=False, log=lambda *a: None)
    assert sorted(yt.playlists["PL1"]) == ["v0", "v1", "v3"]


def test_verify_detects_missing():
    lib, matches = lib_and_matches()
    yt = FakeYT()
    pipeline.transfer(yt, lib, matches, what=ALL, dry=False, liked_playlist=False, log=lambda *a: None)
    yt.liked.remove("v1")
    assert pipeline.verify(yt, lib, matches, log=lambda *a: None) is False


def test_dry_run_writes_nothing():
    lib, matches = lib_and_matches()
    yt = FakeYT()
    pipeline.transfer(yt, lib, matches, what=ALL, dry=True, liked_playlist=True, log=lambda *a: None)
    assert yt.creates == 0 and not yt.liked and not yt.albums and not yt.subs


def test_large_playlist_split(monkeypatch):
    monkeypatch.setattr(pipeline, "YT_PLAYLIST_MAX", 2)
    lib, matches = lib_and_matches()
    yt = FakeYT()
    pipeline.transfer(yt, lib, matches, what={"playlists"}, dry=False, liked_playlist=False, log=lambda *a: None)
    assert yt.playlists == {"PL1": ["v0", "v1"], "PL2": ["v3"]}


def test_review_roundtrip(tmp_path):
    lib, matches = lib_and_matches()
    matches["tracks"]["t2"]["candidate"] = {"videoId": "cand2", "label": "x"}
    matches["tracks"]["t3"] = {"status": "review", "videoId": "v3"}
    pipeline.write_review(lib, matches)
    text = paths.REVIEW_CSV.read_text()
    rows = text.splitlines()
    assert len(rows) == 3  # header + t2 (unmatched) + t3 (review)
    edited = text.splitlines()
    out = [edited[0]]
    for r in edited[1:]:
        out.append(r + ("ok" if r.startswith("t2") else "https://music.youtube.com/watch?v=ABCDEFGHIJK"))
    paths.REVIEW_CSV.write_text("\n".join(out) + "\n")
    applied, _ = pipeline.apply_review(matches)
    assert applied == 2
    assert matches["tracks"]["t2"]["videoId"] == "cand2"
    assert matches["tracks"]["t3"]["videoId"] == "ABCDEFGHIJK"


def test_spotify_track_record_and_new_item_field():
    t = {"type": "track", "id": "x1", "name": "Song", "artists": [{"name": "A"}], "album": {"name": "Al"},
         "duration_ms": 1000, "external_ids": {"isrc": "US123"}}
    assert spotify._entry_track({"item": t}) is t           # post-Feb-2026 playlist shape
    assert spotify._entry_track({"track": t}) is t          # saved-tracks shape
    r = spotify.track_record(t)
    assert r["key"] == "x1" and r["isrc"] == "US123"
    assert spotify.track_record({"type": "episode", "name": "Pod"}) is None


def test_data_export_fills_incomplete_playlist(tmp_path):
    folder = tmp_path / "export"
    folder.mkdir()
    (folder / "Playlist1.json").write_text(json.dumps({"playlists": [{"name": "Top Hits", "items": [
        {"track": {"trackName": "Song", "artistName": "A", "albumName": "Al", "trackUri": "spotify:track:abc"}},
        {"episode": {"episodeName": "pod"}, "track": None}]}]}))
    lib = {"tracks": {}, "liked": [], "albums": [], "artists": [],
           "playlists": [{"id": "p", "name": "Top Hits", "items": [], "complete": False}]}
    spotify_export.merge_into_library(lib, spotify_export.load_export(folder), log=lambda *a: None)
    assert lib["playlists"][0]["items"] == ["abc"] and lib["playlists"][0]["complete"]


def test_review_matches_not_transferred_until_accepted():
    lib, matches = lib_and_matches()
    matches["tracks"]["t3"] = {"status": "review", "videoId": "v3", "candidate": {"videoId": "v3", "label": "x"}}
    assert "v3" not in pipeline.resolved(matches, ["t3"])
    pipeline.write_review(lib, matches)
    pipeline.apply_review(matches, accept_suggestions=True)
    assert pipeline.resolved(matches, ["t3"]) == ["v3"]
    assert matches["tracks"]["t2"]["status"] == "unmatched"   # unmatched never auto-accepted


def test_spotify_export_with_fake_api():
    T = lambda i: {"type": "track", "id": f"id{i}", "name": f"Song {i}", "artists": [{"name": "A"}],
                   "album": {"name": "Al"}, "duration_ms": 1000}
    pages = {
        "/me": {"id": "me"},
        "/me/tracks": {"items": [{"track": T(1), "added_at": "2024"}], "next": "NEXT_LIKED"},
        "NEXT_LIKED": {"items": [{"track": T(2), "added_at": "2023"}], "next": None},
        "/me/playlists": {"items": [
            {"id": "own", "name": "Mine", "owner": {"id": "me"}, "items": {"total": 2}},
            {"id": "ext", "name": "Top 50", "owner": {"id": "spotify"}, "items": {"total": 50}}], "next": None},
        "/playlists/own/items": {"items": [{"item": T(1)}, {"item": {"type": "episode", "name": "Pod"}}], "next": None},
        "/playlists/ext/items": None,  # 403 for non-owned
        "/me/albums": {"items": [{"album": {"id": "al", "name": "Al", "artists": [{"name": "A"}], "release_date": "2020-01-01"}}], "next": None},
        "/me/following": {"artists": {"items": [{"id": "a1", "name": "A"}], "next": "NEXT_ART"}},
        "NEXT_ART": {"artists": {"items": [{"id": "a2", "name": "B"}], "next": None}},
    }

    class FakeSp(spotify.Spotify):
        def __init__(self): pass
        def get(self, url, params=None, *, allow_403=False):
            return pages[url]

    lib = spotify.export_library(FakeSp(), log=lambda *a: None)
    assert [e["key"] for e in lib["liked"]] == ["id1", "id2"]
    own, ext = lib["playlists"]
    assert own["items"] == ["id1"] and own["skipped"][0]["reason"] == "episode" and own["complete"]
    assert ext["items"] == [] and not ext["complete"]
    assert [a["name"] for a in lib["artists"]] == ["A", "B"]
    assert lib["albums"][0]["year"] == "2020"


def test_playlist_deleted_by_user_is_not_recreated():
    lib, matches = lib_and_matches()
    yt = FakeYT()
    pipeline.transfer(yt, lib, matches, what={"playlists"}, dry=False, liked_playlist=False, log=lambda *a: None)
    del yt.playlists["PL1"]                      # user deletes it on YouTube Music
    real_get = yt.get_playlist
    yt.get_playlist = lambda pid, limit=None: real_get(pid) if pid in yt.playlists else (_ for _ in ()).throw(KeyError("contents"))
    pipeline.transfer(yt, lib, matches, what={"playlists"}, dry=False, liked_playlist=False, log=lambda *a: None)
    assert yt.creates == 1 and "PL1" not in yt.playlists
