#!/usr/bin/env python3
"""Daily and hourly jobs for the Koito + multi-scrobbler stack on g11.

  config    write multi-scrobbler config from secrets/ (and refresh the Apple web token)
  watch     Signal alert when Koito or multi-scrobbler is unhealthy or the Apple token is close to expiry
  gapfill   add stats.fm plays that multi-scrobbler missed to Koito, ListenBrainz and TuneTrail
  backup    gzip a Koito export into Backups/koito, keep 7
"""
import base64
import glob
import gzip
import http.cookiejar
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = "/DATA/AppData/koito"
SECRETS = f"{ROOT}/secrets"
MS_CONFIG = f"{ROOT}/multi-scrobbler/config"
STATE = f"{ROOT}/work/ops-state.json"
BACKUPS = "/DATA/AppData/Backups/koito"
KOITO = "http://127.0.0.1:4110"
TUNETRAIL = "http://127.0.0.1:4111"
MS = os.environ["MULTI_SCROBBLER_URL"]
SIGNAL = "http://127.0.0.1:8089"
SIGNAL_NUMBER = os.environ["SIGNAL_NUMBER"]
KOITO_USER = os.environ["KOITO_USERNAME"]
LB_USER = "itsmeares"
STATSFM_USER = "itsmeares"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"}

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scrobbles  # noqa: E402


def secret(name):
    with open(f"{SECRETS}/{name}") as f:
        return f.read().strip()


def get(url, headers=None):
    with urllib.request.urlopen(urllib.request.Request(url, headers={**UA, **(headers or {})}), timeout=60) as r:
        return r.read()


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_state(s):
    with open(STATE, "w") as f:
        json.dump(s, f, indent=1)


def signal(text):
    body = json.dumps({"message": f"[music] {text}", "number": SIGNAL_NUMBER,
                       "recipients": [SIGNAL_NUMBER]}).encode()
    req = urllib.request.Request(f"{SIGNAL}/v2/send", data=body, headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=60).read()


def jwt_exp(token):
    p = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))["exp"]


def apple_web_token():
    """The Apple Music web player's developer token, published in its main script."""
    html = get("https://music.apple.com/us/browse").decode("utf-8", "replace")
    for js in re.findall(r'src="(/assets/index[^"]+\.js)"', html):
        m = re.search(r"eyJ0eXAi[\w-]+\.[\w-]+\.[\w-]+", get("https://music.apple.com" + js).decode("utf-8", "replace"))
        if m:
            return m.group(0)
    raise RuntimeError("no token in music.apple.com scripts")


def koito_session():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    pw = re.search(r"^KOITO_PASSWORD=(.*)$", open(f"{ROOT}/.env").read(), re.M).group(1)
    opener.open(urllib.request.Request(f"{KOITO}/apis/web/v1/login", data=json.dumps(
        {"username": KOITO_USER, "password": pw}).encode(), headers={"Content-Type": "application/json"}), timeout=60)
    return opener


def koito_api_key(opener):
    path = f"{SECRETS}/koito_api_key"
    if os.path.exists(path):
        return secret("koito_api_key")
    r = opener.open(urllib.request.Request(f"{KOITO}/apis/web/v1/user/apikeys", data=json.dumps(
        {"label": "multi-scrobbler"}).encode(), headers={"Content-Type": "application/json"}), timeout=60)
    key = json.loads(r.read())["key"]
    with open(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
        f.write(key)
    return key


def write_json(path, data):
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(path + ".tmp", path)


def cmd_config():
    os.makedirs(MS_CONFIG, exist_ok=True)
    apple_path = f"{MS_CONFIG}/applemusic.json"
    try:
        old = json.load(open(apple_path))[0]["data"]
    except (FileNotFoundError, KeyError, IndexError, ValueError):
        old = {}
    token = apple_web_token()
    apple = [{"id": "apple", "name": "Apple Music", "data": {
        "mediaUserToken": secret("apple_media_user_token"), "token": token,
        "origin": "https://music.apple.com", "interval": 60}, "enable": True,
        "options": {"recoverUnchangedTopHistory": True, "normalizeAlbum": True, "enrichIsrc": True}}]
    key = koito_api_key(koito_session())
    write_json(f"{MS_CONFIG}/koito.json", [{"id": "koito", "name": "Koito", "configureAs": "client",
                                            "data": {"url": "http://koito:4110", "token": key, "username": KOITO_USER}}])
    write_json(f"{MS_CONFIG}/listenbrainz.json", [{"id": "listenbrainz", "name": "ListenBrainz", "configureAs": "client",
                                                   "data": {"token": secret("lb_token"), "username": LB_USER,
                                                            "url": "https://api.listenbrainz.org"}},
                                                  # TuneTrail started from a copy of Koito's database, so Koito's key works there.
                                                  {"id": "tunetrail", "name": "TuneTrail", "configureAs": "client",
                                                   "data": {"token": key, "username": "default",
                                                            "url": "http://tunetrail:4110/apis/listenbrainz"}}])
    changed = old.get("token") != token or old.get("mediaUserToken") != secret("apple_media_user_token")
    write_json(apple_path, apple)
    st = load_state()
    st["apple_token_exp"] = jwt_exp(token)
    save_state(st)
    print(f"apple token expires {time.strftime('%Y-%m-%d', time.gmtime(jwt_exp(token)))}, changed={changed}")
    if changed and subprocess.run(["docker", "inspect", "multi-scrobbler"], capture_output=True).returncode == 0:
        subprocess.run(["docker", "restart", "multi-scrobbler"], check=True, capture_output=True)


def recording_health(code, msgs):
    """Leave out TuneTrail: it only shows stats, so its trouble must not raise or hide a recording alert."""
    rest = [m for m in msgs if "TuneTrail" not in m]
    return (200 if msgs and not rest else code), rest


def cmd_watch():
    st = load_state()
    try:
        with urllib.request.urlopen(f"{MS}/api/health", timeout=30) as r:
            code, msgs = r.status, json.loads(r.read()).get("messages", [])
    except urllib.error.HTTPError as e:
        code, msgs = e.code, json.loads(e.read() or b"{}").get("messages", [])
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        code, msgs = 0, [f"multi-scrobbler unreachable: {e}"]
    code, msgs = recording_health(code, msgs)
    try:
        with urllib.request.urlopen(f"{KOITO}/apis/web/v1/health", timeout=30) as r:
            koito_ok = r.status == 200
    except (urllib.error.URLError, TimeoutError):
        koito_ok = False
    if not koito_ok:
        msgs = ["Koito is not answering on port 4110."] + msgs
    healthy = code == 200 and koito_ok
    if healthy != st.get("healthy", True):
        if healthy:
            signal("Koito and multi-scrobbler are recording again.")
        else:
            hint = ""
            if any(re.search(r"401|403|auth|token", m, re.I) for m in msgs):
                hint = "\nApple sign-in probably expired: copy a new media-user-token from music.apple.com."
            signal("Plays are not being recorded:\n" + "\n".join(msgs[:5]) + hint)
        st["healthy"] = healthy
    exp = st.get("apple_token_exp", 0)
    if exp and exp - time.time() < 5 * 86400 and st.get("warned_exp") != exp:
        signal(f"Apple web token expires {time.strftime('%Y-%m-%d', time.gmtime(exp))} and the weekly refresh "
               "has not found a newer one. Check the scrobble-config job.")
        st["warned_exp"] = exp
    save_state(st)


def cmd_gapfill():
    with tempfile.TemporaryDirectory() as d:
        opener = koito_session()
        with open(f"{d}/koito.json", "wb") as f:
            f.write(opener.open(f"{KOITO}/apis/web/v1/export", timeout=600).read())
        scrobbles.fetch_statsfm(STATSFM_USER, f"{d}/sf.jsonl", time.time() - 3 * 86400)
        sys.argv = ["x", "merge", "--koito", f"{d}/koito.json", "--statsfm", f"{d}/sf.jsonl",
                    "--out-lb", f"{d}/new.jsonl", "--lb-missing-from", "statsfm"]
        scrobbles.main()
        n = sum(1 for _ in open(f"{d}/new.jsonl"))
        if n:
            with open(f"{d}/ktok", "w") as f:
                f.write(secret("koito_api_key"))
            sys.argv = ["x", "submit", f"{KOITO}/apis/listenbrainz", f"{d}/ktok", f"{d}/new.jsonl"]
            scrobbles.main()
            sys.argv = ["x", "submit", "https://api.listenbrainz.org", f"{SECRETS}/lb_token", f"{d}/new.jsonl"]
            scrobbles.main()
            sys.argv = ["x", "submit", f"{TUNETRAIL}/apis/listenbrainz", f"{d}/ktok", f"{d}/new.jsonl"]
            scrobbles.main()
        print(f"gapfill: {n} plays added")


def cmd_backup():
    os.makedirs(BACKUPS, exist_ok=True)
    data = koito_session().open(f"{KOITO}/apis/web/v1/export", timeout=600).read()
    count = len(json.loads(data)["listens"])
    out = f"{BACKUPS}/koito-export-{time.strftime('%Y%m%d')}.json.gz"
    with gzip.open(out + ".tmp", "wb") as f:
        f.write(data)
    os.replace(out + ".tmp", out)
    for old in sorted(glob.glob(f"{BACKUPS}/koito-export-*.json.gz"))[:-7]:
        os.remove(old)
    print(f"backup: {count} listens -> {out}")


if __name__ == "__main__":
    cmds = {"config": cmd_config, "watch": cmd_watch, "gapfill": cmd_gapfill, "backup": cmd_backup}
    if len(sys.argv) != 2 or sys.argv[1] not in cmds:
        sys.exit(__doc__)
    try:
        cmds[sys.argv[1]]()
    except Exception as e:  # a silent failure here means plays stop being recorded
        if sys.argv[1] != "watch":
            try:
                signal(f"{sys.argv[1]} job failed: {e}")
            except Exception:
                pass
        raise
