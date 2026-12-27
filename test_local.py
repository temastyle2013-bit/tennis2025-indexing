import os,subprocess as sp,tempfile,json
from pathlib import Path
import render_index as m
with tempfile.TemporaryDirectory() as d:
 p=Path(d)
 def git(*args):
    return sp.check_output(['git',*args],cwd=d,stderr=sp.DEVNULL)
 git('init','-b','main')
 for f in m.FILES[:2]: (p/f).write_text('{}')
 git('add','.')
 git('-c','user.name=test','-c','user.email=test@example.com','commit','-m','init')
 git('checkout','-b','other')
 original=sp.run
 def fake(cmd,**kw):
    if cmd[:2]==['git','clone']:cmd[-2]=d
    return original(cmd,**kw)
 sp.run=fake
 m.ENV=dict(os.environ,INDEXING_GIT_TOKEN='mock',YANDEX_OAUTH_TOKEN='mock')
 m.token=lambda:'mock'
 m.inspect_search=lambda url:[{'engine':e,'search_index':'not_confirmed'} for e in ('google','yandex')]
 m.scripts=lambda:['open("indexing_state.json","w").write(\'{"pages":{"test":1}}\'); print("Errors: 0")','print("Errors: 1")']
 url='https://tennis2025.ru/test'
 assert not m.run(url)
 assert json.loads(git('show','main:render_pending.json'))[url]=='retry'
 m.scripts=lambda:['assert "test" in open("indexing_state.json").read(); print("Errors: 0")','print("Errors: 0")']
 assert m.run(url)
 assert json.loads(git('show','main:render_pending.json'))=={}
 import threading
 signal=threading.Event()
 m.scripts=lambda:['print("Errors: 0")','print("Errors: 1")']
 assert not m.run(url,signal) and signal.is_set()
 assert json.loads(git('show','main:render_pending.json'))[url]==[1]
 m.scripts=lambda:['raise AssertionError("Google repeated")','print("Errors: 0")']
 assert m.run(url,signal,retry=True)
 assert not json.loads(git('show','main:render_pending.json'))
 records=json.loads(git('show','main:render_audit.json'))
 assert len(records)==4 and records[-1]['engines'][0]['engine']=='yandex'

# Isolated schedule retry tests. No HTTP or writes to Tennis2025.
class WatchPage:
 def __init__(self,rows=False,script=False):
    self.rows=rows;self.script=script
 def select(self,selector):
    assert selector=='.ts-match'
    return [1] if self.rows else []
 def __str__(self):
    return 'checkOwnerStart' if self.script else 'challenge'
base='https://tennis2025.ru/'
seen=[]
def fallback(url):
 seen.append(url)
 if len(seen)==1:raise ValueError('http503')
 return WatchPage(rows=True)
assert m.fetch_watch_schedule(fallback,base,40).rows
assert seen==[base,base+'?ts-watch=2']
seen.clear()
def direct(url):
 seen.append(url);return WatchPage(script=True)
assert m.fetch_watch_schedule(direct,base,40).script and seen==[base]
try:m.fetch_watch_schedule(lambda url:WatchPage(),base,40)
except ValueError as exc:assert str(exc)=='schedule_markup_missing/schedule_markup_missing'
else:raise AssertionError('challenge accepted')
print('Schedule fallback tests passed (no network writes)')

url='https://tennis2025.ru/test'
other='https://tennis2025.ru/test2'
g=m.engine_evidence(0,'Google API: 200 '+other+'\nGoogle API: 403 '+url, url,1)
assert g['http']==[403] and g['api_acceptance']=='not_confirmed'
g=m.engine_evidence(0,'Google API: 200 '+url,url,0)
assert g['api_acceptance']=='confirmed' and g['search_index']=='not_checked'
y=m.engine_evidence(1,'IndexNow API: 200 '+url+'\n409 '+url,url,0)
assert y['indexnow_http']==[200] and y['api_acceptance']=='not_confirmed'
y=m.engine_evidence(1,'202 '+url,url,0)
assert y['api_acceptance']=='confirmed' and y['search_index']=='not_checked'
print('Exact HTTP indexing evidence tests passed')


from inspect_index import google_result,yandex_result
assert google_result({'inspectionResult':{'indexStatusResult':{'verdict':'PASS','googleCanonical':url}}},url)['search_index']=='confirmed'
assert google_result({'inspectionResult':{'indexStatusResult':{'verdict':'PASS','googleCanonical':other}}},url)['search_index']=='not_confirmed'
assert yandex_result([{'url':other}],url)['search_index']=='not_confirmed'
assert yandex_result([{'url':url,'last_access':'2026-12-19'}],url)['search_index']=='confirmed'
assert m.engine_evidence(1,'200 '+url,url,0)['api_acceptance']=='not_confirmed'
assert m.engine_evidence(0,'202 '+url,url,0)['api_acceptance']=='not_confirmed'
print('Read-only URL inspection parsing tests passed')

from datetime import datetime
row={'recorded_at':'2026-12-19T06:50:00Z','revision':{'google':'x','yandex':'y'},'url':url}
current={'google':'x','yandex':'y'}
sample={'engine':'google','search_index':'confirmed','canonical_matches':True,'last_crawl':'2026-12-19T07:00:00Z'}
assert m.followup_result(sample,row,current)['current_revision_status']=='confirmed'
assert m.followup_result(dict(sample,last_crawl='2026-12-19T01:00:00Z'),row,current)['current_revision_status']=='pending'
assert m.followup_result(sample,row,dict(current,google='new'))['current_revision_status']=='pending'
assert m.followup_result(dict(sample,canonical_matches=None),row,current)['current_revision_status']=='pending'
assert m.followup_result(sample,{'recorded_at':row['recorded_at']},current)['current_revision_status']=='pending'
assert m.current_rows([row,dict(row,recorded_at='later')])[0]['recorded_at']=='later'
assert len(m.current_rows([row]))==1
print('Revision freshness, canonical and durable queue tests passed')

# Read-only watch-page verification requires actual current HTML; no submission.
expected={'canonical':url,'marker':'scheduled','graph':{'@graph':[{'@type':'VideoObject','@id':url+'#video'}]},'main_embed':'https://ok.ru/videoembed/123456789','geo':'safe();','visible_dates':['2026-12-19T12:00:00+03:00'],'cover':'https://tennis2025.ru/test.jpg'}
html='<link rel="canonical" href="'+url+'"><style id="ts-watch-prominence">x{padding-top:56.25%}</style><section data-broadcast-status="scheduled"><h1>Match</h1><div data-ts-watch="primary"><template data-ts-stream="main"><iframe src="'+expected['main_embed']+'" width="560" height="315"></iframe></template><div data-ts-view="main"></div></div><time datetime="'+expected['visible_dates'][0]+'"></time><img src="'+expected['cover']+'"><button data-ts-copy-card="1"></button></section><script id="ts-geo-v1">safe();</script><script type="application/ld+json">'+json.dumps(expected['graph'])+'</script><script data-page-id="19245216"></script><script data-page-id="19372595"></script>'
assert all(m.public_watch_html(html,expected).values()),m.public_watch_html(html,expected)
assert not m.public_watch_html(html.replace('data-ts-watch="primary"','data-ts-watch="secondary"'),expected)['player_primary']
assert not m.public_watch_html(html.replace('safe();','altered();'),expected)['geo_preserved']
assert not m.public_watch_html(html.replace('#video','#event'),expected)['graph_exact']
print('Current watch revision read-only checks passed')

with tempfile.TemporaryDirectory() as d:
 p=Path(d)
 (p/m.FILES[0]).write_text(json.dumps({'pages':{url:'google-current'}}))
 (p/m.FILES[1]).write_text(json.dumps({url:'yandex-current'}))
 assert m.revision_state(p,url)=={'google':'google-current','yandex':'yandex-current'}
print('Both real history structures verified')

from inspect_index import readonly_token, READ_SCOPE
def test_gsc():
    raw=json.dumps(dict(client_id='sample',client_secret='sample',refresh_token='sample'))
    class Reply:
        status_code=200
        def json(self):return dict(scope=scope,access_token='fixture',token_type='Bearer')
    def post(url,**kw):
        assert url=='https://oauth2.googleapis.com/token' and not kw['allow_redirects']
        assert kw['data']['scope']==READ_SCOPE
        return Reply()
    scope=READ_SCOPE
    assert readonly_token(raw,post)=='fixture'
    for scope in ['',READ_SCOPE+' extra','https://www.googleapis.com/auth/webmasters']:
        try:readonly_token(raw,post)
        except PermissionError:continue
        raise AssertionError('unsafe scope')
test_gsc()
print('GSC restricted OAuth tests passed')

# Exercise the packaged archive history during Render's offline build checks.
sp.run([m.sys.executable, "-m", "unittest", "test_archive_history"], check=True, cwd=m.ROOT)
print("Archive history tests passed")

def test_receipt():
    url="https://tennis2025.ru/test"
    line="Google API: 200 "+url+"\n"
    stamp="2026-12-20T14:37:23.123456789Z"
    def record(lines):return m.engine_evidence(0,lines,url,0)
    ok=line+"Google receipt: "+url+" "+stamp
    assert record(ok)["notification_metadata"]["notifyTime"]==stamp
    assert record(line)["notification_metadata"]["status"]=="unavailable"
    assert record(line)["api_acceptance"]=="confirmed"
    assert record(line+"Google receipt: "+url+"2 "+stamp)["notification_metadata"]["status"]=="unavailable"
    assert "notification_metadata" not in record(ok.replace("200 ","403 "))
    assert "notification_metadata" not in m.engine_evidence(1,ok,url,0)
test_receipt()
print("Google publish metadata tests passed")


def test_recovery_boundaries():
    old,new=next(iter(m.LEGACY_VIDEOS.items()))
    assert m.standard_google('ended:'+old)=='ended:'+new
    assert m.standard_google('upcoming:'+old)!='ended:'+new
    assert not m.advanced('live','live') and not m.advanced('live',None)
    assert m.advanced('live','ended') and m.advanced('upcoming','live')
    assert not m.advanced('ended','live')
    assert m.followup_status(dict(engine='google',attempts=12,current_revision_status='pending'))=='review_required'
    assert m.followup_delay(dict(engine='google',attempts=1))==900
    with tempfile.TemporaryDirectory() as tmp:
        w=Path(tmp)
        url='https://tennis2025.ru/sample'
        q=w/'render_pending.json'
        q.write_text(json.dumps({url:'inflight'}))
        (w/'render_audit.json').write_text('[]')
        for name in m.FILES[:2]:(w/name).write_text('{}')
        age=30
        def fixture(*args):
            if args[0]=='log':return str(int(m.time.time())-age).encode()
            return b''
        original=m.public_phase
        try:
            m.public_phase=lambda u:'live'
            m.reconcile(w,fixture)
            assert json.loads(q.read_text())[url]=='inflight'
            age=1800
            m.reconcile(w,fixture)
            assert json.loads(q.read_text())=={} and m.holds(w)[url]['phase']=='live'
            m.reconcile(w,fixture)
            assert len(m.holds(w))==1
            other=url+'_archived'
            q.write_text(json.dumps({other:'inflight'}))
            m.public_phase=lambda u:None
            m.reconcile(w,fixture)
            assert other in json.loads(q.read_text())
            (w/m.FILES[0]).write_text(json.dumps({'pages':{other:'ended:'+new}}))
            m.reconcile(w,fixture)
            assert not json.loads(q.read_text()) and m.holds(w)[other]['phase_source']=='history_only'
        finally:m.public_phase=original
test_recovery_boundaries()
print('Recovery deduplication, lifecycle and retry bounds passed')
