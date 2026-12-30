"""Offline regression tests. No credentials, real subprocesses or HTTP required."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import inspect_index as reader
import render_index as service

URL = 'https://tennis2025.ru/test'
REV = {'google': 'g', 'yandex': 'y'}
EVENT = '2026-12-22T12:00:00Z'
FRESH = '2026-12-22T15:00:00+03:00'
GOOGLE = dict(engine='google', search_index='confirmed', canonical_matches=True, last_crawl=FRESH)
SAMPLE = dict(engine='yandex', checked_at=EVENT,
              **reader.yandex_result([dict(url=URL, last_access=FRESH)], URL))
MISS = dict(engine='yandex', **reader.yandex_result([dict(url=URL+'2')], URL))
IMPORTANT = dict(engine='yandex', source='important_urls', search_index='confirmed', last_crawl=FRESH)
ERROR = dict(engine='yandex', search_index='unavailable', http=503)


def event():
    return dict(url=URL, recorded_at=EVENT, revision=REV.copy())


def legacy(yandex=SAMPLE, google=GOOGLE):
    row = event()
    row['inspection_followup'] = dict(complete=False, next_check=1, checked_at=EVENT,
        engines=[service.followup_result(x, row, REV) for x in (google, yandex)])
    return row


class FollowupTests(unittest.TestCase):
    def setUp(self):
        for target in ('requests.sessions.Session.request', 'subprocess.run',
                       'render_index.daily_video_probe'):
            guard = patch(target, side_effect=AssertionError(target))
            guard.start()
            self.addCleanup(guard.stop)
        self.row = event()

    def step(self, now, expected, y=SAMPLE, g=GOOGLE, current=REV):
        with patch.object(service, 'inspect_search', return_value=[
                x for x in (g, y) if x['engine'] in expected]) as read:
            result = service.inspect_due(self.row, current, now)
            if expected:
                read.assert_called_once_with(URL, expected)
            else:
                read.assert_not_called()
        self.row['inspection_followup'] = result
        self.row = json.loads(json.dumps(self.row))  # restart between calls
        return result['engines'][1]

    def test_existing_samples_close_without_network(self):
        self.row = legacy()
        y = self.step(100, ())
        report = self.row['inspection_followup']
        self.assertEqual(y['followup_status'], 'search_confirmed_only')
        self.assertEqual(y['canonical_status'], 'unavailable')
        self.assertEqual(y['verification_gaps'], ['canonical_unavailable'])
        self.assertEqual(y['pending_reasons'], [])
        self.assertEqual(y['current_revision_status'], 'pending')
        self.assertEqual(y['video_index'], 'unverified_by_url_inspection')
        self.assertEqual(report['queue_status'], 'closed')
        self.assertEqual(report['checked_at'], EVENT)
        self.assertFalse(report['complete'])
        self.assertNotIn('next_check', report)

    def test_important_without_target(self):
        self.row = legacy(IMPORTANT)
        self.assertEqual(self.step(100, ())['followup_status'], 'search_confirmed_only')

    def test_strict_revision_requires_canonical(self):
        y = self.step(100, ('google','yandex'), dict(IMPORTANT, canonical_matches=True))
        self.assertEqual(y['current_revision_status'], 'confirmed')
        self.assertTrue(self.row['inspection_followup']['complete'])

    def test_not_enough_evidence(self):
        cases = [MISS, dict(SAMPLE, last_crawl='2026-12-22T14:59:59+03:00'),
                 dict(SAMPLE, last_crawl=None), dict(SAMPLE, last_crawl='bad'),
                 dict(SAMPLE, exact_url_in_search=False), dict(SAMPLE, source='unknown'),
                 dict(SAMPLE, search_index='not_confirmed'), dict(IMPORTANT, canonical_matches=False)]
        for evidence in cases:
            with self.subTest(evidence=evidence):
                self.row = legacy(evidence)
                y = self.step(100, ('yandex',), evidence)
                self.assertEqual(y['followup_status'], 'scheduled')
                self.assertEqual(y['current_revision_status'], 'pending')

    def test_revision_changed_during_google_retry(self):
        g = dict(GOOGLE, last_crawl=None)
        self.row = legacy(google=g)
        self.step(100, ('google',), g=g)
        y = self.step(3700, ('google','yandex'), current=dict(REV, yandex='new'))
        self.assertIn('history_mismatch', y['pending_reasons'])
        self.assertNotIn('verification_gaps', y)
        self.assertFalse(self.row['inspection_followup']['complete'])

    def test_independent_deadlines_and_checked_at(self):
        g = dict(GOOGLE, search_index='not_confirmed')
        self.row = legacy(google=g)
        # A legacy Google observation counts as attempt one. Existing backoff
        # for attempts 2, 3 and 4 is 30, 60 and 120 minutes respectively.
        for t, delay in ((100, 1800), (3700, 3600), (7300, 7200)):
            y = self.step(t, ('google',), g=g)
            self.assertEqual((y['checked_at'], y['attempts'], y['next_check']), (EVENT, 1, None))
            self.assertEqual(self.row['inspection_followup']['next_check'], t+delay)

    def test_retry_budget_and_new_event(self):
        self.assertEqual(MISS['search_index'], 'not_confirmed')
        now = 100
        for i, hours in enumerate([1, 2, 4, 8, 16, 24, 24, None], 1):
            y = self.step(now, ('google','yandex') if i == 1 else ('yandex',), MISS)
            self.assertEqual(y['attempts'], i)
            if hours:
                now += hours * 3600
                self.assertEqual(y['next_check'], now)
                self.step(now-1, ())
        self.assertEqual(y['followup_status'], 'review_required')
        self.assertIsNone(y['next_check'])
        self.assertFalse(self.row['inspection_followup']['complete'])
        self.step(now+999999, ())
        new = dict(event(), recorded_at='2026-12-22T13:00:00Z')
        self.row = service.current_rows([self.row,new])[0]
        self.assertEqual(self.step(now+1000000, ('google','yandex'), MISS)['attempts'], 1)

    def test_transient_errors_do_not_restart_budget(self):
        now = 100
        for i in range(8):
            y = self.step(now, ('google','yandex') if not i else ('yandex',), ERROR if i%2==0 else MISS)
            if i==0:
                self.assertEqual(y['next_check'], 100+900)
            now = y['next_check']
        self.assertEqual(y['followup_status'], 'review_required')

    def test_rate_limit_backoff(self):
        y = self.step(100, ('google','yandex'), dict(ERROR,http=429))
        self.assertEqual(y['next_check'], 100+21600)

    def test_google_cannot_revive_exhausted_yandex(self):
        g = dict(GOOGLE,canonical_matches=None)
        self.row = legacy(MISS, g)
        self.row['inspection_followup']['engines'][1]['attempts'] = 7
        y = self.step(100, ('google','yandex'), MISS, g)
        self.assertEqual(y['followup_status'], 'review_required')
        self.assertEqual(self.step(3700, ('google',), g=g), y)
        self.assertEqual(self.row['inspection_followup']['next_check'], 7300)

    def test_missing_revision_is_not_proof(self):
        self.row = dict(legacy(),revision=None)
        y = self.step(100, ('google','yandex'))
        self.assertEqual(y['followup_status'], 'scheduled')
        self.assertIn('history_mismatch', y['pending_reasons'])

    def test_conflict_requires_explicit_resolution(self):
        y = self.step(100, ('google','yandex'), dict(IMPORTANT,canonical_matches=False))
        self.assertEqual(y['canonical_status'], 'different')
        y = self.step(y['next_check'], ('yandex',), SAMPLE)
        self.assertTrue(y['canonical_conflict_open'])
        self.assertEqual(y['followup_status'], 'scheduled')
        y = self.step(y['next_check'], ('yandex',), dict(IMPORTANT,canonical_matches=True))
        self.assertFalse(y['canonical_conflict_open'])
        self.assertEqual(y['followup_status'], 'revision_confirmed')

    def test_public_watch_keeps_own_checks(self):
        self.row = dict(legacy(), public_watch={'expected':{}})
        self.step(100, ())
        report = self.row['inspection_followup']
        self.assertFalse(report['complete'])
        self.assertEqual(report['next_check'], 3700)
        self.step(3700, ())

    def test_durable_queue_ignores_closed_and_future(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            path = Path(tmp)
            audit = path/'render_audit.json'
            old = legacy(MISS)
            future = dict(legacy(MISS), url=URL+'2')
            future['inspection_followup']['next_check'] = 99999
            audit.write_text(json.dumps([old,legacy(),future]))
            (path/service.FILES[0]).write_text(json.dumps({'pages':{URL:'g'}}))
            (path/service.FILES[1]).write_text(json.dumps({URL:'y'}))
            git = Mock(return_value=b'')
            with patch.object(service,'inspect_search') as read, patch('time.time',return_value=100), \
                    patch.object(service,'daily_video_probe'):
                service.followup_pass(path,git)
                before = audit.read_bytes()
                git.reset_mock()
                service.followup_pass(path,git)
                git.assert_not_called()
                read.assert_not_called()
            self.assertEqual(before, audit.read_bytes())
            rows = json.loads(before)
            self.assertEqual(rows[1]['inspection_followup']['queue_status'], 'closed')
            self.assertEqual([rows[0],rows[2]], [old,future])

    def test_reader_calls_only_requested_engine(self):
        with patch.object(reader,'google',return_value={}) as g, patch.object(reader,'yandex',return_value={}) as y:
            self.assertEqual(reader.inspect(URL, ('google',))[0]['engine'],'google')
            g.assert_called_once_with(URL)
            y.assert_not_called()
            self.assertEqual(reader.inspect(URL, ('yandex',))[0]['engine'],'yandex')
            self.assertEqual(g.call_count,1)
            self.assertEqual([e['engine'] for e in reader.inspect(URL)],['google','yandex'])
            for bad in ((), ('x',), ('google','google')):
                with self.assertRaises(ValueError):
                    reader.inspect(URL,bad)

    def test_subprocess_protocol_and_failure_isolation(self):
        for output in ([GOOGLE], [SAMPLE], [GOOGLE, GOOGLE], None):
            with patch('subprocess.run',return_value=Mock(returncode=0,stdout=json.dumps(output))) as run:
                result = service.inspect_search(URL, ('google',))
                self.assertEqual(run.call_args.args[0][-2:], [URL,'google'])
                self.assertEqual([e['engine'] for e in result],['google'])
                self.assertEqual(result[0]['search_index'], 'confirmed' if output==[GOOGLE] else 'unavailable')

    def test_exclusion_overrides_target(self):
        status = dict(searchable=True, target_url=URL, excluded_url_status='DUPLICATE',last_access=FRESH)
        def response(data):
            return Mock(status_code=200,json=Mock(return_value=data))
        with tempfile.TemporaryDirectory() as tmp, patch('tempfile.gettempdir',return_value=tmp), \
                patch.dict(reader.os.environ,YANDEX_OAUTH_TOKEN='fixture'), \
                patch('requests.get',side_effect=[response({'user_id':1}),response({'urls':[dict(url=URL,search_status=status)]})]):
            self.assertIs(reader.yandex(URL)['canonical_matches'],False)


if __name__ == '__main__':
    unittest.main()
