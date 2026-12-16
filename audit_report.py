"""Read-only runtime observation; no indexing API calls or state mutations."""
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

URL = r'https://tennis2025\.ru(?:/[A-Za-z0-9_-]+(?:\.xml)?)?/?'
COUNTERS = {'New submissions': 'accepted', 'Skipped URLs': 'skipped', 'Errors': 'errors',
            'Remaining daily limit': 'quota', 'Remaining quota': 'quota', 'Daily requests': 'daily_requests',
            'Deferred public reads': 'deferred', 'Temporary failures': 'temporary', 'Accessible URLs': 'accessible',
            'Discovered URLs': 'discovered', 'Previously accepted archive versions': 'archive_skips',
            'Missing pages (404/410)': 'missing', 'Blocked pages (403/456)': 'blocked'}


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def git(*args):
    return subprocess.check_output(['git', *args], text=True, stderr=subprocess.DEVNULL).strip()


def snapshot(engine, committed=False):
    names = ['indexing_state.json'] if engine == 'google' else ['yandex_indexing_state.json', 'yandex_read_queue.json']
    if not committed:
        return {name: digest(Path(name)) for name in names}
    result = {}
    for name in names:
        try:
            result[name] = hashlib.sha256(subprocess.check_output(['git', 'show', 'HEAD:'+name], stderr=subprocess.DEVNULL)).hexdigest()
        except subprocess.CalledProcessError:
            result[name] = None
    return result


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':'))+'\n', encoding='utf-8')
    temp.replace(path)


def capture(engine, target):
    report = {'v': 1, 'engine': engine, 'run_id': os.getenv('GITHUB_RUN_ID'),
              'attempt': os.getenv('GITHUB_RUN_ATTEMPT'), 'event': os.getenv('GITHUB_EVENT_NAME'),
              'trigger_sha': os.getenv('GITHUB_SHA'), 'source_sha': git('rev-parse', 'HEAD'),
              'started': now(), 'before': snapshot(engine, committed=True), 'counters': {}, 'events': [], 'warnings': []}
    pending = None
    for raw in sys.stdin:
        print(raw, end='', flush=True)
        line = raw.strip()
        c = report['counters']
        for label, key in COUNTERS.items():
            m = re.fullmatch(re.escape(label)+r':\s*(\d+)', line)
            if m:
                c[key] = int(m[1]); break
        m = re.fullmatch(r'HTTP 403 rechecks:\s*(\d+) recovered:\s*(\d+)', line)
        if m:
            c['rechecks'], c['recovered'] = map(int, m.groups())
        m = re.fullmatch(r'Video audit: pages (\d+) known players (\d+) VideoObjects (\d+) unmatched players (\d+) invalid JSON-LD (\d+)', line)
        if m:
            c.update(zip(('video_pages', 'players', 'video_objects', 'unmatched_players', 'invalid_jsonld'), map(int, m.groups())))
        m = re.fullmatch(r'Sitemap parsed; (?:URL entries|recent URL candidates):\s*(\d+)', line)
        if m:
            c['sitemap_count'] = int(m[1])
        m = re.fullmatch(r'Priority:\s*\d+\s+('+URL+r')', line)
        if m:
            pending = m[1]
        m = re.fullmatch(r'(?:(Google API|IndexNow API):\s*)?([2345]\d\d)\s+('+URL+r')', line)
        if m and (m[1] or engine == 'yandex'):
            report['events'].append({'at': now(), 'kind': m[1] or 'Yandex API', 'http': int(m[2]), 'url': m[3]})
            pending = None
        if pending and re.match(r'^(?:API request error|Request error):', line):
            report['events'].append({'at': now(), 'kind': 'request_error', 'url': pending, 'http': None})
            pending = None
        m = re.match(r'^(?:HTTP (?:403|404|410|456)(?! rechecks:)|::error::Access blocked:|::warning::DEFERRED READ|DEFERRED READ|RECOVERED READ|Recovered HTTP 200|Deferred until next run:|Network error:|Request error:|API request error:|Sitemap XML error:|Skipped missing page:|Missing page:|IndexNow unavailable|IndexNow key file not verified|IndexNow awaiting key verification|Authorization or quota error:|Daily quota exhausted)', line)
        if m:
            report['warnings'].append({'kind': m[0], 'urls': re.findall(URL, line)})
        elif line.startswith(('::warning::', '::error::', 'ERROR:')):
            # Only fixed category names and canonical public URLs, never arbitrary response bodies.
            categories = ['embedUrl', 'thumbnailUrl', 'uploadDate', 'endDate', 'startDate', 'JSON-LD', 'VideoObject',
                          'BroadcastEvent', 'PARTIAL COVERAGE', 'homepage', 'sitemap', 'public access', 'quota', 'accessible']
            kinds = [k for k in categories if k.lower() in line.lower()]
            report['warnings'].append({'kind': 'error' if not line.startswith('::warning::') else 'warning', 'fields': kinds, 'urls': re.findall(URL, line)})
    report['finished'] = now()
    report['after'] = snapshot(engine)
    write_json(target, report)


def publish(engine, captured, output):
    source = Path(captured)
    report = json.loads(source.read_text()) if source.is_file() else {
        'v': 1, 'engine': engine, 'run_id': os.getenv('GITHUB_RUN_ID'),
        'attempt': os.getenv('GITHUB_RUN_ATTEMPT'), 'event': os.getenv('GITHUB_EVENT_NAME'),
        'trigger_sha': os.getenv('GITHUB_SHA'), 'finished': now(), 'counters': {}, 'events': [], 'warnings': []}
    report['send_outcome'] = os.getenv('AUDIT_SEND_OUTCOME')
    report['history_outcome'] = os.getenv('AUDIT_HISTORY_OUTCOME')
    report['history_sha'] = git('rev-parse', 'HEAD')
    report['history_blob_match'] = {}
    for name, digest_value in snapshot(engine).items():
        try:
            blob = subprocess.check_output(['git', 'show', 'HEAD:'+name], stderr=subprocess.DEVNULL)
            match = hashlib.sha256(blob).hexdigest() == digest_value
        except subprocess.CalledProcessError:
            match = digest_value is None
        report['history_blob_match'][name] = match
    required = {'accepted', 'errors', 'quota'} | ({'deferred'} if engine == 'yandex' else set())
    accepted = sum(e.get('http') == (200 if engine == 'google' else 202) for e in report['events'] if e['kind'] != 'IndexNow API')
    report['complete'] = bool(source.is_file() and required <= report['counters'].keys() and accepted == report['counters'].get('accepted') and report['history_outcome'] == 'success' and all(report['history_blob_match'].values()))
    report['published_at'] = now()
    dest = Path(output)
    data = json.loads(dest.read_text()) if dest.is_file() else {'v': 1, 'engine': engine, 'runs': []}
    if data.get('v') != 1 or data.get('engine') != engine or not isinstance(data.get('runs'), list):
        raise ValueError('Unexpected audit journal schema')
    cutoff = (datetime.now(timezone.utc)-timedelta(days=4)).isoformat()
    key = (report['run_id'], report['attempt'])
    data['runs'] = [r for r in data['runs'] if (r['run_id'], r['attempt']) != key and r.get('published_at', '') >= cutoff]
    data['runs'].append(report)
    data['runs'] = sorted(data['runs'], key=lambda r:r['published_at'])[-1400:]
    write_json(dest, data)


if __name__ == '__main__':
    mode, engine, *paths = sys.argv[1:]
    if engine not in ('google', 'yandex'):
        raise ValueError('Unknown engine')
    if mode == 'capture':
        capture(engine, *paths)
    elif mode == 'publish':
        publish(engine, *paths)
    else:
        raise ValueError('Unknown mode')
