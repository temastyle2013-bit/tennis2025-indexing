import os
import json
import hashlib
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urljoin, urlparse

BASE = "https://tennis2025.ru"
API = "https://indexing.googleapis.com/v3/urlNotifications:publish"
STATE = "indexing_state.json"
TOKEN = os.environ["GOOGLE_ACCESS_TOKEN"]
LIMIT = 150

session = requests.Session()
session.headers["User-Agent"] = "Tennis2025-Indexing/1.0"

try:
    with open(STATE) as f:
        state = json.load(f)
except FileNotFoundError:
    state = {"pages": {}, "count": 0, "day": ""}

today = datetime.now(
    ZoneInfo("America/Los_Angeles")
).date().isoformat()

if state["day"] != today:
    state["day"] = today
    state["count"] = 0

def save():
    with open(STATE, "w") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)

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
    return name in ([types] if isinstance(types, str) else types)

home = session.get(BASE, timeout=25)
home.raise_for_status()
soup = BeautifulSoup(home.text, "html.parser")

urls = set()

for a in soup.find_all("a", href=True):
    url = urljoin(BASE, a["href"])
    p = urlparse(url)
    if p.scheme == "https" and p.netloc == "tennis2025.ru":
        if p.path.strip("/"):
            urls.add(BASE + p.path)

print("Discovered URLs:", len(urls))

for url in sorted(urls):
    if state["count"] >= LIMIT:
        print("Daily limit reached")
        break

    try:
        r = session.get(url, timeout=20)
        if r.status_code != 200 or r.url != url:
            continue

        page = BeautifulSoup(r.text, "html.parser")

        if any(
            "noindex" in m.get("content", "").lower()
            for m in page.find_all("meta")
            if m.get("name", "").lower() in ("robots", "googlebot")
        ):
            continue

        videos = []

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

                for event in nodes(video.get("publication", [])):
                    if not has_type(event, "BroadcastEvent"):
                        continue
                    if event.get("isLiveBroadcast") is not True:
                        continue
                    if not video.get("embedUrl") or not event.get("startDate"):
                        continue

                    end = event.get("endDate")
                    if end:
                        end_time = datetime.fromisoformat(
                            end.replace("Z", "+00:00")
                        )
                        if end_time <= datetime.now(end_time.tzinfo):
                            continue

                    videos.append(video)
                    break

        if not videos:
            continue

        fingerprint = hashlib.sha256(
            json.dumps(
                videos, sort_keys=True
            ).encode()
        ).hexdigest()

        if state["pages"].get(url) == fingerprint:
            continue

        state["count"] += 1
        save()

        result = requests.post(
            API,
            headers={"Authorization": "Bearer " + TOKEN},
            json={"url": url, "type": "URL_UPDATED"},
            timeout=30
        )

        print(result.status_code, url)

        if result.status_code == 200:
            state["pages"][url] = fingerprint
            save()
        elif result.status_code in (401, 403, 429):
            print("API authorization or quota error")
            raise SystemExit(1)

    except requests.RequestException as e:
        print("Request error:", url, str(e))

save()
print("Daily requests:", state["count"])

