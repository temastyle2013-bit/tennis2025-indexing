"""Emit create-only signals on the existing notification branch."""
import base64
import json
import os
import re
import threading
import time
from datetime import datetime, timezone, timedelta

SITE = 'https://tennis2025.ru/'
BRANCH = 'draw-notifications-2027'
ROOT = 'https://api.github.com/repos/temastyle2013-bit/tennis2025-indexing/contents/'
MSK = timezone(timedelta(hours=3))
LOCK = threading.Lock()
seen = set()


def deliver(kind, record, *, folder='first-match-2027'):
    import requests
    if folder == 'seo-t60':
        if not re.fullmatch('[a-f0-9]{64}', kind) or set(record) != {'checked'}:
            raise ValueError('invalid checkpoint')
        label = 'TS_T60_SIGNAL'
    elif folder == 'first-match-2027' and kind in ('test', 'live'):
        label = 'MATCH27'
    else:
        raise ValueError('invalid notification')
    endpoint = ROOT + folder + '/' + kind + '.json'
    opts = dict(headers={'Authorization': 'Bearer ' + os.environ['INDEXING_GIT_TOKEN']},
                timeout=10, allow_redirects=False)
    body = base64.b64encode(json.dumps(record, sort_keys=True).encode()).decode()
    # Create only. Never replace an earlier signal, including on concurrent starts.
    for delay in (0, 3, 10, 30, 90, 300, 600):
        try:
            if delay:
                time.sleep(delay)
            current = requests.get(endpoint, params={'ref': BRANCH}, **opts)
            if current.status_code == 200:
                print(label, 'exists', kind, flush=True)
                return
            if current.status_code != 404:
                raise ValueError(current.status_code)
            result = requests.put(endpoint, json=dict(branch=BRANCH, content=body,
                message=label+' '+kind+' [skip ci] [skip actions] [skip render]'), **opts)
            if result.status_code == 201:
                print(label, 'sent', kind, result.json()['commit']['sha'], record['checked'], flush=True)
                return
            print(label, 'pending', kind, result.status_code, flush=True)
        except Exception as exc:
            print(label, 'retry', kind, type(exc).__name__, flush=True)
    with LOCK:
        seen.discard(kind)


def notify(url, start=None, *, test=False):
    if not isinstance(url, str) or not re.fullmatch(re.escape(SITE)+r'[a-z0-9_-]{1,120}', url):
        return
    if start is None:
        if not re.search(r'_2027_[0-9]{4}$', url):
            return
    elif not start.tzinfo or start.astimezone(MSK).year != 2027:
        return
    kind = 'test' if test else 'live'
    with LOCK:
        if kind in seen:
            return
        data = dict(test=test, checked=datetime.now(MSK).isoformat(),
                    url=None if test else url, slug=url[len(SITE):])
        seen.add(kind)
        try:
            threading.Thread(target=deliver, args=(kind, data), daemon=True).start()
        except Exception:
            seen.discard(kind)
            print('MATCH27 thread unavailable', kind, flush=True)
