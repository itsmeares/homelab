#!/usr/bin/env python3

import os
from pathlib import PurePosixPath

import requests


QBIT_URL = os.environ.get(
    "QBIT_BASE_URL",
    "http://host.docker.internal:8081",
).rstrip("/")

SONARR_URL = os.environ.get(
    "SONARR_BASE_URL",
    "http://host.docker.internal:8989",
).rstrip("/")

RADARR_URL = os.environ.get(
    "RADARR_BASE_URL",
    "http://host.docker.internal:7878",
).rstrip("/")

QBIT_USERNAME = os.environ["QBIT_USERNAME"]
QBIT_PASSWORD = os.environ["QBIT_PASSWORD"]
SONARR_API_KEY = os.environ["SONARR_API_KEY"]
RADARR_API_KEY = os.environ["RADARR_API_KEY"]

TEST_RUN = (
    os.environ.get("BAD_FILE_GUARD_TEST_RUN", "true").lower()
    == "true"
)

PROTECTED_TAG = os.environ.get(
    "BAD_FILE_GUARD_PROTECTED_TAG",
    "Keep",
)

DANGEROUS_EXTENSIONS = {
    ".exe",
    ".com",
    ".bat",
    ".cmd",
    ".scr",
    ".pif",
    ".msi",
    ".msp",
    ".msix",
    ".ps1",
    ".ps1xml",
    ".psc1",
    ".psd1",
    ".psm1",
    ".vbs",
    ".vbe",
    ".js",
    ".jse",
    ".wsf",
    ".wsh",
    ".hta",
    ".cpl",
    ".jar",
    ".lnk",
    ".reg",
    ".scf",
    ".url",
    ".dll",
    ".sys",
    ".apk",
    ".desktop",
    ".sh",
    ".bash",
    ".zsh",
    ".fish",
    ".py",
    ".pyw",
}

TIMEOUT = 30


def qbit_login():
    session = requests.Session()

    response = session.post(
        f"{QBIT_URL}/api/v2/auth/login",
        data={
            "username": QBIT_USERNAME,
            "password": QBIT_PASSWORD,
        },
        timeout=TIMEOUT,
    )

    response.raise_for_status()

    body = response.text.strip()

    if response.status_code == 200 and body not in {"", "Ok."}:
        raise RuntimeError(
            f"Unexpected qBittorrent login response: {body!r}"
        )

    version = session.get(
        f"{QBIT_URL}/api/v2/app/version",
        timeout=TIMEOUT,
    )
    version.raise_for_status()

    return session, version.text.strip()


def arr_queue(app, base_url, api_key):
    response = requests.get(
        f"{base_url}/api/v3/queue",
        params={
            "page": 1,
            "pageSize": 1000,
            "includeUnknownSeriesItems": "true",
        },
        headers={
            "X-Api-Key": api_key,
        },
        timeout=TIMEOUT,
    )

    response.raise_for_status()

    records = response.json().get("records", [])
    result = {}

    for item in records:
        download_id = str(
            item.get("downloadId") or ""
        ).upper()

        queue_id = item.get("id")

        if not download_id or queue_id is None:
            continue

        result.setdefault(download_id, []).append(
            {
                "app": app,
                "base_url": base_url,
                "api_key": api_key,
                "queue_id": queue_id,
                "title": item.get("title", ""),
            }
        )

    return result


def get_tags(torrent):
    raw = torrent.get("tags") or ""

    if isinstance(raw, str):
        return {
            tag.strip()
            for tag in raw.split(",")
            if tag.strip()
        }

    if isinstance(raw, (list, tuple, set)):
        return {
            str(tag).strip()
            for tag in raw
            if str(tag).strip()
        }

    return set()


def get_qbit_files(session, torrent_hash):
    response = session.get(
        f"{QBIT_URL}/api/v2/torrents/files",
        params={
            "hash": torrent_hash.lower(),
        },
        timeout=TIMEOUT,
    )

    response.raise_for_status()
    return response.json()


def set_do_not_download(session, torrent_hash, file_index):
    response = session.post(
        f"{QBIT_URL}/api/v2/torrents/filePrio",
        data={
            "hash": torrent_hash.lower(),
            "id": file_index,
            "priority": 0,
        },
        timeout=TIMEOUT,
    )

    response.raise_for_status()


def remove_and_blocklist(record):
    response = requests.delete(
        (
            f"{record['base_url']}"
            f"/api/v3/queue/{record['queue_id']}"
        ),
        params={
            "removeFromClient": "true",
            "blocklist": "true",
        },
        headers={
            "X-Api-Key": record["api_key"],
        },
        timeout=TIMEOUT,
    )

    response.raise_for_status()


session, qbit_version = qbit_login()

sonarr = arr_queue(
    "Sonarr",
    SONARR_URL,
    SONARR_API_KEY,
)

radarr = arr_queue(
    "Radarr",
    RADARR_URL,
    RADARR_API_KEY,
)

managed = {}

for source in (sonarr, radarr):
    for download_id, records in source.items():
        managed.setdefault(
            download_id,
            [],
        ).extend(records)

response = session.get(
    f"{QBIT_URL}/api/v2/torrents/info",
    timeout=TIMEOUT,
)
response.raise_for_status()

torrents = response.json()

print("===== BAD FILE GUARD V2 =====")
print(f"TEST_RUN              : {TEST_RUN}")
print(f"qBittorrent           : {qbit_version}")
print(f"Managed Arr downloads : {len(managed)}")
print(f"qBittorrent torrents  : {len(torrents)}")
print(f"Protected tag         : {PROTECTED_TAG}")
print()

checked = 0
protected = 0
dangerous_torrents = 0
dangerous_files = 0
skip_actions = 0
blocklist_actions = 0

for torrent in torrents:
    torrent_hash = str(
        torrent.get("hash") or ""
    ).upper()

    if torrent_hash not in managed:
        continue

    checked += 1

    if PROTECTED_TAG in get_tags(torrent):
        protected += 1
        continue

    files = get_qbit_files(
        session,
        torrent_hash,
    )

    bad_files = []

    for file in files:
        path = str(file.get("name") or "")
        ext = PurePosixPath(path).suffix.lower()

        if ext in DANGEROUS_EXTENSIONS:
            bad_files.append(file)

    if not bad_files:
        continue

    active_files = [
        file
        for file in files
        if int(file.get("priority", 0)) > 0
    ]

    bad_active_files = [
        file
        for file in bad_files
        if int(file.get("priority", 0)) > 0
    ]

    dangerous_torrents += 1
    dangerous_files += len(bad_files)

    safe_active_files = [
        file
        for file in active_files
        if file not in bad_files
    ]

    bad_has_downloaded_data = any(
        float(file.get("progress", 0) or 0) > 0
        for file in bad_files
    )

    name = torrent.get(
        "name",
        torrent_hash,
    )

    print(f"FOUND | {name}")

    for file in bad_files:
        print(
            "  BAD | "
            f"{file.get('name')} | "
            f"progress="
            f"{float(file.get('progress', 0) or 0) * 100:.2f}%"
        )

    must_blocklist = (
        bad_has_downloaded_data
        or not safe_active_files
    )

    if must_blocklist:
        reason = (
            "dangerous file already has downloaded data"
            if bad_has_downloaded_data
            else "torrent has no safe active files"
        )

        records = managed[torrent_hash]

        if len(records) > 1:
            print(
                "  WARNING | multiple Arr queue records "
                f"share this hash: {len(records)}"
            )

        record = records[0]

        if TEST_RUN:
            print(
                "  WOULD BLOCKLIST RELEASE | "
                f"{record['app']} | {reason}"
            )
        else:
            remove_and_blocklist(record)
            print(
                "  BLOCKLISTED RELEASE | "
                f"{record['app']} | {reason}"
            )

        blocklist_actions += 1
        continue

    for file in bad_active_files:
        if TEST_RUN:
            print(
                "  WOULD SET DO-NOT-DOWNLOAD | "
                f"{file.get('name')}"
            )
        else:
            set_do_not_download(
                session,
                torrent_hash,
                file["index"],
            )
            print(
                "  SET DO-NOT-DOWNLOAD | "
                f"{file.get('name')}"
            )

        skip_actions += 1


print()
print("===== SUMMARY =====")
print(f"Managed torrents checked : {checked}")
print(f"Protected torrents skipped: {protected}")
print(f"Torrents with bad files  : {dangerous_torrents}")
print(f"Dangerous files found    : {dangerous_files}")

if TEST_RUN:
    print(f"Would skip bad files     : {skip_actions}")
    print(f"Would blocklist releases : {blocklist_actions}")
else:
    print(f"Bad files skipped        : {skip_actions}")
    print(f"Releases blocklisted     : {blocklist_actions}")
