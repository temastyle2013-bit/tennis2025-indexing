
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
session.headers["User-Agent"] = "Tennis2025-Indexing/2.0"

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
        response = session.get(url, timeout=(5, 15))

        if response.status_code != 200:
            print("HTTP", response.status_code, url)
            return None

        return response

    except requests.RequestException as e:
        print("Network error:", url, str(e))
        return None


def discover_sitemap():
    print("Checking sitemap fallback")

    response = fetch(BASE + "/sitemap.xml")

    if response is None:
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

    entries.sort(reverse=True)

    return list(dict.fromkeys(
        url for _, url in entries
    ))[:MAX_PAGES]


def discover_urls():
    home = fetch(BASE)

    if home is not None:
        soup = BeautifulSoup(home.text, "html.parser")
        urls = set()

        for a in soup.find_all("a", href=True):
            url = normalize(a["href"])
            if url:
                urls.add(url)

        if urls:
            print("Source: homepage")
            return sorted(urls)[:MAX_PAGES]

    print("Homepage unavailable; trying sitemap")

    urls = discover_sitemap()

    if urls:
        print("Source: sitemap.xml")

    return urls


def is_noindex(response, page):
    if "noindex" in response.headers.get(
        "X-Robots-Tag", ""
    ).lower():
        return True

    for meta in page.find_all("meta"):
        name = meta.get("name", "").lower()
        content = meta.get("content", "").lower()

        if name in ("robots", "googlebot"):
            if "noindex" in content or "none" in content.split(","):
                return True

    return False


def find_videos(page):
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

                if end and end <= now:
                    continue

                if end and end <= start:
                    continue

                videos.append(video)
                break

    return videos


def main():
    urls = discover_urls()

    print("Discovered URLs:", len(urls))

    if not urls:
        print("ERROR: No accessible URL source")
        return 1

    sent = 0
    skipped = 0
    errors = 0

    for url in urls:

        if state["count"] >= LIMIT:
            print("Daily limit reached")
            break

        response = fetch(url)

        if response is None:
            errors += 1
            continue

        if response.url != url:
            skipped += 1
            continue

        page = BeautifulSoup(
            response.text, "html.parser"
        )

        if is_noindex(response, page):
            skipped += 1
            continue

        videos = find_videos(page)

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

        if state["pages"].get(url) == fingerprint:
            print("Already submitted:", url)
            skipped += 1
            continue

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

            print(result.status_code, url)

            if result.status_code == 200:
                state["pages"][url] = fingerprint
                sent += 1
                save()

            elif result.status_code in (401, 403, 429):
                print("API authorization or quota error")
                print(result.text[:500])
                return 1

            else:
                errors += 1
                print("API error:", result.text[:500])

        except requests.RequestException as e:
            errors += 1
            print("API request error:", str(e))

    print("----------------------------")
    print("New submissions:", sent)
    print("Skipped URLs:", skipped)
    print("Errors:", errors)
    print("Daily requests:", state["count"])

    return 1 if errors else 0


if __name__ == "__main__":
    try:
        exit_code = main()
    finally:
        save()

    raise SystemExit(exit_code)
