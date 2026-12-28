#!/usr/bin/env python3
"""Fetch, merge and dedupe listening history for Koito and ListenBrainz.

Sources, highest priority first: koito (already stored), lb (Last.fm history via
ListenBrainz), spotify (extended streaming history), apple (privacy export),
youtube (Google Takeout), statsfm. A listen from a lower source is dropped when a higher source already
has the same song within --window seconds.
"""
import argparse
import csv
import glob
import html
import http.client
import io
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from bisect import bisect_left, insort
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

UA = "scrobble-merge/1.0"
PRIORITY = ["koito", "lb", "spotify", "apple", "youtube", "statsfm"]


def http_json(url, data=None, headers=None, method=None, tries=5):
    h = {"User-Agent": UA, **(headers or {})}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    for i in range(tries):
        req = urllib.request.Request(url, data=body, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                if r.headers.get("X-RateLimit-Remaining") == "0":
                    time.sleep(int(r.headers.get("X-RateLimit-Reset-In", "5")) + 1)
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                time.sleep(int(e.headers.get("X-RateLimit-Reset-In") or 2 ** i * 5))
                continue
            raise RuntimeError(f"{e.code} {url}: {e.read()[:300]!r}") from e
        # A 200 with a cut-off or non-JSON body happens on ListenBrainz; resending is safe, both sides dedupe.
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, ValueError):
            time.sleep(2 ** i * 5)
    raise RuntimeError(f"gave up on {url}")


# ---------- name matching ----------

def fold(s):
    s = unicodedata.normalize("NFKD", (s or "").casefold().replace("ı", "i"))
    return "".join(c for c in s if not unicodedata.combining(c))


def title_key(s):
    s = fold(s)
    s = re.sub(r"[\(\[].*?[\)\]]", " ", s)          # (feat. x), [Remastered]
    s = re.sub(r"\s+-\s+.*$", " ", s)               # " - Remastered 2011"
    return re.sub(r"[^0-9a-z\u0400-\u04ff\u0600-\u06ff\u3040-\u9fff]+", "", s) or fold(s)


def artist_key(s):
    s = fold(s)
    s = re.split(r"\s*(?:,|&| feat\.? | ft\.? | x | and )\s*", s)[0]
    return re.sub(r"[^0-9a-z\u0400-\u04ff\u0600-\u06ff\u3040-\u9fff]+", "", s)


def song_key(artist, title):
    """Exact title, so "Song" and "Song - Slowed" keep their own lengths."""
    return f"{artist_key(artist)}\t{fold(title).strip()}"


def same_artist(a, b):
    if not a or not b:
        return True  # Apple rows can lack an artist; title + time decides
    return a == b or a in b or b in a


def counts_as_play(played_ms, dur_ms):
    """Last.fm rule: track over 30s, played half of it or 4 minutes."""
    if played_ms is None:
        return True
    if played_ms < 30000:
        return False
    if dur_ms:
        return dur_ms >= 30000 and played_ms >= min(dur_ms / 2, 240000)
    return True


def rec(src, ts, artist, title, album="", dur_ms=None, played_ms=None):
    return {"src": src, "ts": int(ts), "artist": (artist or "").strip(),
            "title": (title or "").strip(), "album": (album or "").strip(),
            "dur_ms": dur_ms or None, "played_ms": played_ms}


def iso_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


# ---------- readers ----------

def trusted_mapping(m):
    """Drop ListenBrainz's MusicBrainz match when it names another song or artist.

    Its auto-matcher links e.g. "Future - Like That" to "Future 3 - Like", and Koito trusts it.
    """
    mm = m.get("mbid_mapping")
    if not mm:
        return m
    credits = mm.get("artists") or []
    ok = (credits and mm.get("recording_name")
          and title_key(mm["recording_name"]) == title_key(m.get("track_name"))
          and same_artist(artist_key(credits[0].get("artist_credit_name")), artist_key(m.get("artist_name"))))
    if ok:
        return m
    return {k: v for k, v in m.items() if k != "mbid_mapping"}


def read_lb_jsonl(path, src="lb"):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            l = json.loads(line)
            m = l["track_metadata"]
            info = m.get("additional_info") or {}
            dur = info.get("duration_ms") or (info.get("duration") or 0) * 1000
            r = rec(src, l["listened_at"], m.get("artist_name"), m.get("track_name"), m.get("release_name"), dur)
            r["raw"] = trusted_mapping(m)  # keeps MusicBrainz ids for Koito
            out.append(r)
    return out


def read_koito_export(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for l in data.get("listens") or []:
        def primary(obj):
            for a in obj.get("aliases") or []:
                if a.get("is_primary"):
                    return a.get("alias")
            al = obj.get("aliases") or [{}]
            return al[0].get("alias", "")
        # Koito imports often flag no artist as primary; then every artist counts
        arts = [a for a in l.get("artists") or [] if a.get("is_primary")] or l.get("artists") or []
        arts = [primary(a) for a in arts]
        out.append(rec("koito", iso_ts(l["listened_at"]), ", ".join(a for a in arts if a),
                       primary(l["track"]), primary(l.get("album") or {}),
                       (l["track"].get("duration") or 0) * 1000))
    return out


def read_spotify(path):
    files = sorted(glob.glob(os.path.join(path, "**", "*Streaming_History_Audio*.json"), recursive=True)) \
        if os.path.isdir(path) else [path]
    out, skipped, seen = [], 0, set()
    for fp in files:
        with open(fp, encoding="utf-8") as f:
            for e in json.load(f):
                t, a = e.get("master_metadata_track_name"), e.get("master_metadata_album_artist_name")
                played = e.get("ms_played") or 0
                if not t or not a:
                    continue  # podcasts, audiobooks
                if (e["ts"], e.get("spotify_track_uri"), t) in seen:
                    continue  # Spotify writes some rows twice
                seen.add((e["ts"], e.get("spotify_track_uri"), t))
                if not counts_as_play(played, None):
                    skipped += 1
                    continue
                start = iso_ts(e["ts"]) - played / 1000  # ts is when playback ended
                out.append({**rec("spotify", start, a, t, e.get("master_metadata_album_album_name"), None, played),
                            "finished": played_through(e)})
    # One song cannot play twice at once. 15s leaves room for crossfade on a real replay.
    kept, ends = [], {}
    for r in sorted(out, key=lambda r: r["ts"]):
        k, end = song_key(r["artist"], r["title"]), r["ts"] + r["played_ms"] / 1000
        if r["ts"] < ends.get(k, 0) - 15:
            continue
        ends[k] = end
        kept.append(r)
    print(f"spotify: {len(kept)} plays from {len(files)} files, {skipped} skips and "
          f"{len(out) - len(kept)} overlapping copies dropped", file=sys.stderr)
    return kept


MONTHS = {m: i % 12 + 1 for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec Oca Şub Mar Nis May Haz Tem Ağu Eyl Eki Kas Ara".split())}
VIDEO_NOISE = re.compile(r"\s*[\(\[][^\)\]]*\b(?:official|lyrics?|visuali[sz]er|audio|klip|klibi)\b[^\)\]]*[\)\]]", re.I)


def youtube_name(title, channel):
    """(artist, title). "X - Topic" is YouTube's own artist page; other uploads carry "Artist - Song" in the title."""
    if channel.endswith(" - Topic"):
        a = channel[:-len(" - Topic")]
        return ("" if a == "Release" else a), title  # "Release - Topic" names nobody
    title = VIDEO_NOISE.sub("", title).strip() or title
    m = re.match(r"\W*(\S.{0,39}?)\s*[-–—]\s+(\S.*)", title)
    if m and not re.search(r"[\"“”]", m[1]):
        return m[1].strip(), m[2].strip()
    return re.sub(r"VEVO$", "", channel), title


def read_youtube(path):
    """YouTube Music plays from Takeout's watch history page (English or Turkish account). played_ms is the time to the next song."""
    zips = sorted(glob.glob(os.path.join(path, "*.zip"))) if os.path.isdir(path) else [path]
    seen, nameless, unread = {}, 0, 0
    for zp in zips:
        with zipfile.ZipFile(zp) as z:
            pages = [z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".html")]
        for cell in (c for p in pages for c in p.split('<div class="outer-cell')[1:]):
            if 'typography--title">YouTube Music<' not in cell or "/watch?v=" not in cell:
                continue  # videos and searches
            d = re.search(r"<br>(?:(\d{1,2}) (\w{3})|(\w{3}) (\d{1,2}),) (\d{4}),? (\d{1,2}):(\d\d):(\d\d)\s?([AP]M)? (?:GMT|UTC)<br>", cell)
            if not d or (d[2] or d[3]) not in MONTHS:
                unread += 1
                continue
            hour = int(d[6]) % 12 + 12 * (d[9] == "PM") if d[9] else int(d[6])
            ts = int(datetime(int(d[5]), MONTHS[d[2] or d[3]], int(d[1] or d[4]), hour, int(d[7]), int(d[8]),
                              tzinfo=timezone.utc).timestamp())
            links = [(u, html.unescape(x)) for u, x in re.findall(r'<a href="([^"]+)">(.*?)</a>', cell[:d.start()])]
            seen[ts, links[0][0]] = links
    rows = []
    starts = sorted(seen)
    for i, k in enumerate(starts):
        links = seen[k]
        artist, title = youtube_name(links[0][1], links[1][1]) if len(links) > 1 else ("", "")
        if not artist:  # deleted or private video
            nameless += 1
            continue
        gap = (starts[i + 1][0] - k[0]) * 1000 if i + 1 < len(starts) else None
        rows.append(rec("youtube", k[0], artist, title, None, None, gap))
    print(f"youtube: {len(rows)} music plays, {nameless} without a name and {unread} without a readable time dropped", file=sys.stderr)
    return rows


def gap_lengths(rows):
    """{song_key: ms}: when a song is followed by the next one after the same time twice, that is its length."""
    gaps = {}
    for r in rows:
        if r["played_ms"] and 45000 <= r["played_ms"] <= 900000:
            gaps.setdefault(song_key(r["artist"], r["title"]), []).append(r["played_ms"])
    out = {}
    for k, v in gaps.items():
        near = {x: sum(abs(x - y) <= 3000 for y in v) for x in v}
        best = max(sorted(v), key=near.get)
        if near[best] >= 2:
            out[k] = best
    return out


def played_through(e):
    """Start to end. appload and remote resume a song halfway, so the time played is too short."""
    return e.get("reason_end") == "trackdone" and e.get("reason_start") not in ("appload", "remote")


def spotify_lengths(path):
    """{song_key: (ms, finishes)}: a song played from start to end shows its real length."""
    done, seen = {}, set()
    for fp in glob.glob(os.path.join(path, "**", "*Streaming_History_Audio*.json"), recursive=True):
        with open(fp, encoding="utf-8") as f:
            for e in json.load(f):
                t, a = e.get("master_metadata_track_name"), e.get("master_metadata_album_artist_name")
                if (not t or not a or not played_through(e)
                        or (e.get("ms_played") or 0) < 30000 or (e["ts"], e.get("spotify_track_uri")) in seen):
                    continue
                seen.add((e["ts"], e.get("spotify_track_uri")))
                done.setdefault(song_key(a, t), []).append(e["ms_played"])
    out = {}
    for k, v in done.items():
        near = {x: sum(abs(x - y) <= 2000 for y in v) for x in v}
        best = max(v, key=near.get)
        if near[best] * 2 > len(v):
            out[k] = (best, near[best])
    return out


def _apple_csvs(path):
    """Yield (name, text) for CSVs in a folder, a CSV, or (nested) privacy ZIPs."""
    def from_zip(zf, depth=0):
        for n in zf.namelist():
            if n.lower().endswith(".zip") and depth < 5:
                yield from from_zip(zipfile.ZipFile(io.BytesIO(zf.read(n))), depth + 1)
            elif n.lower().endswith(".csv"):
                yield n, zf.read(n).decode("utf-8-sig", "replace")
    paths = glob.glob(os.path.join(path, "**", "*"), recursive=True) if os.path.isdir(path) else [path]
    for p in paths:
        if p.lower().endswith(".zip"):
            yield from from_zip(zipfile.ZipFile(p))
        elif p.lower().endswith(".csv"):
            with open(p, encoding="utf-8-sig", errors="replace") as f:
                yield p, f.read()


def apple_plays(rows):
    """Join Apple's pieces into plays: every pause or seek ends one line and starts another."""
    num = lambda r, k: int(float(r.get(k) or 0))
    pieces = []
    for r in rows:
        if (r.get("Event Type") or "PLAY_END") != "PLAY_END" or not r.get("Song Name"):
            continue
        if (r.get("Media Type") or "AUDIO").upper() == "VIDEO" or not r.get("Event Start Timestamp"):
            continue
        ts, played = iso_ts(r["Event Start Timestamp"]), num(r, "Play Duration Milliseconds")
        pieces.append({"ts": ts, "end_ts": ts + played / 1000, "title": r["Song Name"], "album": r.get("Album Name") or "",
                       "from": num(r, "Start Position In Milliseconds"), "to": num(r, "End Position In Milliseconds"),
                       "played_ms": played, "dur_ms": num(r, "Media Duration In Milliseconds"),
                       "why": r.get("End Reason Type")})
    pieces.sort(key=lambda p: p["ts"])
    plays, current = [], {}
    for p in pieces:
        o = current.get((p["title"], p["dur_ms"]))
        if o:
            if p["ts"] < o["end_ts"] - 10 or (p["ts"] - o["piece"][0] < 10 and p["from"] == o["piece"][1]
                                              and abs(p["played_ms"] - o["piece"][2]) < 1000):
                continue  # the same piece reported twice
            idle = p["ts"] - o["end_ts"]
            if p["from"] > 0 and ((abs(p["from"] - o["to"]) <= 5000 and idle < 86400)
                                  or (idle < 60 and (o["why"] == "SCRUB_BEGIN" or p["from"] > 5000))):
                o.update(played_ms=o["played_ms"] + p["played_ms"], to=p["to"], why=p["why"], end_ts=p["end_ts"],
                         piece=(p["ts"], p["from"], p["played_ms"]))
                continue
        p["piece"] = (p["ts"], p["from"], p["played_ms"])
        current[(p["title"], p["dur_ms"])] = p
        plays.append(p)
    return plays


def read_apple(path):
    activity, daily = [], []
    for name, text in _apple_csvs(path):
        base = os.path.basename(name).lower()
        if base == "apple music play activity.csv":
            activity.extend(csv.DictReader(io.StringIO(text)))
        elif base == "apple music - play history daily tracks.csv":
            daily.extend(csv.DictReader(io.StringIO(text)))
    if not activity:
        sys.exit("apple: no 'Apple Music Play Activity.csv' found")

    # The activity file has no artist; Daily Tracks has "Artist - Title" per day.
    artists, by_day = {}, {}
    for d in daily:
        desc = d.get("Track Description") or ""
        for m in re.finditer(" - ", desc):
            artist, title = desc[:m.start()], desc[m.end():]
            artists.setdefault(title, set()).add(artist)
            by_day.setdefault((d.get("Date Played"), title), set()).add(artist)

    out, skipped, noartist = [], 0, 0
    for p in apple_plays(activity):
        if not counts_as_play(p["played_ms"], p["dur_ms"]):
            skipped += 1
            continue
        names = artists.get(p["title"], set())
        if len(names) > 1:
            names = by_day.get((time.strftime("%Y%m%d", time.gmtime(p["ts"])), p["title"]), set())
        artist = next(iter(names)) if len(names) == 1 else ""
        noartist += not artist
        out.append({**rec("apple", p["ts"], artist, p["title"], p["album"], p["dur_ms"], p["played_ms"]),
                    "end_ts": int(p["end_ts"])})
    print(f"apple: {len(out)} plays, {skipped} skips dropped, {noartist} without artist", file=sys.stderr)
    return out


def read_statsfm_jsonl(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                s = json.loads(line)
                # stats.fm's Apple Music "endTime" sits within a minute of Last.fm's start time
                out.append(rec("statsfm", iso_ts(s["endTime"]), s["artist"],
                               s["title"], s.get("album"), s.get("durationMs"), s["playedMs"]))
    # When Apple reshuffles its history, stats.fm logs the old songs again, all in one minute.
    # Late syncs also land in one minute with made-up times, so both kinds are left out.
    per_min = {}
    for r in out:
        per_min[r["ts"] // 60] = per_min.get(r["ts"] // 60, 0) + 1
    kept = [r for r in out if per_min[r["ts"] // 60] < 3]
    if len(kept) < len(out):
        print(f"statsfm: {len(out) - len(kept)} plays in same-minute bursts left out", file=sys.stderr)
    return kept


# ---------- fetchers ----------

def fetch_lb(user, out_path):
    """All listens of a public ListenBrainz user, newest first, as LB JSON lines."""
    n, max_ts, seen = 0, None, set()
    with open(out_path, "w", encoding="utf-8") as f:
        while True:
            q = {"count": 1000}
            if max_ts:
                q["max_ts"] = max_ts + 1  # max_ts is exclusive; overlap one second so ties survive
            page = http_json(f"https://api.listenbrainz.org/1/user/{user}/listens?" + urllib.parse.urlencode(q))
            listens = [l for l in page["payload"]["listens"]
                       if (l["listened_at"], l.get("recording_msid")) not in seen]
            if not listens:
                break
            for l in listens:
                seen.add((l["listened_at"], l.get("recording_msid")))
                f.write(json.dumps(l, ensure_ascii=False) + "\n")
            n += len(listens)
            max_ts = listens[-1]["listened_at"]
            print(f"lb: {n} listens, back to {datetime.fromtimestamp(max_ts, timezone.utc):%Y-%m-%d}", file=sys.stderr)
    return n


def fetch_statsfm(user, out_path, since=None):
    """Plays of a public stats.fm profile; track details resolved in batches."""
    base = "https://api.stats.fm/api/v1"
    streams, seen, before = [], set(), None
    while True:
        q = {"limit": 500}
        if before:
            q["before"] = before
        items = http_json(f"{base}/users/{user}/streams?" + urllib.parse.urlencode(q)).get("items") or []
        new = [s for s in items if s["id"] not in seen]
        for s in new:
            seen.add(s["id"])
        new = [s for s in new if not since or iso_ts(s["endTime"]) >= since]
        streams += new
        if not new or len(items) < 2:
            break
        before = int(iso_ts(items[-1]["endTime"]) * 1000)
    tracks = {}
    ids = sorted({s["trackId"] for s in streams})
    for i in range(0, len(ids), 50):
        chunk = ",".join(map(str, ids[i:i + 50]))
        for t in http_json(f"{base}/tracks/list?ids={chunk}").get("items") or []:
            tracks[t["id"]] = t
    with open(out_path, "w", encoding="utf-8") as f:
        for s in streams:
            t = tracks.get(s["trackId"], {})
            f.write(json.dumps({
                "endTime": s["endTime"], "playedMs": s["playedMs"], "title": t.get("name") or s.get("trackName"),
                "artist": ", ".join(a["name"] for a in t.get("artists") or []),
                "album": next((a["name"] for a in t.get("albums") or [] if a.get("id") == s.get("albumId")),
                              (t.get("albums") or [{}])[0].get("name", "")),
                "durationMs": t.get("durationMs")}, ensure_ascii=False) + "\n")
    print(f"statsfm {user}: {len(streams)} plays", file=sys.stderr)
    return len(streams)


# ---------- merge ----------

def has_room(line, r):
    """stats.fm logs some songs twice or at made-up times. Keep a play only when no other song filled that time.

    line: sorted [(start, seconds)] of the plays already accepted."""
    need = (r["dur_ms"] or 180000) / 1000
    i = bisect_left(line, (r["ts"] + 60,))  # its times are up to a minute off
    free_from = line[i - 1][0] + line[i - 1][1] if i else 0
    free_to = line[i][0] if i < len(line) else float("inf")
    return free_to - max(free_from, r["ts"] - need) >= need / 2


def merge(records, window):
    """Keep one listen per real play. Returns accepted records, highest priority first."""
    records = sorted(records, key=lambda r: (PRIORITY.index(r["src"]), r["ts"]))
    index = {}  # title_key -> sorted [ts], parallel list of accepted records
    accepted, dropped, line = [], {}, None
    for r in records:
        tk = title_key(r["title"])
        if not tk:
            continue
        ak = artist_key(r["artist"])
        tss, recs = index.setdefault(tk, ([], []))
        i = bisect_left(tss, r["ts"] - window)
        match, best = None, None
        while i < len(tss) and tss[i] <= r["ts"] + window:
            o = recs[i]
            # one-to-one: each stored play can absorb one copy per other source
            if o["src"] != r["src"] and r["src"] not in o["_absorbed"]:
                # same artist first; a name mismatch (久石譲 vs Joe Hisaishi, album artist vs feature) still pairs
                score = (not same_artist(ak, o["_ak"]), abs(o["ts"] - r["ts"]))
                if best is None or score < best:
                    match, best = o, score
            i += 1
        if match:
            match["_absorbed"].add(r["src"])
            if not match["artist"] and r["artist"]:
                match["artist"], match["_ak"] = r["artist"], ak
            if not match["album"] and r["album"]:
                match["album"] = r["album"]
            dropped[r["src"]] = dropped.get(r["src"], 0) + 1
            continue
        if r["src"] == "statsfm":  # lowest priority, so every other play is already accepted
            if line is None:
                line = sorted((o["ts"], (o["dur_ms"] or 0) / 1000) for o in accepted)
            if not has_room(line, r):
                dropped["statsfm no free time"] = dropped.get("statsfm no free time", 0) + 1
                continue
            insort(line, (r["ts"], (r["dur_ms"] or 0) / 1000))
        r = {**r, "_ak": ak, "_absorbed": set()}
        j = bisect_left(tss, r["ts"])
        tss.insert(j, r["ts"])
        recs.insert(j, r)
        accepted.append(r)
    return accepted, dropped


VERSION = re.compile(r"slowed|sped|speed|reverb|nightcore|remix|live|canli|acoustic|akustik|extended|instrumental|demo|edit|mix")


def same_title(a, b):
    ka, kb = title_key(a), title_key(b)
    if ka == kb:
        return True
    for x, y in ((a, kb), (b, ka)):  # Apple censors titles: "N***a" on one side, the word on the other
        parts = [re.escape(title_key(p)) for p in re.split(r"\*+", re.sub(r"[\(\[].*?[\)\]]", " ", x)) if p.strip()]
        if "*" in x and len("".join(parts)) >= 5 and re.fullmatch(".{0,5}".join(parts) + ".{0,5}", y):
            return True
    return False


def deezer_length(artist, title):
    """Track length in ms from Deezer search, 0 unless title and artist both match, None when Deezer did not answer."""
    # plain words: the artist:"" track:"" form misses many songs Deezer has
    q = urllib.parse.quote(f"{artist} {re.sub(r'[(\[](feat|with|ft)[^)\]]*[)\]]', '', title, flags=re.I)}")
    for _ in range(5):
        time.sleep(0.12)  # Deezer allows 50 requests per 5 seconds
        try:
            res = http_json(f"https://api.deezer.com/search?q={q}&limit=10")
        except RuntimeError:
            return None
        if not res.get("error"):
            break
        time.sleep(5)  # quota, sent as a 200
    else:
        return None
    ak = artist_key(artist)
    version = lambda t: set(VERSION.findall(fold(t)))
    hits = []
    for h in res.get("data") or []:
        # exact artist: "Wat Tyler" is not "Tyler, The Creator"
        if (ak and artist_key((h.get("artist") or {}).get("name")) == ak and h.get("duration") and same_title(h.get("title"), title)
                and version(h["title"]) == version(title)):
            hits.append(h)
    hits.sort(key=lambda h: fold(h["title"]).strip() != fold(title).strip())
    return int(hits[0]["duration"]) * 1000 if hits else 0


def deezer_lengths(songs, cache_path=None):
    """{song_key: ms} for {song_key: (artist, title)}, 0 when Deezer has no match."""
    cache = {}
    if cache_path and os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f)
    todo = sorted((k, v) for k, v in songs.items() if k not in cache)
    with ThreadPoolExecutor(6) as pool:  # stays under Deezer's 50 requests per 5 seconds
        for i in range(0, len(todo), 200):
            chunk = todo[i:i + 200]
            found = zip([k for k, _ in chunk], pool.map(lambda x: deezer_length(*x[1]), chunk))
            cache.update((k, ms) for k, ms in found if ms is not None)
            if cache_path:
                with open(cache_path, "w", encoding="utf-8") as f:
                    json.dump(cache, f, ensure_ascii=False)
            print(f"deezer lengths: {i + len(chunk)}/{len(todo)}", file=sys.stderr)
    return cache


def apply_skip_rule(rows, known, cache_path=None, finished=None):
    """Spotify and YouTube exports have no track length. Take it from finished plays, other sources or Deezer,
    then apply the half-song rule."""
    key = lambda r: song_key(r["artist"], r["title"])
    lengths = {key(r): r["dur_ms"] for r in known if r["dur_ms"]}
    lengths.update({k: ms for k, (ms, _) in (finished or {}).items()})
    if cache_path:
        cache = deezer_lengths({key(r): (r["artist"], r["title"]) for r in rows if key(r) not in lengths}, cache_path)
        lengths = {**cache, **lengths}
    kept = []
    for r in rows:
        r["dur_ms"] = lengths.get(key(r)) or None
        if r.get("finished") or counts_as_play(r["played_ms"], r["dur_ms"]):
            kept.append(r)
    print(f"half-song rule: {len(rows) - len(kept)} of {len(rows)} dropped, "
          f"{sum(1 for r in kept if not r['dur_ms'])} without a length kept", file=sys.stderr)
    return kept


def fill_artists_itunes(recs, cache_path):
    cache = {}
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f)
    todo = sorted({(r["title"], r["album"]) for r in recs if not r["artist"]})
    for n, (title, album) in enumerate(todo):
        key = f"{title}\t{album}"
        if key not in cache:
            term = urllib.parse.quote(f"{title} {album}".strip())
            try:
                res = http_json(f"https://itunes.apple.com/search?term={term}&entity=song&limit=10").get("results") or []
            except RuntimeError:
                res = []
            best = next((x for x in res if title_key(x.get("trackName")) == title_key(title)
                         and (not album or title_key(x.get("collectionName")) == title_key(album))), None)
            best = best or next((x for x in res if title_key(x.get("trackName")) == title_key(title)), None)
            cache[key] = best["artistName"] if best else ""
            time.sleep(3.1)  # iTunes Search allows about 20 calls a minute
            if n % 20 == 0:
                with open(cache_path, "w", encoding="utf-8") as f:
                    json.dump(cache, f, ensure_ascii=False)
                print(f"itunes: {n}/{len(todo)}", file=sys.stderr)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    for r in recs:
        if not r["artist"]:
            r["artist"] = cache.get(f"{r['title']}\t{r['album']}", "")


def to_lb(r):
    if r.get("raw"):
        return {"listened_at": r["ts"], "track_metadata": r["raw"]}
    info = {"submission_client": "scrobble-merge", "origin": r["src"]}
    if r["dur_ms"]:
        info["duration_ms"] = int(r["dur_ms"])
    md = {"artist_name": r["artist"], "track_name": r["title"], "additional_info": info}
    if r["album"]:
        md["release_name"] = r["album"]
    return {"listened_at": r["ts"], "track_metadata": md}


def cmd_merge(a):
    records = []
    if a.koito:
        records += read_koito_export(a.koito)
    for p in a.lb or []:
        records += read_lb_jsonl(p)
    spotify = [r for p in a.spotify or [] for r in read_spotify(p)]
    if spotify:
        # before merge, so a half-listen cannot take the place of the full play next to it
        finished = {k: v for p in a.spotify for k, v in spotify_lengths(p).items()}
        records += apply_skip_rule(spotify, records, a.length_cache, finished)
    for p in a.apple or []:
        records += read_apple(p)
    youtube = [r for p in a.youtube or [] for r in read_youtube(p)]
    if youtube:
        records += apply_skip_rule(youtube, records, a.length_cache, {k: (ms, 2) for k, ms in gap_lengths(youtube).items()})
    for p in a.statsfm or []:
        records += read_statsfm_jsonl(p)
    accepted, dropped = merge(records, a.window)
    new = [r for r in accepted if r["src"] != "koito"]
    if a.itunes_cache:
        fill_artists_itunes(new, a.itunes_cache)
    unnamed = [r for r in new if not r["artist"]]
    new = [r for r in new if r["artist"]]
    by_src = {}
    for r in new:
        by_src[r["src"]] = by_src.get(r["src"], 0) + 1
    summary = {"input": len(records), "new_for_koito": len(new), "new_by_source": by_src,
               "duplicates_dropped": dropped, "dropped_no_artist": len(unnamed)}
    print(json.dumps(summary, indent=1), file=sys.stderr)
    new.sort(key=lambda r: r["ts"])
    if a.out_zip:
        with zipfile.ZipFile(a.out_zip, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("listens/merged.jsonl", "".join(json.dumps(to_lb(r), ensure_ascii=False) + "\n" for r in new))
    if a.out_lb:
        with open(a.out_lb, "w", encoding="utf-8") as f:
            for r in new:
                if r["src"] in a.lb_missing_from:
                    f.write(json.dumps(to_lb(r), ensure_ascii=False) + "\n")


def cmd_submit(a):
    """Send listens (LB JSON lines) to a ListenBrainz-compatible API."""
    token = open(a.token_file).read().strip()
    with open(a.jsonl, encoding="utf-8") as f:
        listens = [json.loads(l) for l in f if l.strip()]
    for i in range(0, len(listens), a.batch):
        http_json(a.url.rstrip("/") + "/1/submit-listens",
                  {"listen_type": "import", "payload": listens[i:i + a.batch]},
                  {"Authorization": f"Token {token}"}, "POST")
        print(f"submitted {min(i + a.batch, len(listens))}/{len(listens)}", file=sys.stderr)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("fetch-lb"); s.add_argument("user"); s.add_argument("out")
    s = sub.add_parser("fetch-statsfm"); s.add_argument("user"); s.add_argument("out")
    s.add_argument("--since-days", type=float)
    s = sub.add_parser("merge")
    s.add_argument("--koito", help="Koito /export JSON (already stored, never re-emitted)")
    s.add_argument("--lb", action="append"); s.add_argument("--spotify", action="append")
    s.add_argument("--apple", action="append"); s.add_argument("--statsfm", action="append")
    s.add_argument("--youtube", action="append", help="Google Takeout ZIP, or a folder of them")
    s.add_argument("--window", type=int, default=300, help="seconds two copies of one play may differ")
    s.add_argument("--length-cache", help="look up Spotify track lengths on Deezer, cached here")
    s.add_argument("--itunes-cache", help="look up missing artists on iTunes Search, cached here")
    s.add_argument("--out-zip", help="Koito import file (name must contain 'listenbrainz')")
    s.add_argument("--out-lb", help="JSON lines of new listens ListenBrainz lacks")
    s.add_argument("--lb-missing-from", default="spotify,apple,youtube,statsfm", type=lambda v: v.split(","))
    s = sub.add_parser("submit"); s.add_argument("url"); s.add_argument("token_file"); s.add_argument("jsonl")
    s.add_argument("--batch", type=int, default=500)
    a = p.parse_args()
    if a.cmd == "fetch-lb":
        fetch_lb(a.user, a.out)
    elif a.cmd == "fetch-statsfm":
        fetch_statsfm(a.user, a.out, time.time() - a.since_days * 86400 if a.since_days else None)
    elif a.cmd == "merge":
        cmd_merge(a)
    elif a.cmd == "submit":
        cmd_submit(a)


if __name__ == "__main__":
    main()
