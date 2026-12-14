
import os
import json
import hashlib
import requests
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from urllib.parse import urljoin, urlparse
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE = "https://tennis2025.ru"
API = "https://indexing.googleapis.com/v3/urlNotifications:publish"
STATE = "indexing_state.json"
TOKEN = os.environ["GOOGLE_ACCESS_TOKEN"]

LIMIT = 150
MAX_PAGES = 60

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
    try:
        response = session.get(
            url, timeout=(5, 15)
        )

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
            print("Source: homepage")
            recent = discover_sitemap()
            return list(dict.fromkeys(urls + recent))[:MAX_PAGES]

    print("Homepage unavailable; trying sitemap")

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


def find_videos(page, known=False):
    videos = []
    now = datetime.now(timezone.utc)

    for script in page.find_all(
        "script", type="application/ld+json"
    ):
        try:
            data = json.loads(script.get_text())
        except ValueError:
            continue

        for video in nodes(data):
            if not has_type(video, "VideoObject"):
                continue

            if not video.get("embedUrl"):
                continue

            if not all(video.get(field) for field in ("name", "thumbnailUrl", "uploadDate")):
                print("Skipped incomplete VideoObject")
                continue
            if parse_date(video.get("uploadDate")) is None:
                continue

            for event in nodes(video.get("publication", [])):
                if not has_type(event, "BroadcastEvent"):
                    continue

                if event.get("isLiveBroadcast") is not True:
                    continue

                start = parse_date(event.get("startDate"))

                if start is None:
                    continue

                end = parse_date(event.get("endDate"))

                if event.get("endDate") and end is None:
                    continue

                if end and end <= now and (not known or (now - end).total_seconds() > 86400):
                    continue

                if end and end <= start:
                    continue

                # Avoid resubmitting old broadcasts
                # without a specified end time.
                if not end and (now - start).total_seconds() > 86400:
                    continue

                videos.append(video)
                break

    return videos


def main():
    print("Tennis2025 Google Indexing v3.0")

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

    pending = []
    for url in urls:

        if state["count"] >= LIMIT:
            print("Daily limit reached")
            break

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
            print("Access blocked:", status, url)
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
        videos = find_videos(page, known)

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

        now = datetime.now(timezone.utc)
        def phase(event):
            start = parse_date(event.get("startDate"))
            end = parse_date(event.get("endDate"))
            if end and end <= now:
                return "ended"
            return "upcoming" if start and start > now else "live"

        phases = {phase(e) for v in videos for e in nodes(v.get("publication", []))
                  if has_type(e, "BroadcastEvent")}
        status = next(s for s in ("live", "upcoming", "ended") if s in phases)
        if status != "live":
            fingerprint = status + ":" + fingerprint
        if state["pages"].get(url) == fingerprint:
            print("Already submitted:", url)
            skipped += 1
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
                state["pages"][url] = fingerprint
                sent += 1
                save()

            elif result.status_code in (401, 403, 429):
                print("API authorization or quota error")
                print(result.text[:500])
                return 1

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

    print("----------------------------")
    print("New submissions:", sent)
    print("Accessible URLs:", accessible)
    print("Skipped URLs:", skipped)
    print("Missing pages (404/410):", missing)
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
