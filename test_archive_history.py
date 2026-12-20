import json
from pathlib import Path
import tempfile
import unittest
from archive_history import remember, repeat, seed_google, seed_yandex, seed_from_evidence, PREFIX

URL = 'https://tennis2025.ru/gulin_tabacco_2012'
OTHER = 'https://tennis2025.ru/another_match'
A, B, C, D = ['ended:' + c * 64 for c in 'abcd']
LIVE = 'a' * 64
UPCOMING = 'upcoming:' + 'b' * 64


class Simulator:
    """Simulates existing success branches; no requests or API credentials."""
    def __init__(self, channel, state=None):
        self.channel = channel
        self.state = state if state is not None else ({'pages': {}} if channel == 'google' else {})
        self.pages = self.state['pages'] if channel == 'google' else self.state
        self.history = seed_google(self.state) if channel == 'google' else seed_yandex(self.state)
        self.attempts = []

    def send(self, fp, code=None, url=URL):
        key = 'indexnow:' + url if self.channel == 'indexnow' else url
        current = self.pages.get(key)
        if current == fp or repeat(self.history, self.channel, url, current, fp):
            return False
        self.attempts.append(fp)
        expected = 202 if self.channel == 'yandex' else 200
        if code is None or code == expected:
            self.pages[key] = fp
            remember(self.history, self.channel, url, fp)
        return True


class TestHistory(unittest.TestCase):
    def cycle(self, channel):
        s = Simulator(channel)
        self.assertEqual([s.send(x) for x in (A, B, C, A, B, C, D)], [True, True, True, False, False, False, True])
        self.assertEqual(s.attempts, [A, B, C, D])

    def test_google_cycle(self): self.cycle('google')
    def test_yandex_cycle(self): self.cycle('yandex')
    def test_indexnow_cycle(self): self.cycle('indexnow')

    def test_previous_google_bug(self):
        current = previous = None
        attempts = 0
        for fp in (A, B, C, A):
            if fp in (current, previous): continue
            previous, current = current, fp
            attempts += 1
        self.assertEqual(attempts, 4)

    def test_restart_and_quota_reset(self):
        s = Simulator('google', {'pages': {}, 'count': 12, 'day': 'old'})
        for fp in (A, B, C): s.send(fp)
        state = json.loads(json.dumps(s.state)); state.update(count=0, day='new')
        s = Simulator('google', state)
        self.assertFalse(s.send(A)); self.assertEqual(state['count'], 0)

    def test_yandex_restart(self):
        s = Simulator('yandex')
        for fp in (A, B, C): s.send(fp)
        self.assertFalse(Simulator('yandex', json.loads(json.dumps(s.state))).send(A))

    def test_first_and_new_ended_not_delayed(self):
        for c in ('google', 'yandex', 'indexnow'):
            s = Simulator(c)
            self.assertTrue(all(s.send(fp) for fp in (UPCOMING, LIVE, A, D)))

    def test_live_transition_preserved(self):
        for c in ('google', 'yandex', 'indexnow'):
            s = Simulator(c)
            self.assertTrue(all(s.send(fp) for fp in (A, LIVE, A)))

    def test_same_revision(self):
        for c in ('google', 'yandex', 'indexnow'):
            s = Simulator(c)
            self.assertTrue(s.send(LIVE)); self.assertFalse(s.send(LIVE))
            self.assertTrue(s.send(A)); self.assertFalse(s.send(A))

    def test_failed_requests_not_marked_accepted(self):
        for c in ('google', 'yandex', 'indexnow'):
            for code in (401, 403, 429, 500, 503):
                s = Simulator(c); s.send(A); self.assertTrue(s.send(B, code)); self.assertTrue(s.send(B)); self.assertFalse(s.send(B))

    def test_yandex_conflict_not_assumed_accepted(self):
        s = Simulator('yandex'); self.assertTrue(s.send(A, 409)); self.assertTrue(s.send(A))

    def test_indexnow_unverified_202(self):
        s = Simulator('indexnow'); self.assertTrue(s.send(A, 202)); self.assertTrue(s.send(A))

    def test_url_isolation(self):
        s = Simulator('google'); s.send(A); s.send(B)
        self.assertTrue(s.send(A, url=OTHER))

    def test_channel_isolation(self):
        s = Simulator('yandex'); s.send(A); s.send(B)
        self.assertTrue(Simulator('indexnow', s.state).send(A))

    def test_legacy_google_migration(self):
        s = Simulator('google', {'pages': {URL: C}, 'previous_ended': {URL: B}})
        self.assertFalse(s.send(B)); self.assertTrue(s.send(D))
        self.assertFalse(s.send(C))

    def test_flat_yandex_schema(self):
        s = Simulator('yandex', {URL: C, 'indexnow:' + URL: B})
        self.assertTrue(all(isinstance(v, str) for v in s.state.values()))
        self.assertTrue(all(not k.startswith('https://') for k in s.state if k.startswith(PREFIX)))
        self.assertFalse(s.send(C))

    def test_real_google_A_B_C_seed(self):
        seed = Path(__file__).with_name('archive_history_seed.json')
        rows = [r for r in json.loads(seed.read_text()) if r['channel'] == 'google']
        s = Simulator('google', {'pages': {URL: rows[2]['fingerprint']}, 'previous_ended': {URL: rows[1]['fingerprint']}})
        seed_from_evidence(s.history, 'google', 'missing-audit', seed)
        self.assertFalse(s.send(rows[0]['fingerprint'])); self.assertEqual(s.attempts, [])

    def test_actual_yandex_seed(self):
        seed = Path(__file__).with_name('archive_history_seed.json')
        rows = [r for r in json.loads(seed.read_text()) if r['channel'] == 'yandex']
        s = Simulator('yandex', {URL: rows[1]['fingerprint']})
        seed_from_evidence(s.history, 'yandex', 'missing-audit', seed)
        self.assertFalse(s.send(rows[0]['fingerprint']))

    def test_audit_requires_acceptance(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'audit.json'; p.write_text(json.dumps([
                {'url': URL, 'revision': {'google': A, 'yandex': A}, 'engines': [{'engine': 'google', 'http': [200], 'api_acceptance':'confirmed'}, {'engine': 'yandex', 'http': [], 'api_acceptance':'not_confirmed'}]},
                {'url': URL, 'revision': {'google': B}, 'engines': [{'engine':'google','http': [], 'api_acceptance':'not_confirmed', 'search_index':'confirmed'}]}
            ]))
            h = {}; seed_from_evidence(h, 'google', p, Path(d)/'missing'); seed_from_evidence(h, 'yandex', p, Path(d)/'missing')
            self.assertTrue(repeat(h,'google',URL,C,A)); self.assertFalse(repeat(h,'google',URL,C,B)); self.assertFalse(repeat(h,'yandex',URL,C,A))

    def test_unavailable_audit_preserves_state(self):
        h = {}; remember(h, 'google', URL, A)
        w = seed_from_evidence(h, 'google', 'missing-audit', 'missing-seed')
        self.assertEqual(len(w), 2); self.assertTrue(repeat(h, 'google', URL, C, A))

    def test_no_count_or_ttl_eviction(self):
        s = Simulator('yandex')
        for i in range(100): self.assertTrue(s.send('ended:' + f'{i:064x}'))
        self.assertFalse(s.send('ended:' + '0'*64))

    def test_invalid_fingerprint_not_seeded(self):
        h = {}; remember(h, 'google', URL, 'ended:not-a-sha'); remember(h, 'google', 'https://example.com/a', A)
        self.assertEqual(h, {})

if __name__ == '__main__': unittest.main()
