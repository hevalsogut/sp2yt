from sp2yt import matching as m


def song(title, artists, dur, album=None, rtype="song", vid="abcdefghijk"):
    return {"title": title, "artists": [{"name": a} for a in artists], "duration_seconds": dur,
            "album": {"name": album} if album else None, "resultType": rtype, "videoId": vid}


T = {"title": "Bohemian Rhapsody - Remastered 2011", "artists": ["Queen"], "album": "A Night At The Opera",
     "duration_ms": 354_000, "isrc": "GBUM71029604", "explicit": False}


def test_base_title_strips_noise_keeps_versions():
    assert m.base_title("Bohemian Rhapsody - Remastered 2011") == "bohemian rhapsody"
    assert m.base_title("Song (feat. Someone)") == "song"
    assert m.base_title("Song (2009 Remaster)") == "song"
    assert "live" in m.base_title("Song (Live at Wembley)")
    assert "acoustic" in m.base_title("Song - Acoustic")


def test_exact_song_scores_high():
    assert m.score(T, song("Bohemian Rhapsody", ["Queen"], 355, "A Night at the Opera")) >= m.ACCEPT


def test_live_and_karaoke_versions_lose():
    good = song("Bohemian Rhapsody", ["Queen"], 355)
    live = song("Bohemian Rhapsody (Live Aid)", ["Queen"], 360)
    kara = song("Bohemian Rhapsody (Karaoke Version)", ["Sing King"], 354)
    best, _ = m.best_candidate(T, [kara, live, good])
    assert best is good
    assert m.score(T, kara) < m.REVIEW


def test_duration_mismatch_penalised():
    assert m.score(T, song("Bohemian Rhapsody", ["Queen"], 200)) < m.score(T, song("Bohemian Rhapsody", ["Queen"], 354))


def test_wrong_artist_rejected():
    assert m.score(T, song("Bohemian Rhapsody", ["Panic! At The Disco"], 360)) < m.ACCEPT


def test_song_preferred_over_video():
    s = song("Bohemian Rhapsody", ["Queen"], 355)
    v = song("Queen – Bohemian Rhapsody (Official Video Remastered)", ["Queen Official"], 359, rtype="video")
    assert m.best_candidate(T, [v, s])[0] is s


def test_video_artist_dash_title_form():
    t = {"title": "Obscure Song", "artists": ["Indie Band"], "duration_ms": 200_000}
    v = song("Indie Band - Obscure Song (Official Video)", ["Indie Band"], 203, rtype="video")
    assert m.score(t, v) >= m.REVIEW


def test_multiple_artists_and_unicode():
    t = {"title": "Despacito", "artists": ["Luis Fonsi", "Daddy Yankee"], "duration_ms": 229_000}
    c = song("Despacito (feat. Daddy Yankee)", ["Luis Fonsi", "Daddy Yankee"], 230)
    assert m.score(t, c) >= m.ACCEPT
    t2 = {"title": "Señorita", "artists": ["Shawn Mendes", "Camila Cabello"], "duration_ms": 191_000}
    assert m.score(t2, song("Senorita", ["Shawn Mendes & Camila Cabello"], 191)) >= m.ACCEPT


def test_no_video_id_is_zero():
    assert m.score(T, song("Bohemian Rhapsody", ["Queen"], 355, vid=None)) == 0


def test_queries_include_isrc_and_video_fallback():
    q = m.search_queries(T)
    assert q[0] == ("Queen Bohemian Rhapsody", "songs")
    assert ("GBUM71029604", "songs") in q and q[-1][1] == "videos"


def test_karaoke_made_popular_by_rejected():
    t = {"title": "Blinding Lights", "artists": ["The Weeknd"], "duration_ms": 200_040}
    k = song("Blinding Lights (made popular by The Weeknd) [vocal version]", ["Party Tyme"], 202)
    assert m.score(t, k) < m.REVIEW
    assert m.score(t, song("Blinding Lights", ["The Weeknd"], 201)) >= m.ACCEPT


def test_artist_dash_song_title_and_dotless_i():
    t = {"title": "Tarkan - Şımarık", "artists": ["Tarkan"], "duration_ms": 236_000}
    assert m.score(t, song("Sımarık", ["Tarkan"], 236)) >= m.ACCEPT
    assert m.score(t, song("TARKAN - Hepsi Senin Mi / Şıkıdım", ["Tarkan"], 236, rtype="video")) < m.REVIEW


def test_classical_wrong_performer_not_accepted():
    t = {"title": "Clair de Lune, L. 32", "artists": ["Claude Debussy", "Philippe Entremont"], "duration_ms": 305_000}
    assert m.score(t, song("Clair de lune, L. 32", ["Tristan Pfaff", "Claude Debussy"], 278)) < m.ACCEPT


def test_uploader_video_not_accepted():
    t = {"title": "Hotel California - Live On MTV, 1994", "artists": ["Eagles"], "duration_ms": 433_000}
    v = song("Hotel California (Live Unplugged) - Eagles | 1994 MTV Live", ["BG's Repair Station"], 428, rtype="video")
    assert m.score(t, v) < m.ACCEPT


def test_vevo_channel_counts_as_artist():
    t = {"title": "Obscure Song", "artists": ["Queen"], "duration_ms": 200_000}
    assert m.score(t, song("Queen - Obscure Song (Official Video)", ["QueenVEVO"], 201, rtype="video")) >= m.ACCEPT


def test_arrangement_rejected():
    t = {"title": "Clair de Lune, L. 32", "artists": ["Claude Debussy", "Philippe Entremont"], "duration_ms": 305_000}
    g = song("Clair de Lune, L. 32 (Solo Guitar)", ["Kevin Enstrom", "Claude Debussy"], 313)
    assert m.score(t, g) < m.ACCEPT
    t2 = {"title": "Yellow", "artists": ["Coldplay"], "duration_ms": 266_000}
    assert m.score(t2, song("Yellow (Lullaby Version)", ["Coldplay"], 266)) < m.ACCEPT


def test_other_performer_rejected():
    t = {"title": "Nocturne No. 2 in E-Flat Major, Op. 9 No. 2", "artists": ["Frédéric Chopin", "Daniel Barenboim"],
         "album": "Chopin: Nocturnes", "duration_ms": 273_666}
    assert m.score(t, song(t["title"], ["YUNDI", "Frédéric Chopin"], 268, "Chopin: Nocturnes")) < m.ACCEPT
    assert m.score(t, song(t["title"], ["Daniel Barenboim", "Frédéric Chopin"], 274)) >= m.ACCEPT


def test_missing_featured_artist_still_ok():
    t = {"title": "Shake That", "artists": ["Eminem", "Nate Dogg"], "duration_ms": 274_000}
    assert m.score(t, song("Shake That", ["Eminem"], 275)) >= m.ACCEPT


def test_album_name_does_not_create_version_tag():
    t = {"title": "September", "artists": ["Earth, Wind & Fire"], "album": "September (sped up + slowed)",
         "duration_ms": 216_022}
    assert m.score(t, song("September", ["Earth, Wind & Fire"], 216, "The Best Of Earth, Wind & Fire Vol. 1")) >= m.ACCEPT
