"""Independent T−60 deadlines, using the existing indexing worker and credentials."""
import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser

MSK = timezone(timedelta(hours=3))


def local(epoch):
    return datetime.fromtimestamp(epoch, MSK).isoformat()


class Deadlines:
    def __init__(self):
        self.condition = threading.Condition()
        self.jobs = {}
        self.schedule = {}

    def observe(self, slug, starts, *, schedule=False):
        if not re.fullmatch('[a-z0-9_-]{1,120}', slug):
            return
        now = time.time()
        starts = {int(t) for t in starts if t > now}
        with self.condition:
            if schedule:
                if self.schedule.get(slug) == starts:
                    return
                self.schedule[slug] = starts
            elif self.schedule.get(slug):
                # An old page in the position cache must not undo a transfer.
                return
            for key in list(self.jobs):
                if key[0] == slug and key[1] not in starts:
                    del self.jobs[key]
            for start in sorted(starts):
                key = slug, start
                if key not in self.jobs:
                    self.jobs[key] = dict(due=start-3600, attempt=0)
                    print('TS_T60_ARM', slug, local(start-3600), 'start', local(start), flush=True)
            self.condition.notify_all()

    def claim(self, now):
        # Caller holds condition. Keep completed keys through start for deduplication.
        for key in list(self.jobs):
            if key[1] <= now:
                del self.jobs[key]
        for slug, times in list(self.schedule.items()):
            if not times or max(times) <= now:
                del self.schedule[slug]
        due, key = min(((j['due'], k) for k, j in self.jobs.items()), default=(now+300, None))
        if due > now:
            return None, min(300, due-now)
        job = self.jobs[key]
        job['due'] = float('inf')
        return key, job

    def current(self, key, job):
        with self.condition:
            return self.jobs.get(key) is job and time.time() < key[1]

    def worker(self, api):
        while api.enabled():
            with self.condition:
                key, job = self.claim(time.time())
                if key is None:
                    self.condition.wait(job)
                    continue
            try:
                again = check(api, self, key, job)
            except Exception as exc:
                print('TS_T60_RETRY', key[0], type(exc).__name__, flush=True)
                again = True
            if again and self.current(key, job):
                with self.condition:
                    n = job['attempt']
                    if n < 2:
                        job.update(attempt=n+1, due=time.time() + (60, 180)[n])
                        self.condition.notify_all()
                    else:
                        print('TS_T60_PENDING', key[0], local(key[1]), flush=True)


class PublicPage(HTMLParser):
    def __init__(self, raw, header):
        super().__init__()
        self.rules = [header]
        self.canonicals = []
        self.nodes = []
        self.state = None
        self.ld = self.bad = self.player = False
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == 'link' and 'canonical' in (d.get('rel') or '').lower().split():
            self.canonicals.append(d.get('href'))
        if tag == 'meta' and (d.get('name') or '').lower() in ('robots', 'googlebot', 'yandex'):
            self.rules.append(d.get('content') or '')
        if 'data-broadcast-status' in d:
            self.state = d['data-broadcast-status']
        if 'data-ts-ok-live' in d or 'data-ts-start-label' in d:
            self.state = 'live'
        if 'data-ts-prelive' in d or 'data-ts-watch' in d:
            self.player = True
        if tag == 'script':
            self.ld = d.get('type') == 'application/ld+json'

    def handle_endtag(self, tag):
        if tag == 'script':
            self.ld = False

    def handle_data(self, data):
        if self.ld:
            try:
                doc = json.loads(data)
                nodes = doc if isinstance(doc, list) else doc.get('@graph', [doc])
                self.nodes.extend(n for n in nodes if isinstance(n, dict))
            except (ValueError, TypeError, AttributeError):
                self.bad = True

    def issues(self, url):
        errors = set()
        if self.canonicals != [url]:
            errors.add('canonical')
        if re.search(r'\b(noindex|none)\b', ' '.join(self.rules), re.I):
            errors.add('robots')
        events = [n for n in self.nodes if n.get('@type') == 'SportsEvent']
        videos = [n for n in self.nodes if n.get('@type') == 'VideoObject']
        if self.bad or not events or not all(e.get('startDate') and e.get('endDate') for e in events):
            errors.add('schema')
        for event in events + videos:
            try:
                record = event if event.get('@type') == 'SportsEvent' else event['publication']
                start = datetime.fromisoformat(record['startDate'].replace('Z', '+00:00'))
                end = datetime.fromisoformat(record['endDate'].replace('Z', '+00:00'))
                if not start.tzinfo or not end.tzinfo or start >= end:
                    errors.add('dates')
            except (KeyError, ValueError, TypeError, AttributeError):
                errors.add('dates')
        if self.player and not videos:
            errors.add('missing_video')
        for video in videos:
            pub = video.get('publication')
            if not (all(video.get(k) for k in ('thumbnailUrl', 'embedUrl', 'uploadDate'))
                    and isinstance(pub, dict) and pub.get('@type') == 'BroadcastEvent'
                    and pub.get('startDate') and pub.get('endDate')):
                errors.add('video')
        return errors


def blockers(info):
    # Absence of impressions, sampled search results or a recent crawl is NOT an error.
    errors = set()
    if info.get('canonical_matches') is False:
        errors.add('canonical_conflict')
    if info.get('robots_state') == 'DISALLOWED' or info.get('indexing_state') in (
            'BLOCKED_BY_META_TAG', 'BLOCKED_BY_HTTP_HEADER'):
        errors.add('blocked')
    if info.get('fetch_state') in ('NOT_FOUND', 'ACCESS_DENIED', 'REDIRECT_ERROR', 'SERVER_ERROR'):
        errors.add('fetch')
    if info.get('excluded_url_status') in ('ROBOTS_TXT', 'META_NO_INDEX', 'HTTP_ERROR'):
        errors.add('excluded')
    return errors


def signal(slug, start, errors):
    # The repo is public. Keep all URLs, diagnostics and search data in Render logs.
    from first_match_2027 import deliver
    key = hashlib.sha256(f'{slug}:{start}'.encode()).hexdigest()
    print('TS_T60_REPAIR', key, slug, local(start), sorted(errors), flush=True)
    threading.Thread(target=deliver, args=(key, {'checked': local(time.time())}),
                     kwargs={'folder': 'seo-t60'}, daemon=True).start()


def needs_map_check(google, lastmod):
    if google.get('search_index') == 'not_confirmed':
        return True
    if google.get('search_index') != 'confirmed' or google.get('http') != 200:
        return False
    try:
        crawl, changed = (datetime.fromisoformat(x.replace('Z','+00:00'))
                          for x in (google['last_crawl'], lastmod))
        return bool(crawl.tzinfo and changed.tzinfo and crawl < changed)
    except (AttributeError, TypeError, KeyError, ValueError):
        return False


def check(api, planner, key, job):
    import requests
    slug, start = key
    url = api.RANK_SITE + slug
    print('TS_T60_BEGIN', slug, local(start), job['attempt'], 'late_s',
          max(0, int(time.time() - (start-3600))), flush=True)
    response = requests.get(url, timeout=(3, 7), allow_redirects=False,
                            headers={'Cache-Control': 'no-cache'})
    if not planner.current(key, job):
        return False
    errors = set()
    events = []
    if response.status_code == 200:
        raw = response.content.decode('utf-8', 'replace')
        page = PublicPage(raw, response.headers.get('X-Robots-Tag', ''))
        if page.state in ('live', 'ended', 'finished', 'cancelled', 'canceled'):
            print('TS_T60_SKIP', slug, page.state, flush=True)
            return False
        errors.update(page.issues(url))
        try:
            parsed = api.rank_parse(raw, slug)
            events = [e for e in parsed if int(e['start']) == start]
            if not events:
                planner.observe(slug, [e['start'] for e in parsed])
                if not planner.current(key, job):
                    return False
                errors.add('schedule_mismatch')
        except (ValueError, KeyError, TypeError, AttributeError):
            errors.add('event')
    else:
        errors.add('http_' + str(response.status_code))
    # Use already verified names only for analytics when the current page is broken.
    if not events:
        events = [e for e in api.RANK_TRACK.get(slug, {}).get('events', []) if int(e['start']) == start]
    retry = False
    with ThreadPoolExecutor(5) as pool:
        checks = {}
        for engine in api.SEARCH_ENGINES:
            if engine in job.get('index_ok', set()):
                continue
            if api.PRE_COOLDOWN.get(engine, 0) <= time.time():
                checks[engine] = pool.submit(api.read_pre_engine, url, engine)
            else:
                print('TS_T60_INDEX', slug, engine, 'cooldown', flush=True)
        done = job.setdefault('rank_ok', set())
        ranks = {e: pool.submit(api.match_positions, e, {slug: events}, checkpoint=True)
                 for e in api.SEARCH_ENGINES if e not in done and events and api.RANK_COOLDOWN.get(e, 0) <= time.time()}
        sitemap = pool.submit(api.read_watch_sitemap)
        google = job.get('google', {})
        for engine, task in checks.items():
            try:
                info = task.result()
                if engine == 'google':
                    google = info
                if info.get('http') in (401, 403, 429):
                    api.PRE_COOLDOWN[engine] = time.time() + 21600
                elif info.get('search_index') == 'unavailable':
                    retry = True
                issues = blockers(info)
                errors.update(engine+'_'+s for s in issues)
                if not issues and info.get('search_index') in ('confirmed','not_confirmed'):
                    job.setdefault('index_ok', set()).add(engine)
                    if engine == 'google':
                        job['google'] = info
                print('TS_T60_INDEX', slug, engine, json.dumps(info), flush=True)
            except Exception as exc:
                retry = True
                print('TS_T60_INDEX', slug, engine, type(exc).__name__, flush=True)
        for engine, task in ranks.items():
            try:
                task.result()
                done.add(engine)
            except Exception as exc:
                status = getattr(getattr(exc, 'response', None), 'status_code', 0)
                if status in (400, 401, 403, 429):
                    api.RANK_COOLDOWN[engine] = time.time()+3600
                else:
                    retry = True
                print('TS_T60_POSITION', slug, engine, 'unavailable', status, flush=True)
        for engine in set(api.SEARCH_ENGINES)-ranks.keys()-done:
            print('TS_T60_POSITION', slug, engine, 'cooldown' if events else 'missing_names', flush=True)
        urls = sitemap.result()
    if not planner.current(key, job):
        return False
    if not urls:
        retry = True
    elif url not in urls:
        errors.add('sitemap')
    elif not errors and not job.get('map_checked') and needs_map_check(google, urls[url]):
        # The existing worker validates canonical, robots and stale sitemap before PUT.
        api.refresh_public_map(url, urls[url])
        job['map_checked'] = True
    repeated = job.get('errors', set()) & errors
    job['errors'] = errors
    print('TS_T60_RESULT', slug, local(start), sorted(errors), 'retry', retry, flush=True)
    if repeated and not job.get('signalled'):
        signal(slug, start, repeated)
        job['signalled'] = True
    return retry or bool(errors - repeated)
