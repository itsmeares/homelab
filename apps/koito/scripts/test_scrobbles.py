import importlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(__file__))
import scrobbles as s  # noqa: E402

T0 = 1_700_000_000


class MergeTest(unittest.TestCase):
    def test_cross_source_copy_dropped_same_source_repeat_kept(self):
        recs = [
            s.rec("lb", T0, "Hayko Cepkin", "AHVAL"),
            s.rec("lb", T0 + 230, "Hayko Cepkin", "AHVAL"),            # real replay, same source
            s.rec("apple", T0 + 40, "", "Ahval"),                       # Cider copy, no artist
            s.rec("apple", T0 + 270, "", "AHVAL"),                      # copy of the replay
            s.rec("apple", T0 + 5000, "", "AHVAL"),                     # iPhone play Last.fm missed
            s.rec("spotify", T0 + 100, "ハイコ", "AHVAL"),               # same play, artist spelled another way
            s.rec("spotify", T0 + 9000, "Other Band", "AHVAL"),         # no copy nearby
        ]
        acc, dropped = s.merge(recs, 300)
        self.assertEqual([r["src"] for r in acc], ["lb", "lb", "spotify", "apple"])
        self.assertEqual(dropped, {"apple": 2, "spotify": 1})
        self.assertEqual(acc[-1]["ts"], T0 + 5000)

    def test_same_artist_wins_over_closer_other_artist(self):
        recs = [s.rec("lb", T0, "Drake", "Intro"), s.rec("lb", T0 + 120, "Muse", "Intro"),
                s.rec("spotify", T0 + 10, "Muse", "Intro"), s.rec("spotify", T0 + 20, "Drake", "Intro")]
        acc, dropped = s.merge(recs, 300)
        self.assertEqual(len(acc), 2)
        self.assertEqual({r["src"] for r in acc}, {"lb"})

    def test_statsfm_play_needs_free_time(self):
        recs = [s.rec("koito", T0, "A", "One", dur_ms=300000), s.rec("koito", T0 + 300, "A", "Two", dur_ms=200000),
                s.rec("koito", T0 + 1000, "A", "Three", dur_ms=200000),
                s.rec("statsfm", T0 + 40, "B", "Ghost", dur_ms=230000),   # "One" was playing
                s.rec("statsfm", T0 + 540, "B", "Missed", dur_ms=230000),  # nothing was playing
                s.rec("statsfm", T0 + 541, "B", "Extra", dur_ms=480000)]  # "Missed" took that gap
        acc, dropped = s.merge(recs, 300)
        self.assertEqual([r["title"] for r in acc], ["One", "Two", "Three", "Missed"])
        self.assertEqual(dropped, {"statsfm no free time": 2})

    def test_title_variants_match(self):
        self.assertEqual(s.title_key("GELİN OLMUŞ (Bonus - Akustik)"), s.title_key("Gelin Olmuş"))
        self.assertEqual(s.title_key("Song - Remastered 2011"), s.title_key("song"))
        self.assertTrue(s.same_artist(s.artist_key("Hayko Cepkin & An Epic Symphony"), s.artist_key("Hayko Cepkin")))

    def test_wrong_listenbrainz_match_dropped(self):
        good = {"artist_name": "Hayko Cepkin", "track_name": "YOL GÖZÜMÜ DAĞLIYOR (Hayko Cepkin & An Epic Symphony)",
                "mbid_mapping": {"recording_name": "Yol Gözümü Dağlıyor", "artists": [{"artist_credit_name": "Hayko Cepkin"}]}}
        bad = {"artist_name": "Future", "track_name": "Like That",
               "mbid_mapping": {"recording_name": "Like", "artists": [{"artist_credit_name": "Future 3"}]}}
        self.assertIn("mbid_mapping", s.trusted_mapping(good))
        self.assertNotIn("mbid_mapping", s.trusted_mapping(bad))

    def test_skip_rule(self):
        self.assertFalse(s.counts_as_play(20000, 200000))
        self.assertFalse(s.counts_as_play(60000, 200000))   # under half
        self.assertTrue(s.counts_as_play(100000, 200000))
        self.assertTrue(s.counts_as_play(240000, 900000))   # 4 minutes of a long track
        self.assertTrue(s.counts_as_play(None, None))


class ReaderTest(unittest.TestCase):
    def test_apple_nested_zip_and_daily_artist(self):
        activity = ("Song Name,Album Name,Event Start Timestamp,Play Duration Milliseconds,"
                    "Media Duration In Milliseconds,Media Type\n"
                    "AHVAL,SIZI,2026-01-01T10:00:00Z,200000,220000,AUDIO\n"
                    "Skipped,X,2026-01-01T10:05:00Z,3000,200000,AUDIO\n"
                    "Clip,X,2026-01-01T10:06:00Z,200000,200000,VIDEO\n")
        daily = "Date Played,Track Description,Play Count\n20260101,Hayko Cepkin - AHVAL,1\n"
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as z:
            z.writestr("Apple Music Activity/Apple Music Play Activity.csv", activity)
            z.writestr("Apple Music Activity/Apple Music - Play History Daily Tracks.csv", daily)
        with tempfile.TemporaryDirectory() as d:
            outer = os.path.join(d, "privacy.zip")
            with zipfile.ZipFile(outer, "w") as z:
                z.writestr("Apple_Media_Services.zip", inner.getvalue())
            recs = s.read_apple(outer)
        self.assertEqual(len(recs), 1)
        self.assertEqual((recs[0]["artist"], recs[0]["ts"]), ("Hayko Cepkin", 1767261600))

    def test_apple_pieces_joined_and_repeats_dropped(self):
        def row(start, a, b, why="", length=200000):
            return {"Event Type": "PLAY_END", "Song Name": "Song", "Event Start Timestamp": f"2026-01-01T{start}Z",
                    "Start Position In Milliseconds": a, "End Position In Milliseconds": b,
                    "Play Duration Milliseconds": b - a, "Media Duration In Milliseconds": length, "End Reason Type": why}
        rows = [row("10:00:00", 0, 60000, "PLAYBACK_MANUALLY_PAUSED"), row("10:00:03", 0, 60000),  # sent twice
                row("10:30:00", 60000, 90000, "SCRUB_BEGIN"), row("10:30:31", 150000, 200000),     # resumed, then seeked
                row("10:31:21", 0, 200000),                                                         # real replay
                {**row("11:00:00", 0, 0), "Event Type": "PLAY_START"}]
        plays = s.apple_plays(rows)
        self.assertEqual([(p["ts"], p["played_ms"]) for p in plays], [(1767261600, 140000), (1767263481, 200000)])

    def test_spotify_start_time_and_podcasts(self):
        rows = [{"ts": "2026-01-01T10:03:20Z", "ms_played": 200000, "master_metadata_track_name": "A",
                 "master_metadata_album_artist_name": "B", "master_metadata_album_album_name": "C"},
                {"ts": "2026-01-01T11:00:00Z", "ms_played": 900000, "master_metadata_track_name": None,
                 "master_metadata_album_artist_name": None, "episode_name": "pod"}]
        rows.append(dict(rows[0]))  # Spotify repeats some rows
        rows.append({**rows[0], "ts": "2026-01-01T10:03:40Z"})  # overlaps the first play
        rows.append({**rows[0], "ts": "2026-01-01T10:06:40Z"})  # real replay right after
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "Streaming_History_Audio_2026.json"), "w") as f:
                json.dump(rows, f)
            recs = s.read_spotify(d)
        self.assertEqual([r["ts"] for r in recs], [1767261600, 1767261800])

    def test_spotify_half_song_rule_uses_known_length(self):
        known = [s.rec("koito", T0, "Muse", "Space Dementia", dur_ms=380000)]
        rows = [s.rec("spotify", T0 + 9000, "Muse", "Space Dementia", played_ms=90000),   # under half
                s.rec("spotify", T0 + 9900, "Muse", "Space Dementia", played_ms=250000),  # 4 minutes is enough
                s.rec("spotify", T0 + 9999, "Unknown", "Song", played_ms=40000),          # no length, kept
                {**s.rec("spotify", T0 + 9999, "Muse", "Space Dementia", played_ms=95000), "finished": True}]
        kept = s.apply_skip_rule(rows, known)
        self.assertEqual([r["played_ms"] for r in kept], [250000, 40000, 95000])
        self.assertEqual(kept[0]["dur_ms"], 380000)

    def test_spotify_lengths_from_finished_plays(self):
        def row(i, ms, end="trackdone", start="trackdone", title="A"):
            return {"ts": f"2026-01-01T10:{i:02}:00Z", "ms_played": ms, "reason_start": start, "reason_end": end,
                    "master_metadata_track_name": title, "master_metadata_album_artist_name": "B"}
        rows = [row(1, 200000), row(2, 200400), row(3, 400000), row(4, 50000, end="fwdbtn"),
                row(5, 90000, start="appload"), row(6, 260000, title="A - Slowed")]
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "Streaming_History_Audio_2026.json"), "w") as f:
                json.dump(rows, f)
            self.assertEqual(s.spotify_lengths(d), {"b\ta": (200000, 2), "b\ta - slowed": (260000, 1)})

    def test_youtube_takeout_page(self):
        def cell(product, when, title="Song", channel="Artist - Topic", v="abc"):
            ch = f'<a href="https://www.youtube.com/channel/x">{channel}</a><br>' if channel else ""
            return (f'<div class="outer-cell"><p class="mdl-typography--title">{product}<br></p><div>'
                    f'<a href="https://music.youtube.com/watch?v={v}">{title}</a>\xa0adlı videoyu izlediniz<br>{ch}{when}<br></div></div>')
        page = "".join([
            cell("YouTube", "24 Ara 2026 03:03:15 GMT"),                              # a normal video
            cell("YouTube Music", "13 Tem 2023 16:03:20 GMT", "B &amp; C"),
            cell("YouTube Music", "13 Tem 2023 16:00:00 GMT"),
            cell("YouTube Music", "13 Tem 2023 16:00:00 GMT"),                        # same row twice
            cell("YouTube Music", "Jul 13, 2023, 3:00:00 PM GMT", "DVRST - Close Eyes (slowed) (Official Video)", "Some Uploader"),
            cell("YouTube Music", "13 Tem 2023 17:00:00 GMT", "https://music.youtube.com/watch?v=x", ""),  # deleted video
        ])
        with tempfile.TemporaryDirectory() as d:
            with zipfile.ZipFile(os.path.join(d, "takeout.zip"), "w") as z:
                z.writestr("Takeout/YouTube/history/watch-history.html", page)
            rows = s.read_youtube(d)
        self.assertEqual([(r["ts"], r["artist"], r["title"], r["played_ms"]) for r in rows], [
            (1689260400, "DVRST", "Close Eyes (slowed)", 3600000),
            (1689264000, "Artist", "Song", 200000),
            (1689264200, "Artist", "B & C", 3400000)])

    def test_youtube_names(self):
        self.assertEqual(s.youtube_name("Flawlëss", "Yeat - Topic"), ("Yeat", "Flawlëss"))
        self.assertEqual(s.youtube_name("Cult classic", "Release - Topic"), ("", "Cult classic"))
        self.assertEqual(s.youtube_name("Danza (Official Video)", "DonOmarVEVO"), ("DonOmar", "Danza"))
        self.assertEqual(s.youtube_name("Lil Mouse- 100 Bars", "x"), ("Lil Mouse", "100 Bars"))
        self.assertEqual(s.youtube_name("X-Perience live", "Chan"), ("Chan", "X-Perience live"))
        self.assertEqual(s.youtube_name('"You will lose" - PRINCE', "Chan"), ("Chan", '"You will lose" - PRINCE'))

    def test_gap_lengths_need_two_equal_gaps(self):
        r = lambda t, ms: s.rec("youtube", T0, "A", t, played_ms=ms)
        self.assertEqual(s.gap_lengths([r("x", 180000), r("x", 181000), r("x", 900000), r("y", 200000), r("z", 9000), r("z", 9000)]),
                         {s.song_key("A", "x"): 180000})

    def test_censored_titles_match(self):
        self.assertTrue(s.same_title("I'M DAT N***A", "I'M DAT NIGGA"))
        self.assertTrue(s.same_title("P***y & Millions (feat. Travis Scott)", "Pussy & Millions"))
        self.assertFalse(s.same_title("P***y & Millions", "God's Plan"))

    def test_deezer_keeps_versions_apart(self):
        hits = {"data": [{"title": "A (Slowed)", "duration": 300, "artist": {"name": "B"}},
                         {"title": "A (feat. C)", "duration": 201, "artist": {"name": "B"}},
                         {"title": "A", "duration": 200, "artist": {"name": "B"}}]}
        real_json, real_sleep = s.http_json, s.time.sleep
        s.http_json, s.time.sleep = lambda *a, **k: hits, lambda _: None
        try:
            self.assertEqual([s.deezer_length("B", t) for t in ("A", "A - Slowed", "A - Remix")], [200000, 300000, 0])
        finally:
            s.http_json, s.time.sleep = real_json, real_sleep

    def test_statsfm_same_minute_bursts_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sf.jsonl")
            with open(p, "w") as f:
                for i, end in enumerate(["2026-12-18T10:47:05Z"] * 3 + ["2026-12-18T11:00:00Z", "2026-12-18T11:04:00Z"]):
                    f.write(json.dumps({"endTime": end, "playedMs": 200000, "title": f"T{i}",
                                        "artist": "A", "durationMs": 200000}) + "\n")
            self.assertEqual([r["title"] for r in s.read_statsfm_jsonl(p)], ["T3", "T4"])

    def test_merge_writes_koito_zip_without_koito_rows(self):
        with tempfile.TemporaryDirectory() as d:
            koito = os.path.join(d, "koito.json")
            with open(koito, "w") as f:
                json.dump({"listens": [{"listened_at": "2026-01-01T10:00:00Z",
                                        "track": {"duration": 220, "aliases": [{"alias": "AHVAL", "is_primary": True}]},
                                        "album": {"aliases": [{"alias": "SIZI", "is_primary": True}]},
                                        "artists": [{"is_primary": False, "aliases": [{"alias": "Hayko Cepkin", "is_primary": True}]}]}]}, f)
            self.assertEqual(s.read_koito_export(koito)[0]["artist"], "Hayko Cepkin")  # imports flag no primary artist
            sf = os.path.join(d, "sf.jsonl")
            with open(sf, "w") as f:
                for end in ("2026-01-01T10:01:00Z", "2026-01-02T10:00:00Z"):
                    f.write(json.dumps({"endTime": end, "playedMs": 220000, "title": "AHVAL",
                                        "artist": "Hayko Cepkin", "album": "SIZI", "durationMs": 220000}) + "\n")
            out_zip, out_lb = os.path.join(d, "listenbrainz_x.zip"), os.path.join(d, "lb.jsonl")
            sys.argv = ["x", "merge", "--koito", koito, "--statsfm", sf, "--out-zip", out_zip, "--out-lb", out_lb]
            s.main()
            with zipfile.ZipFile(out_zip) as z:
                lines = z.read("listens/merged.jsonl").decode().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])["listened_at"], 1767348000)
            with open(out_lb) as f:
                self.assertEqual(len(f.read().splitlines()), 1)


class HttpTest(unittest.TestCase):
    def test_non_json_200_is_retried(self):
        class Resp(io.BytesIO):
            headers = {}
            def __enter__(self): return self
            def __exit__(self, *a): pass
        bodies = iter([b"<html>busy</html>", b'{"ok": 1}'])
        real_open, real_sleep = s.urllib.request.urlopen, s.time.sleep
        s.urllib.request.urlopen = lambda *a, **k: Resp(next(bodies))
        s.time.sleep = lambda _: None
        try:
            self.assertEqual(s.http_json("http://x"), {"ok": 1})
        finally:
            s.urllib.request.urlopen, s.time.sleep = real_open, real_sleep


class WatchTest(unittest.TestCase):
    def test_tunetrail_trouble_does_not_raise_or_hide_an_alert(self):
        for name in ("MULTI_SCROBBLER_URL", "SIGNAL_NUMBER", "KOITO_USERNAME"):
            os.environ.setdefault(name, "x")
        health = importlib.import_module("scrobble-ops").recording_health
        viewer, koito = "Client listenbrainz - TuneTrail is not ready.", "Client koito - Koito is not ready."
        self.assertEqual(health(200, []), (200, []))
        self.assertEqual(health(500, [viewer]), (200, []))
        self.assertEqual(health(500, [viewer, koito]), (500, [koito]))
        self.assertEqual(health(500, []), (500, []))


if __name__ == "__main__":
    unittest.main()
