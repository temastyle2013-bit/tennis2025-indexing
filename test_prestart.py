"""Offline tests for the one-hour checkpoint. No live writes or credentials."""
import contextlib
import io
import json
import unittest
from unittest.mock import Mock, patch

import first_match_2027 as relay
import prestart as hour
import render_index as api

START = 1798768800
SLUG = 'a_b_2027_0101'
URL = api.RANK_SITE + SLUG
EVENT = {'@type':'SportsEvent','url':URL, 'startDate':hour.local(START),
         'endDate':hour.local(START+7200),'competitor':[
             {'name':'Александр Шевченко','alternateName':'Alexander Shevchenko'},
             {'name':'Дино Прижмич','alternateName':'Dino Prizmic'}]}
PAGE = ('<link rel="canonical" href="'+URL+'"><section data-broadcast-status="scheduled">'
        '<script type="application/ld+json">'+json.dumps(EVENT)+'</script></section>')


class ProviderTests(unittest.TestCase):
    def test_both_provider_payloads(self):
        events = api.rank_parse(PAGE, SLUG)
        day = '2026-12-31'
        query = 'Шевченко Прижмич'
        def response(doc):
            result = Mock(status_code=200)
            result.json.return_value = doc
            return result
        google = response({'rows':[{'keys':[URL,query,day],'position':8,'impressions':5}]})
        yandex = response({'count':1,'text_indicator_to_statistics':[{
            'text_indicator':{'type':'QUERY','value':query},
            'statistics':[{'date':day,'field':'IMPRESSIONS','value':2},
                          {'date':day,'field':'POSITION','value':11}]}]})
        with patch('time.time',return_value=START-3600), patch('inspect_index.service_token',return_value='test'), \
             patch.dict(api.ENV,YANDEX_OAUTH_TOKEN='test'), contextlib.redirect_stdout(io.StringIO()) as out, \
             patch('requests.request',side_effect=[google,response({'user_id':1}),yandex]) as req:
            for engine in api.SEARCH_ENGINES:
                api.match_positions(engine,{SLUG:events},checkpoint=True)
            rows=[json.loads(line.split(' ',4)[4]) for line in out.getvalue().splitlines()]
            self.assertEqual([r['ru']['avg'] for r in rows],[8,11])
            self.assertEqual([r['ru']['top10_avg'] for r in rows],[True,False])
            self.assertEqual(req.call_count,3)
            self.assertEqual(req.call_args_list[0].kwargs['json']['dimensionFilterGroups'][0]['filters'][0]['expression'],URL)
            self.assertEqual(req.call_args_list[-1].kwargs['json']['filters']['text_filters'][0]['value'],URL)

    def test_stale_sitemap_for_early_publications(self):
        now=START-3600
        doc={'lastDownloaded':hour.local(now-3*86400)}
        targets={SLUG:[{'start':START}], 'past':[{'start':now-1}]}
        published=hour.local(now-2*86400)
        with patch('time.time',return_value=now), patch.object(api,'read_watch_sitemap',return_value={URL:published,api.RANK_SITE+'past':hour.local(now-600)}), patch.dict(api.MAP_JOBS,clear=True), patch.object(api,'MAP_WAKE') as wake:
            api.catch_up_public_map(dict(doc,isPending=True),targets)
            api.catch_up_public_map(dict(doc,lastSubmitted=published),targets)
            wake.set.assert_not_called()
            api.catch_up_public_map(doc,targets)
            self.assertEqual(api.MAP_JOBS,{URL:(now-2*86400,0,0)})
            wake.set.assert_called_once()

    def test_map_validation(self):
        with patch('time.time',return_value=START-3600), patch.dict(api.MAP_JOBS,clear=True), patch.object(api,'MAP_WAKE') as wake:
            api.refresh_public_map(URL,'unknown')
            api.refresh_public_map(URL,hour.local(START))
            wake.set.assert_not_called()
            for _ in range(2):
                api.refresh_public_map(URL,hour.local(START-4000))
            wake.set.assert_called_once()
            self.assertEqual(api.MAP_JOBS[URL][0],START-4000)


class Checkpoint(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.logs = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.clock = stack.enter_context(patch('time.time', return_value=START-3600))
        stack.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('network')))
        self.get = stack.enter_context(patch('requests.get', return_value=Mock(status_code=200, headers={},content=PAGE.encode())))
        self.signal = stack.enter_context(patch('prestart.signal'))
        self.index = stack.enter_context(patch.object(api,'read_pre_engine',return_value={'search_index':'confirmed'}))
        self.rank = stack.enter_context(patch.object(api,'match_positions'))
        self.refresh = stack.enter_context(patch.object(api,'refresh_public_map'))
        stack.enter_context(patch.object(api,'read_watch_sitemap',return_value={URL:hour.local(START-5000)}))
        stack.enter_context(patch.dict(api.PRE_DONE,{(SLUG,e):('cached',START-3800) for e in api.SEARCH_ENGINES}))
        stack.enter_context(patch.dict(api.PRE_COOLDOWN,clear=True))
        stack.enter_context(patch.dict(api.RANK_COOLDOWN,clear=True))
        self.p = hour.Deadlines()
        self.p.observe(SLUG,[START],schedule=True)

    def test_moscow_midnight(self):
        self.assertEqual(hour.local(START-3600),'2027-01-01T04:00:00+03:00')
        self.assertEqual(hour.local(START-5*3600-1800),'2026-12-31T23:30:00+03:00')
        self.assertEqual(self.p.claim(START-3601),(None,1))
        key,job = self.p.claim(START-3600)
        self.assertEqual(key,(SLUG,START))
        self.p.observe(SLUG,[START],schedule=True)
        self.assertIsNone(self.p.claim(START-3500)[0])
        self.assertIsNone(self.p.claim(START)[0])
        self.assertFalse(self.p.current(key,job))

    def test_transfer_and_late_publication(self):
        key,job=self.p.claim(self.clock())
        self.p.observe(SLUG,[START+7200],schedule=True)
        self.p.observe(SLUG,[START])
        self.assertFalse(self.p.current(key,job))
        self.assertIsNone(self.p.claim(self.clock())[0])
        self.p.observe(SLUG,[START-300],schedule=True)
        self.assertEqual(self.p.claim(self.clock())[0],(SLUG,START-300))

    def test_grouped_page_and_past(self):
        self.p.observe(SLUG,[START-9000,START,START+1,START],schedule=True)
        self.assertEqual(len(self.p.jobs),2)
        self.assertEqual(self.p.claim(self.clock())[0],(SLUG,START))
        self.assertEqual(self.p.claim(self.clock()+1)[0],(SLUG,START+1))

    def test_fresh_both_no_replay(self):
        self.index.return_value={'search_index':'not_confirmed'}
        self.assertFalse(hour.check(api,self.p,*self.p.claim(self.clock())))
        self.assertEqual({c.args[1] for c in self.index.call_args_list},set(api.SEARCH_ENGINES))
        self.assertEqual({c.args[0] for c in self.rank.call_args_list if c.kwargs['checkpoint']},set(api.SEARCH_ENGINES))
        self.refresh.assert_called_once()
        self.signal.assert_not_called()

    def test_repeat_only_failed_lookup(self):
        self.index.side_effect=lambda url,e: {'search_index':'unavailable' if e=='google' else 'confirmed'}
        args=self.p.claim(self.clock())
        self.assertTrue(hour.check(api,self.p,*args))
        self.index.side_effect=None
        self.assertFalse(hour.check(api,self.p,*args))
        self.assertEqual(self.rank.call_count,2)
        self.assertEqual(self.index.call_count,3)
        self.assertEqual(self.index.call_args.args[1],'google')
        self.signal.assert_not_called()

    def test_blocker_requires_two_observations(self):
        self.get.return_value.headers={'X-Robots-Tag':'noindex'}
        args=self.p.claim(self.clock())
        self.assertTrue(hour.check(api,self.p,*args))
        self.signal.assert_not_called()
        self.assertFalse(hour.check(api,self.p,*args))
        self.signal.assert_called_once_with(SLUG,START,{'robots'})
        self.refresh.assert_not_called()

    def test_live_skip(self):
        self.get.return_value.content=PAGE.replace('scheduled','live').encode()
        self.assertFalse(hour.check(api,self.p,*self.p.claim(self.clock())))
        self.index.assert_not_called()
        self.rank.assert_not_called()

    def test_no_fake_video(self):
        self.assertEqual(hour.PublicPage(PAGE,'').issues(URL),set())
        self.assertIn('missing_video',hour.PublicPage(PAGE.replace('<section','<section data-ts-prelive="ok"'),'').issues(URL))
        self.assertIn('canonical',hour.PublicPage(PAGE.replace('canonical','alternate'),'').issues(URL))
        self.assertIn('dates',hour.PublicPage(PAGE.replace(hour.local(START+7200),hour.local(START)),'').issues(URL))

    def test_average_and_empty(self):
        e=api.rank_parse(PAGE,SLUG)[0]
        rows=[('2026-12-31','Шевченко Прижмич',7,3,1),('2026-12-31','прижмич шевченко',11,1,0)]
        api.pre_report('google',SLUG,0,e,rows,checkpoint=True)
        result=json.loads(self.logs.getvalue().splitlines()[-1].split(' ',4)[4])
        self.assertEqual(result['ru']['exact_avg'],8)
        self.assertTrue(result['ru']['top10_avg'])
        self.assertIsNone(result['latin']['top10_avg'])
        self.assertIsNone(result['latin']['avg'])

    def test_existing_signal_paths_and_redaction(self):
        self.get.return_value.status_code=404
        with patch.dict('os.environ',INDEXING_GIT_TOKEN='test'), patch('requests.put') as put:
            put.return_value.status_code=201
            put.return_value.json.return_value={'commit':{'sha':'x'}}
            relay.deliver('test',{'checked':'t'})
            self.assertTrue(put.call_args.args[0].endswith('/first-match-2027/test.json'))
            relay.deliver('a'*64,{'checked':'t'},folder='seo-t60')
            self.assertIn('/seo-t60/',put.call_args.args[0])
            self.assertIn('[skip actions]',put.call_args.kwargs['json']['message'])
            with self.assertRaises(ValueError):
                relay.deliver('a'*64,{'checked':'t','url':URL},folder='seo-t60')


class EditionTests(unittest.TestCase):
    def test_move(self):
        new = 'samson_sakkari_2027_0201'
        old = 'noskova_sakkari_2027_0201'
        with patch.dict(api.RANK_SEEN,clear=True),patch.dict(api.RANK_PENDING,clear=True):
            api.rank_notice(api.RANK_SITE+old,'2027-01-01T22:00:00Z')
            api.rank_notice(api.RANK_SITE+new,'2027-01-01T23:00:00Z')
            self.assertEqual(list(api.RANK_PENDING),[new])
            self.assertEqual(api.RANK_SEEN[new],'2027-01-01T23:00:00Z')

    def test_only_verified_permanent_redirect(self):
        get=Mock(return_value=Mock(status_code=301,headers={'Location':'/'+SLUG}))
        with self.assertRaises(ValueError):api.position_events('other',get)
        with patch.dict(api.RANK_VERIFIED,{SLUG:(api.time.monotonic(),[EVENT])}),patch.object(api,'rank_notice') as notify:
            self.assertEqual(api.position_events('other',get),[])
            notify.assert_called_once()
            for code,location in [(302,'/'+SLUG),(301,'//'+SLUG),(308,'https://elsewhere.test/'+SLUG)]:
                get.return_value=Mock(status_code=code,headers={'Location':location})
                with self.assertRaises(ValueError):api.position_events('other',get)
            notify.assert_called_once()

    def test_gsc_edition(self):
        data=dict(search_index='confirmed',http=200,last_crawl='2027-01-01T21:30:00Z')
        self.assertTrue(hour.needs_map_check(data,'2027-01-02T00:31:00+03:00'))
        for stamp in ('2027-01-02T00:30:00+03:00',None,'bad','2027-01-01T21:31:00'):
            self.assertFalse(hour.needs_map_check(data,stamp))
        self.assertFalse(hour.needs_map_check(dict(data,http=429),'2027-01-02T00:31:00+03:00'))

if __name__=='__main__':
    unittest.main()
