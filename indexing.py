
import os
import re
import json
import hashlib
import time
import requests
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from collections import Counter
from datetime import datetime, timezone
from html import unescape
from zoneinfo import ZoneInfo
from urllib.parse import parse_qs, urljoin, urlparse
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from archive_history import remember, repeat, seed_google, seed_from_evidence

BASE = "https://tennis2025.ru"
API = "https://indexing.googleapis.com/v3/urlNotifications:publish"
STATE = "indexing_state.json"
TOKEN = os.environ["GOOGLE_ACCESS_TOKEN"]

LIMIT = 150
MAX_PAGES = 60
MAX_403_RECHECKS = 3
rechecks = recovered = 0
video_audit = Counter()

session = requests.Session()
session.headers["User-Agent"] = "Tennis2025-Indexing/3.0"

retry = Retry(
    total=2,
    connect=2,
    read=2,
    backoff_factor=1,
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET"],
    respect_retry_after_header=True,
    raise_on_status=False
)

session.mount("https://", HTTPAdapter(max_retries=retry))

try:
    with open(STATE, encoding="utf-8") as f:
        state = json.load(f)
except FileNotFoundError:
    state = {"pages": {}, "count": 0, "day": ""}

state.setdefault("pages", {})
state.setdefault("count", 0)
state.setdefault("day", "")
archive_history = seed_google(state)
for warning in seed_from_evidence(archive_history, "google"):
    print("::warning::Archive seed:", warning)

today = datetime.now(
    ZoneInfo("America/Los_Angeles")
).date().isoformat()

if state["day"] != today:
    state["day"] = today
    state["count"] = 0


def save():
    with open(STATE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(STATE + ".tmp", STATE)


def nodes(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from nodes(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from nodes(value)


def has_type(obj, name):
    types = obj.get("@type", [])
    if isinstance(types, str):
        types = [types]
    return isinstance(types, list) and name in types


def parse_date(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
        if dt.tzinfo is None:
            return None
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def normalize(url):
    p = urlparse(urljoin(BASE, url))
    if p.scheme != "https":
        return None
    if p.netloc != "tennis2025.ru":
        return None
    if not p.path.strip("/"):
        return None
    return BASE + p.path


def fetch(url):
    global rechecks, recovered
    try:
        # Pace reads on tennis2025.ru. Never replay a Google API notification.
        time.sleep(0.5)
        response = session.get(url, timeout=(5, 15))
        if (response.status_code == 403 and rechecks < MAX_403_RECHECKS
                and response.url.rstrip("/") == url.rstrip("/")
                and "Retry-After" not in response.headers):
            rechecks += 1
            print("HTTP 403, rechecking once after 12s:", url)
            time.sleep(12)
            response = session.get(url, timeout=(5, 15))
            if response.status_code == 200 and response.url.rstrip("/") == url.rstrip("/"):
                recovered += 1
                print("Recovered HTTP 200:", url)

        if response.status_code != 200:
            print("HTTP", response.status_code, url)

        return response

    except requests.RequestException as e:
        print("Network error:", url, str(e))
        return None


def discover_sitemap():
    print("Checking public sitemap.xml")

    response = fetch(BASE + "/sitemap.xml")

    if response is None or response.status_code != 200:
        return []

    try:
        root = ET.fromstring(response.content)
    except ET.ParseError as e:
        print("Sitemap XML error:", str(e))
        return []

    entries = []

    for item in root.findall("{*}url"):
        loc = item.findtext("{*}loc")
        modified = item.findtext("{*}lastmod", "")

        if not loc:
            continue

        url = normalize(loc)

        if url:
            entries.append((modified, url))

    print("Sitemap parsed; URL entries:", len(entries))
    entries.sort(reverse=True)

    return list(dict.fromkeys(
        url for _, url in entries
    ))[:MAX_PAGES]


def discover_urls():
    home = fetch(BASE)

    if home is not None and home.status_code == 200:
        soup = BeautifulSoup(home.text, "html.parser")
        urls = []

        # Prioritize match links in the schedule.
        for a in soup.select(".ts-match a.ts-link[href]"):
            url = normalize(a["href"])
            if url:
                urls.append(url)

        if not urls:
            for a in soup.find_all("a", href=True):
                url = normalize(a["href"])
                if url:
                    urls.append(url)

        if urls:
            recent = discover_sitemap()
            if recent:
                print("Source: homepage + recent sitemap")
            else:
                print("::warning::No usable sitemap.xml URLs. Checking homepage links only.")
            return list(dict.fromkeys(urls + recent))[:MAX_PAGES]

    print("::warning::No usable homepage links. Trying sitemap.xml.")

    urls = discover_sitemap()

    if urls:
        print("Source: sitemap.xml")

    return urls


def is_noindex(response, page):
    robots = response.headers.get(
        "X-Robots-Tag", ""
    ).lower()

    if "noindex" in robots or "none" in robots:
        return True

    for meta in page.find_all("meta"):
        name = meta.get("name", "").lower()
        content = meta.get("content", "").lower()
        directives = [
            x.strip() for x in content.split(",")
        ]

        if name in ("robots", "googlebot"):
            if "noindex" in content or "none" in directives:
                return True

    return False


def player_id(src):
    """Match known embeds by media ID without logging query tokens or following links."""
    if not isinstance(src, str):
        return None
    try:
        parsed = urlparse(unescape(src.strip()))
        host = (parsed.hostname or "").removeprefix("www.")
    except ValueError:
        return None
    parts = parsed.path.strip("/").split("/")
    if not parts[-1] or parsed.scheme not in ("", "https", "http"):
        return None
    if host in ("ok.ru", "m.ok.ru", "odnoklassniki.ru") and parts[:-1] == ["videoembed"]:
        return ("OK", parts[-1])
    if host == "rutube.ru" and parts[:-1] == ["play", "embed"]:
        return ("RUTUBE", parts[-1])
    if host in ("vk.com", "vkvideo.ru", "vk.ru") and parts == ["video_ext.php"]:
        args = parse_qs(parsed.query)
        if args.get("oid") and args.get("id"):
            return ("VK", args["oid"][0], args["id"][0])
    return None


def find_videos(page, url, known=False):
    videos = []
    phases = set()
    now = datetime.now(timezone.utc)
    frames = {}
    declared = Counter()
    number = 0
    for index, frame in enumerate(page.find_all("iframe"), 1):
        for attr in ("src", "data-src", "data-original"):
            key = player_id(frame.get(attr))
            if key:
                frames.setdefault(key, index)
                break
    video_audit["players"] += len(frames)
    video_audit["pages"] += 1

    for script in page.find_all("script"):
        if str(script.get("type", "")).split(";")[0].strip().lower() != "application/ld+json":
            continue
        try:
            data = json.loads(script.get_text())
        except (ValueError, RecursionError):
            print("::warning::Invalid JSON-LD:", url)
            video_audit["invalid_json"] += 1
            continue

        for video in nodes(data):
            if not has_type(video, "VideoObject"):
                continue
            if "@id" in video and set(video) <= {"@type", "@id", "@context"}:
                continue
            video_audit["objects"] += 1
            number += 1
            label = f"{url} (VideoObject {number})"
            key = player_id(video.get("embedUrl"))
            if key:
                declared[key] += 1
                if declared[key] > 1:
                    print("::warning::Duplicate VideoObject for", key[0], label)
                if frames and key not in frames:
                    print("::warning::Check embedUrl against iframe:", key[0], label)
            if not video.get("description"):
                print("::notice::Review VideoObject description:", label)
            if not video.get("embedUrl"):
                if not video.get("contentUrl") or frames:
                    print("::warning::Check missing VideoObject embedUrl:", label)
            if key in frames and not video.get("publication"):
                print("::notice::Review publication if this is a live stream:", label)

            missing = [field for field in ("name", "thumbnailUrl", "uploadDate")
                       if not video.get(field)]
            if missing:
                print("::warning::Incomplete VideoObject:", label, "missing", ", ".join(missing))
            uploaded = parse_date(video.get("uploadDate"))
            if video.get("uploadDate") and uploaded is None:
                print("::warning::Check VideoObject uploadDate and timezone:", label)

            eligible = False
            for event in nodes(video.get("publication", [])):
                if not has_type(event, "BroadcastEvent"):
                    continue

                # A previously submitted broadcast may explicitly close with false.
                terminal = parse_date(event.get("endDate")) if event.get("endDate") else None
                closed = (known and event.get("isLiveBroadcast") is False and terminal
                          and terminal <= now and page.select_one('section[data-broadcast-status="ended"]') is not None)
                if event.get("isLiveBroadcast") is not True and not closed:
                    if not isinstance(event.get("isLiveBroadcast"), bool):
                        print("::warning::Check BroadcastEvent isLiveBroadcast:", label)
                    continue

                start = parse_date(event.get("startDate"))

                if start is None:
                    print("::warning::Missing or invalid BroadcastEvent startDate:", label)
                    continue

                end = parse_date(event.get("endDate"))

                if event.get("endDate") and end is None:
                    print("::warning::Invalid BroadcastEvent endDate:", label)
                    continue

                if end and end <= start:
                    print("::warning::BroadcastEvent ends before or at startDate:", label)
                    continue
                if end and end <= now and (not known or (now - end).total_seconds() > 86400):
                    continue

                # Avoid resubmitting old broadcasts
                # without a specified end time.
                if not end:
                    print("::warning::Missing BroadcastEvent endDate:", label)
                    if (now - start).total_seconds() > 86400:
                        continue

                if (missing or uploaded is None or not video.get("embedUrl")
                        or end is None or (frames and key not in frames)):
                    continue
                eligible = True
                phases.add("ended" if end and end <= now else
                           "upcoming" if start > now else "live")
            if eligible:
                videos.append(video)

    for key, index in frames.items():
        if key not in declared:
            video_audit["unmatched"] += 1
            print("::warning::No matching JSON-LD VideoObject.embedUrl for",
                  key[0], "iframe", index, url)
    phase = next((s for s in ("live", "upcoming", "ended") if s in phases), None)
    return videos, phase


def main():
    print("Tennis2025 Google Indexing v3.2")

    target = os.environ.get("TENNIS2025_TARGET_URL", "").strip()
    if target:
        if not re.fullmatch(r"https://tennis2025\.ru/[a-z0-9_-]{1,120}", target):
            raise ValueError("Invalid targeted match URL")
        urls = [target]
        print("Targeted publication:", target)
    else:
        urls = discover_urls()

    print("Discovered URLs:", len(urls))

    if not urls:
        print("ERROR: No accessible URL source")
        return 1

    sent = 0
    skipped = 0
    missing = 0
    blocked = 0
    temporary = 0
    errors = 0
    accessible = 0
    archive_repeats = 0

    pending = []
    for url in urls:

        response = fetch(url)

        if response is None:
            temporary += 1
            continue

        status = response.status_code

        if status in (404, 410):
            missing += 1
            skipped += 1
            print("Skipped missing page:", url)
            continue

        if status in (403, 456):
            blocked += 1
            print("::error::Access blocked:", status, url)
            continue

        if status in (429, 500, 502, 503, 504):
            temporary += 1
            print("Deferred until next run:", url)
            continue

        if status != 200:
            errors += 1
            continue

        accessible += 1

        if response.url != url:
            skipped += 1
            continue

        page = BeautifulSoup(
            response.text, "html.parser"
        )

        if is_noindex(response, page):
            skipped += 1
            continue

        canonical = page.find("link", rel="canonical", href=True)
        if canonical and urljoin(url, canonical["href"]).rstrip("/") != url.rstrip("/"):
            skipped += 1
            continue
        known = url in state["pages"]
        videos, status = find_videos(page, url, known)

        if not videos:
            skipped += 1
            continue

        fingerprint = hashlib.sha256(
            json.dumps(
                videos,
                sort_keys=True,
                ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()

        # Only a verified pre-match checkpoint changes the upcoming digest.
        checkpoint = page.select_one('p[data-ts-fresh^="hour:"]')
        if status == "upcoming" and checkpoint:
            key = checkpoint["data-ts-fresh"]
            if re.fullmatch(r"hour:\d{2}:\d{2}-\d{8}", key):
                fingerprint = hashlib.sha256((fingerprint + "\n" + key).encode()).hexdigest()

        # A visible dated watch-page update can leave the video ID unchanged.
        # Limit the extra notification to the scheduled version, before T-60.
        if (status == "upcoming" and not checkpoint and
                re.fullmatch(r"https://tennis2025\.ru/[a-z0-9_-]+_2027_0201",url) and
                page.select_one('nav[data-ts-programme="20270102"] a[href]') and
                len(page.select("h1"))==1 and "2 января 2027" in page.h1.get_text(" ",strip=True)):
            fingerprint = hashlib.sha256((fingerprint + "\nprogramme:20270102").encode()).hexdigest()

        # Use the shared main-branch digest when the sync wrapper is a no-op.
        # Keep the legacy signature for an actual runtime player URL rewrite.
        sync = page.find("script", id="ts-video-url-sync-v1")
        legacy = None
        if sync and sync.string and "v.embedUrl" in sync.string:
            legacy = hashlib.sha256((fingerprint + "\n" + sync.string.strip()).encode("utf-8")).hexdigest()
            if any("autoplay=0" in f.get("src", "") for f in page.select("template[data-ts-stream] iframe[src]")):
                fingerprint = legacy
        prefix = "" if status == "live" else status + ":"
        fingerprint = prefix + fingerprint
        saved = state["pages"].get(url)
        if saved == fingerprint or (legacy and saved == prefix + legacy):
            print("Already submitted:", url)
            skipped += 1
            continue
        # Ended broadcasts are only eligible for 24 hours. A stale cached version
        # can alternate with the current one. Never suppress a live transition.
        if (status == "ended" and repeat(archive_history, "google", url,
                                        state["pages"].get(url), fingerprint)):
            print("Skipped previously accepted archive version:", url)
            skipped += 1
            archive_repeats += 1
            continue

        priority = {"live": 0, "upcoming": 1, "ended": 2}[status]
        pending.append((priority, known, url, fingerprint))

    for priority, _, url, fingerprint in sorted(pending, key=lambda x: x[:2]):
        if state["count"] >= LIMIT:
            print("Daily limit reached")
            break
        print("Priority:", priority, url)
        state["count"] += 1
        save()

        try:
            result = requests.post(
                API,
                headers={
                    "Authorization": "Bearer " + TOKEN,
                    "Content-Type": "application/json"
                },
                json={
                    "url": url,
                    "type": "URL_UPDATED"
                },
                timeout=30
            )

            print("Google API:", result.status_code, url)

            if result.status_code == 200:
                # Preserve the publish receipt without another request or retry.
                try:
                    doc = result.json()
                    item = doc.get("urlNotificationMetadata", doc)
                    event = item.get("latestUpdate", {})
                    stamp = event.get("notifyTime", "")
                    if (item.get("url") == url and event.get("url", url) == url
                            and event.get("type") == "URL_UPDATED"
                            and re.fullmatch(r"[0-9T:.+Z-]{19,40}", stamp)
                            and datetime.fromisoformat(stamp.replace("Z", "+00:00")).tzinfo):
                        print("Google receipt:", url, stamp)
                except (ValueError, TypeError, AttributeError):
                    pass
                previous = state["pages"].get(url, "")
                if priority == 2 and previous.startswith("ended:"):
                    state.setdefault("previous_ended", {})[url] = previous
                else:
                    state.get("previous_ended", {}).pop(url, None)
                state["pages"][url] = fingerprint
                remember(archive_history, "google", url, fingerprint)
                sent += 1
                save()

            elif result.status_code in (401, 403, 429):
                print("::error::API authorization or quota error:", result.status_code)
                errors += 1
                break

            elif result.status_code in (500, 502, 503, 504):
                temporary += 1
                print("API temporarily unavailable")
                break

            else:
                errors += 1
                print("API error:", result.text[:500])

        except requests.RequestException as e:
            temporary += 1
            print("API request error:", str(e))
            break

    errors += blocked + temporary
    print("----------------------------")
    print("New submissions:", sent)
    print("Accessible URLs:", accessible)
    print("Video audit: pages", video_audit["pages"], "known players", video_audit["players"],
          "VideoObjects", video_audit["objects"], "unmatched players", video_audit["unmatched"],
          "invalid JSON-LD", video_audit["invalid_json"])
    print("Skipped URLs:", skipped)
    print("Previously accepted archive versions:", archive_repeats)
    print("Missing pages (404/410):", missing)
    print("HTTP 403 rechecks:", rechecks, "recovered:", recovered)
    print("Blocked pages (403/456):", blocked)
    print("Temporary failures:", temporary)
    print("Errors:", errors)
    print("Daily requests:", state["count"])
    print("Remaining daily limit:", LIMIT - state["count"])

    if accessible == 0 and (blocked or temporary):
        print("ERROR: No match pages accessible")
        return 1

    return 1 if errors else 0


if __name__ == "__main__":
    try:
        exit_code = main()
    finally:
        save()

    raise SystemExit(exit_code)

