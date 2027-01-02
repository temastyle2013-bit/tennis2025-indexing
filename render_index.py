"""Single-instance event receiver. Enable only after draining Actions."""
import time, hashlib, hmac, json, os, re, subprocess, sys, tempfile, threading, textwrap
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor

from first_match_2027 import notify as match_notice
ROOT = Path(__file__).resolve().parent
REPO = "temastyle2013-bit/tennis2025-indexing"
FILES = ["indexing_state.json","yandex_indexing_state.json","yandex_read_queue.json","render_audit.json"]
LOCK = threading.Lock()
ENV = os.environ
NEED = ("GOOGLE_SERVICE_ACCOUNT_JSON","YANDEX_OAUTH_TOKEN","INDEXING_GIT_TOKEN","INDEXING_WEBHOOK_SECRET")
def enabled():
    return ENV.get("INDEXING_PRIMARY") == "render" and all(ENV.get(k) for k in NEED)

def scripts():
    y = (ROOT/".github/workflows/yandex-indexing.yml").read_text()
    y = textwrap.dedent(y.split("python -u - <<'PY'",1)[1].split("\n",1)[1].split("\n          PY\n",1)[0])
    codes = [(ROOT/"indexing.py").read_text(),y]
    for code in codes:
        compile(code,"engine","exec")
        assert "TENNIS2025_TARGET_URL" in code
    return codes

def event(data):
    issue = data.get("issue") or {}
    if (data.get("action") != "opened" or data.get("repository",{}).get("full_name") != REPO
        or issue.get("user",{}).get("login") != "temastyle2013-bit"
        or issue.get("title") != "Tennis2025 Index: verified publication" or "pull_request" in issue):
        return None
    url = (issue.get("body") or "").strip()
    if re.fullmatch(r"https://tennis2025\.ru/[a-z0-9_-]{1,120}",url):
        return url

def token():
    from google.oauth2.service_account import Credentials
    from google.auth.transport.requests import Request
    info=json.loads(ENV["GOOGLE_SERVICE_ACCOUNT_JSON"])
    if info["token_uri"]!="https://oauth2.googleapis.com/token":
        raise ValueError()
    cred=Credentials.from_service_account_info(info,scopes=["https://www.googleapis.com/auth/indexing"])
    cred.refresh(Request())
    return cred.token

def engine_evidence(engine, stdout, url, exit_code):
    """Exact target HTTP evidence only. API acceptance is not search index presence."""
    u=re.escape(url)
    pattern=(r'^Google API: (\d{3}) '+u+r'$' if engine==0 else r'^(\d{3}) '+u+r'$')
    codes=[int(c) for c in re.findall(pattern,stdout,re.M)]
    ix=[int(c) for c in re.findall(r'^IndexNow API: (\d{3}) '+u+r'$',stdout,re.M)]
    receipt={}
    if engine==0 and codes==[200]:
        stamp=re.search(r'^Google receipt: '+u+r' ([0-9T:.+Z-]{19,40})$',stdout,re.M)
        receipt={"notification_metadata":{"source":"publish","status":"verified","notifyTime":stamp.group(1)}
                 if stamp else {"source":"publish","status":"unavailable"}}
    return {**receipt,"engine":("google","yandex")[engine],"http":codes,"indexnow_http":ix,
            "exit_code":exit_code,"api_acceptance":"confirmed" if codes and all(c==(200 if engine==0 else 202) for c in codes) else "not_confirmed",
            "search_index":"not_checked"}

def inspection_env():
    env={k:ENV[k] for k in ('PATH','GOOGLE_SERVICE_ACCOUNT_JSON','YANDEX_OAUTH_TOKEN','GSC_READONLY_OAUTH_JSON') if k in ENV}
    keys=('client_id','client_secret','refresh_token')
    if any('GSC_'+key.upper() in ENV for key in keys):
        env['GSC_READONLY_OAUTH_JSON']=json.dumps({key:ENV.get('GSC_'+key.upper(),'') for key in keys})
    return env

SEARCH_ENGINES=('google','yandex')

def inspect_search(url, engines=SEARCH_ENGINES):
    if not engines or len(set(engines))!=len(engines) or not set(engines)<=set(SEARCH_ENGINES):
        raise ValueError('engines')
    try:
        result=subprocess.run([sys.executable,str(ROOT/'inspect_index.py'),url,*engines],capture_output=True,text=True,timeout=55,
            env=inspection_env())
        if result.returncode==0:
            data=json.loads(result.stdout)
            if isinstance(data,list) and len(data)==len(engines) and {i.get('engine') for i in data}==set(engines):
                return data
        print("TS_INSPECT_INVALID",url,result.returncode,flush=True)
    except Exception as exc:print("TS_INSPECT_INTERRUPTED",url,type(exc).__name__,flush=True)
    return [{'engine':e,'search_index':'unavailable','checked_at':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())} for e in engines]

def append_audit(work,url,records):
    path=work/"render_audit.json"
    history=json.loads(path.read_text()) if path.exists() else []
    if not isinstance(history,list):
        raise ValueError("Invalid index audit")
    history.append({"url":url,"recorded_at":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),"revision":revision_state(work,url),"engines":records})
    if not history[-1]['revision'].get('google') and not any(r.get('url')==url for r in history[:-1]):
        history[-1]['discovery']='announcement_v1'
        queue_map(history[-1])
    rank_notice(url,history[-1]["recorded_at"])
    path.write_text(json.dumps(history[-400:],ensure_ascii=False,indent=2)+"\n")

# Verified pairs for the legacy sync wrapper on unchanged autoplay=1 embeds.
# Only the format of the digest differs. Preserve lifecycle prefixes.
LEGACY_VIDEOS={'e130b379aeb9e10192ea8174cbd65a7b9536d4492e07eed1ab97343e0221d7ba': '1b9da85698958f93035976e2354adbf2ba9c5e6ef8a6c122dcc77814cbfb89ae',
'71d6c4f43fe83e777e7a5587e0c2fe12e33f66acc834f31eddd429c1f36e46ec': '478942cd4c5037fa9d812141a22b637ad82f4541d2e76c1c0764583c1e2f9603',
'ecb2234d96e65fb07041a30370b31859578552bcecc7ca31b52821c85278c283': '9fbe922ca8a4752af42e5a42cf357fa7830069348409cbc69401a67a2bb4001a',
'bf8387e79680708b988f4934aaf36e8d11237443443a3e2424321100142a2aa5': '9d99b99996f95bc4a7bfa1da84c949c7e976dc8a9241fde81d7faf5282acb034',
'26c4af096e04a4fb5f71b9de366852231a5d2c92887de9de957735b4d0a2aef1': '89200713662edd7ed6f7dff3b910c7d937e9078cd6c230e8f6f5f588ce7390b3',
'729c0ddc2f189cd44e102de14291ec716bf84a8e5355cdf272bdc0f643db5aba': '8dc62af6eb2a518b19399f288b70312910e64740bb2bb10553f9fb61c9bc577a',
'de37a2faf48ef7604f607572539e5c5590c82e5d1e6e2ba34947062c1644cb4a': '14905b709dd7fa1b58d8a6bb0ae350c4ca403a4e9e0227712d29909424c5e3f7',
'c4a8d23d1b955b120d1bbc93b720d2ac1887a1bdc6d813a7b00ab8b71d646405': '57b877a4894a4c07a9c8cbcaeb71b4fb4d1167a702b4a96da40ded801ccb01df'}
def standard_google(value):
    if not isinstance(value,str):return value
    prefix,sep,digest=value.rpartition(':')
    return prefix+sep+LEGACY_VIDEOS.get(digest,digest)

def revision_state(work,url):
    google=json.loads((work/FILES[0]).read_text()).get('pages',{}).get(url)
    yandex=json.loads((work/FILES[1]).read_text()).get(url)
    return {'google':standard_google(google),'yandex':yandex}

def followup_result(evidence, row, current):
    # An indexed older copy is NOT verification of a new publication.
    from datetime import datetime
    result=dict(evidence)
    result['video_index']='unverified_by_url_inspection'
    engine=evidence['engine']
    observation=row.get('observed_google_live') if engine=='google' else None
    if observation and observation['digest']==current.get(engine):
        row=dict(row,recorded_at=observation['at'],revision={engine:observation['digest']})
        result['revision_source']='observed_state_not_receipt'
    try:
        crawl=datetime.fromisoformat(evidence['last_crawl'].replace('Z','+00:00'))
        minimum=datetime.fromisoformat(row['recorded_at'].replace('Z','+00:00'))
        fresh=crawl>=minimum
        result['crawl_comparison']='at_or_after_event' if fresh else 'before_event'
    except (KeyError,TypeError,ValueError,AttributeError):
        result['crawl_comparison']='unavailable'
        fresh=False
    revision=(row.get('revision') or {}).get(engine)
    if engine=='google':revision=standard_google(revision)
    bound=bool(revision) and revision==current.get(engine)
    result['crawl_is_fresh']=fresh
    result['revision_history_matches']=bound
    if engine=='google' and 'google_canonical' in evidence and not evidence['google_canonical']:
        evidence=dict(evidence,canonical_matches=None)
        result['canonical_matches']=None
    result['canonical_status']='confirmed' if evidence.get('canonical_matches') is True else 'different' if evidence.get('canonical_matches') is False else 'unavailable'
    result['current_revision_status']='confirmed' if fresh and bound and evidence.get('search_index')=='confirmed' and result['canonical_status']=='confirmed' else 'pending'
    result['pending_reasons']=[reason for reason,missing in (
        ('history_mismatch' if revision or current.get(engine) else 'revision_unavailable',not bound),('crawl_'+result['crawl_comparison'],not fresh),
        ('index_not_confirmed',evidence.get('search_index')!='confirmed'),
        ('canonical_'+result['canonical_status'],result['canonical_status']!='confirmed')) if missing]
    return result

YANDEX_MAX_CHECKS=8  # per publication, excluding the initial submission inspection

def followup_status(result):
    if result['current_revision_status']=='confirmed':
        return 'revision_confirmed'
    if result['engine']=='yandex':
        exact=(result.get('source')=='in_search_samples' and result.get('exact_url_in_search') is True)
        if ((exact or result.get('source')=='important_urls')
                and result.get('search_index')=='confirmed'
                and result['crawl_is_fresh'] and result['revision_history_matches']
                and result['canonical_status']=='unavailable'
                and not result.get('canonical_conflict_open')):
            return 'search_confirmed_only'
        if result['attempts']>=YANDEX_MAX_CHECKS:
            return 'review_required'
    if result['engine']=='google' and result.get('attempts',0)>=12:return 'review_required'
    return 'scheduled'

def followup_delay(result):
    if result['engine']=='google':
        if result.get('http') in (401,403,429):return 21600
        if result.get('reason') in ('ReadTimeout','ConnectTimeout') and result['attempts']==1:return 600
        return (900,1800,3600,7200,14400,28800)[min(5,max(0,result['attempts']-1))]
    if result.get('http') in (401,403,429) or result.get('canonical_conflict_open'):
        base=6*3600
    elif result.get('search_index')=='unavailable':
        base=900
    else:
        base=3600
    return min(86400,base*2**(result['attempts']-1))

def plan_engine(evidence, row, current, previous, now=None):
    """Reclassify saved evidence without advancing its clock, or record one new check."""
    result=followup_result(evidence,row,current)
    # Legacy journals retain one observation per engine, without a counter.
    result.pop('verification_gaps',None)
    result['attempts']=previous.get('attempts',1 if previous else 0)
    if now is not None:
        result['attempts']+=1
    if result['engine']=='yandex':
        canonical=result['canonical_status']
        result['canonical_conflict_open']=(canonical=='different' or
            (canonical=='unavailable' and (previous.get('canonical_conflict_open') is True
                                          or previous.get('canonical_matches') is False)))
    status=followup_status(result)
    result['followup_status']=status
    result['next_check']=None
    if status=='scheduled':
        result['next_check']=(previous.get('next_check') or 0) if now is None else int(now)+followup_delay(result)
    elif status=='search_confirmed_only':
        # The canonical remains unknown. It is a gap in proof, not a reason to poll.
        result['pending_reasons']=[]
        result['verification_gaps']=['canonical_unavailable']
    return result

def inspect_due(row, current, now):
    previous=row.get('inspection_followup',{})
    saved={e['engine']:e for e in previous.get('engines',[])}
    results={name:plan_engine(saved[name],row,current,saved[name])
             for name in SEARCH_ENGINES if name in saved}
    due=tuple(name for name in SEARCH_ENGINES if name not in results or
              (results[name]['next_check'] is not None and results[name]['next_check']<=now))
    if due:
        for item in inspect_search(row['url'],due):
            name=item['engine']
            results[name]=plan_engine(item,row,current,saved.get(name,{}),now)
    engines=[results[name] for name in SEARCH_ENGINES]
    deadlines=[e['next_check'] for e in engines if e['next_check'] is not None]
    if row.get('public_watch'):
        deadlines.append(int(now)+3600)
    # Strict completion stays independent of whether more requests can help.
    complete=not row.get('public_watch') and all(e['current_revision_status']=='confirmed' for e in engines)
    report={'mode':'read_only','complete':complete,'engines':engines,
            'checked_at':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()) if due else previous.get('checked_at'),
            'queue_status':'scheduled' if deadlines else 'closed'}
    if deadlines:
        report['next_check']=min(deadlines)
    return report

# Explicit owner removals, bounded by the Tilda trash timestamps (UTC).
# Keep receipts for audit and allow new publications that reuse an alias.
REMOVED_THROUGH={
    'https://tennis2025.ru/chwalinska_wang_xiyu_2512':1798209214,
    'https://tennis2025.ru/lys_wang_xinyu_2512':1798212332,
}
def retired_receipt(row):
    cutoff=REMOVED_THROUGH.get(row.get('url'))
    if not cutoff:return False
    from datetime import datetime
    try:return datetime.fromisoformat(row['recorded_at'].replace('Z','+00:00')).timestamp()<=cutoff
    except (KeyError,TypeError,ValueError,AttributeError):return False

def current_rows(history):
    latest={}
    for row in history:
        if re.fullmatch(r"https://tennis2025\.ru/[a-z0-9_-]{1,120}",row.get('url','')):
            latest[row['url']]=row
    return [row for row in latest.values() if not retired_receipt(row)]

def public_watch_html(html, expected):
    from bs4 import BeautifulSoup
    page=BeautifulSoup(html,'html.parser')
    section=page.select_one('[data-broadcast-status]')
    canonical=page.select_one('link[rel="canonical"]')
    host=section.select_one('[data-ts-watch="primary"]') if section else None
    heading=section.select_one('h1') if section else None
    templates=host.select('template[data-ts-stream="main"],template[data-ts-stream="1"]') if host else []
    template=templates[0] if len(templates)==1 else None
    views=host.select('[data-ts-view="main"],[data-ts-view="1"]') if host else []
    paired=template and len(views)==1 and views[0]['data-ts-view']==template['data-ts-stream']
    player=BeautifulSoup(template.decode_contents(),'html.parser').find('iframe') if template else None
    style=page.select_one('style#ts-watch-prominence')
    geo=page.select_one('script#ts-geo-v1')
    graphs=[]
    for tag in page.select('script[type="application/ld+json"]'):
        try:graphs.append(json.loads(tag.get_text() or tag.string or ''))
        except (TypeError,ValueError):pass
    dates=[x.get('datetime') for x in section.select('time[datetime]')] if section else []
    checks={
        'canonical': bool(canonical and canonical.get('href')==expected['canonical']),
        'marker': bool(section and section.get('data-broadcast-status')==expected['marker']),
        'graph_exact': expected['graph'] in graphs,
        'player_primary': bool(host and heading and heading.find_next_sibling() is host and paired),
        'embed_preserved': bool(player and player.get('src')==expected['main_embed'] and player.get('width') and player.get('height')),
        'reserved_view': bool(style and '56.25%' in style.get_text()),
        'geo_preserved': bool(geo and (geo.string or '').replace('\\r\\n','\\n')==expected['geo'].replace('\\r\\n','\\n')),
        'visible_dates': dates==expected['visible_dates'],
        'cover_preserved': bool(section and any(tag.get('src')==expected['cover'] for tag in section.select('img[src]'))),
        'support_copy': bool(section and len(section.select('[data-ts-copy-card]'))==1),
        'ads_preserved': all(page.select_one('script[data-page-id="'+i+'"]') for i in ('19245216','19372595')),
    }
    return checks

def public_watch_read(row, sitemap):
    import requests
    from datetime import datetime
    watch=row['public_watch']
    expected=watch['expected']
    result={'mode':'read_only','checked_at':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'status':'pending'}
    try:
        response=requests.get(row['url'],headers={'Cache-Control':'no-cache','User-Agent':'Tennis2025-public-verification/1.0'},timeout=(3,6),allow_redirects=False)
        result['http']=response.status_code
        if response.status_code!=200:return result
        checks=public_watch_html(response.content,expected)
        lastmod=sitemap.get(row['url'])
        result['sitemap_lastmod']=lastmod
        try:checks['sitemap_fresh']=datetime.fromisoformat(lastmod.replace('Z','+00:00')).timestamp()>=row['publication_epoch']
        except (AttributeError,ValueError,TypeError):checks['sitemap_fresh']=False
        result['checks']=checks
        if all(checks.values()):result['status']='html_verified_playback_pending'
    except Exception as exc:result['reason']=type(exc).__name__
    return result

def parse_sitemap(raw):
    from xml.etree import ElementTree as ET
    import gzip
    if raw.startswith(b'\x1f\x8b'):raw=gzip.decompress(raw)
    if len(raw)>12000000 or b'<!DOCTYPE' in raw.upper():raise ValueError('invalid XML')
    root=ET.fromstring(raw)
    if root.tag.split('}')[-1]!='urlset':raise ValueError('not urlset')
    urls={}
    for row in root.findall('{*}url'):
        loc=(row.findtext('{*}loc') or '').strip()
        if loc.startswith('https://tennis2025.ru/'):
            urls[loc]=(row.findtext('{*}lastmod') or '').strip()
    if not urls:raise ValueError('no site URLs')
    return urls

def read_watch_sitemap():
    import requests
    base='https://tennis2025.ru/sitemap.xml'
    errors=[]
    for n,suffix in enumerate(('', '?ts-watch='+str(int(time.time())//60),'')):
        try:
            if n:time.sleep(n*2)
            headers={'Accept':'application/xml, text/xml, */*','User-Agent':'Tennis2025-public-verification/1.0','Accept-Encoding':'gzip, deflate'}
            if n:headers['Cache-Control']='no-cache'
            response=requests.get(base+suffix,timeout=(4,10),allow_redirects=False,headers=headers)
            if response.status_code!=200:
                errors.append(str(response.status_code))
                if response.status_code==429:break
                continue
            urls=parse_sitemap(response.content)
            print('TS_SITEMAP_OK',len(urls),n+1,errors,flush=True)
            return urls
        except Exception as exc:errors.append(type(exc).__name__)
    print('TS_SITEMAP_UNAVAILABLE',errors,flush=True)
    return {}

def video_search_report(urls, post, token, today):
    from datetime import timedelta
    from urllib.parse import quote
    site='https://tennis2025.ru/'
    targets={u for u in urls if re.fullmatch(r'https://tennis2025\.ru/[a-z0-9_-]{1,120}',u)}
    if not targets:return {}
    start=today-timedelta(days=3)
    response=post('https://www.googleapis.com/webmasters/v3/sites/'+quote(site,safe='')+'/searchAnalytics/query',
        headers={'Authorization':'Bearer '+token},timeout=12,allow_redirects=False,
        json={'type':'video','dimensions':['page','date'],'startDate':start.isoformat(),
              'endDate':today.isoformat(),'dataState':'all','rowLimit':25000})
    counts={u:{} for u in sorted(targets)}
    if response.status_code!=200:
        print('VIDEO_SEARCH_HTTP',response.status_code,flush=True)
        return {}
    for row in response.json().get('rows',[]):
        keys=row.get('keys',[])
        if len(keys)!=2:continue
        url,day=keys
        if url in counts and start.isoformat()<=day<=today.isoformat() and row.get('impressions',0)>0:
            counts[url][day]=row['impressions']
    for url,days in counts.items():
        print('VIDEO_SEARCH_GOOGLE',url,json.dumps({'impressions_pt':days,'video_id_verified':False,
              'state':'url_seen_in_video_search' if days else 'no_evidence'}),flush=True)
    return counts

_video_daily=None
def daily_video_probe(history):
    global _video_daily
    from datetime import datetime
    from zoneinfo import ZoneInfo
    today=datetime.now(ZoneInfo('America/Los_Angeles')).date()
    slot=(today,int(time.time()//21600))
    if _video_daily==slot or not history:return
    targets=[r['url'] for r in sorted(current_rows(history),key=lambda r:r.get('recorded_at',''),reverse=True)[:40]]
    def probe():
        try:
            import requests
            from inspect_index import service_token
            video_search_report(targets,requests.post,service_token(),today)
        except Exception as exc:
            print('VIDEO_SEARCH_PENDING',type(exc).__name__,flush=True)
    threading.Thread(target=probe,daemon=True).start()
    _video_daily=slot

def push_receipt(git,work):
    # Only reconcile already recorded local changes. No remote API replay.
    for attempt in range(3):
        try:
            git("push","origin","HEAD:main")
            return
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
            if attempt==2:raise
            time.sleep(2**attempt)
        git("fetch","origin","main")
        head=git("rev-parse","HEAD").strip()
        remote=git("rev-parse","FETCH_HEAD").strip()
        if head==remote or git("merge-base","HEAD","FETCH_HEAD").strip()==head:
            git("merge","--ff-only","FETCH_HEAD")
            return
        base=git("rev-parse","HEAD^").strip()
        if base==remote:continue
        if git("merge-base","HEAD","FETCH_HEAD").strip()!=base:
            raise RuntimeError("unexpected indexing history")
        paths=git("diff","--name-only","HEAD^","HEAD").decode().splitlines()
        if not set(paths)<=set(FILES+["render_pending.json",HOLD]):raise RuntimeError("unexpected receipt path")
        changes={}
        for name in paths:
            def read(ref):
                if name==HOLD and not git("ls-tree","--name-only",ref,"--",name).strip():return {}
                return json.loads(git("show",ref+":"+name))
            before,local,upstream=read("HEAD^"),read("HEAD"),read("FETCH_HEAD")
            if name==FILES[0] and before.get('day')==local.get('day')==upstream.get('day'):
                delta=local.get('count',0)-before.get('count',0)
                if delta>0 and upstream.get('count',0)>before.get('count',0):
                    local['count']=before['count']
                    upstream['count']+=delta
            changes[name]=merge_receipt(before,local,upstream)
        # This is an isolated disposable clone. Keep all unrelated remote changes.
        git("switch","--detach","FETCH_HEAD")
        for name,data in changes.items():
            (work/name).write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
        git("add","--",*paths)
        if not git("diff","--cached","--name-only"):return
        git("-c","user.name=Tennis2025","-c","user.email=bot@users.noreply.github.com","commit","-m","Reconcile indexing receipts")

def merge_receipt(base,ours,theirs):
    if ours==base:return theirs
    if theirs==base or ours==theirs:return ours
    if all(isinstance(v,dict) for v in (base,ours,theirs)):
        missing=object()
        out=dict(theirs)
        for k in set(base)|set(ours):
            value=merge_receipt(base.get(k,missing),ours.get(k,missing),theirs.get(k,missing))
            if value is missing:out.pop(k,None)
            else:out[k]=value
        return out
    if all(isinstance(v,list) for v in (base,ours,theirs)) and ours[:len(base)]==base and theirs[:len(base)]==base:
        return theirs+[x for x in ours[len(base):] if x not in theirs]
    raise RuntimeError("conflicting receipt; review required")

HOLD='render_uncertain.json'
def holds(work):
    path=work/HOLD
    return json.loads(path.read_text()) if path.exists() else {}

def public_phase(url):
    if not re.fullmatch(r'https://tennis2025\.ru/[a-z0-9_-]{1,120}',url):return None
    try:
        import requests
        from bs4 import BeautifulSoup
        r=requests.get(url,timeout=(3,5),allow_redirects=False,headers={'Cache-Control':'no-cache'})
        if r.status_code!=200:return None
        doc=BeautifulSoup(r.content.decode('utf-8'),'html.parser')
        if not doc.find('link',rel='canonical',href=url):return None
        if doc.select_one('[data-broadcast-status="ended"]'):return 'ended'
        if doc.select_one('[data-ts-ok-live]') or doc.select_one('[data-ts-start-label]'):return 'live'
        if doc.select_one('[data-broadcast-status="scheduled"]'):return 'upcoming'
    except Exception:return None

def advanced(before,after):
    return (before,after) in {('upcoming','live'),('upcoming','ended'),('live','ended')}

def reconcile(work,git):
    path=work/'render_pending.json'
    audit=work/'render_audit.json'
    if not audit.exists():return
    history=json.loads(audit.read_text())
    queue=json.loads(path.read_text()) if path.exists() else {}
    held=holds(work)
    now=int(time.time())
    changed=False
    for url,state in list(queue.items()):
        if state!='inflight' and state!='retry' and not isinstance(state,list):continue
        if not re.fullmatch(r'https://tennis2025\.ru/[a-z0-9_-]{1,120}',url):continue
        # No live owner in this single-worker critical section. Avoid racing a rolling deploy.
        stamp=git('log','-1','--format=%ct','-S',url,'--',path.name).strip()
        if not stamp.isdigit() or now-int(stamp)<900:continue
        phase=public_phase(url)
        source='public'
        if not phase:
            # A persisted terminal revision can only prevent replay. Never infer LIVE.
            if not re.fullmatch(r'ended:[0-9a-f]{64}',revision_state(work,url).get('google') or ''):continue
            phase='ended'
            source='history_only'
        held[url]=dict(phase=phase,phase_source=source,claimed=int(stamp),quarantined=now,reason='missing_receipt' if state=='inflight' else 'failure_for_review',previous=state,
                       last_known=revision_state(work,url))
        del queue[url]
        print('INDEX_QUARANTINE_NO_REPLAY',url,phase,flush=True)
        changed=True
    if changed:
        for p,data in ((path,queue),(work/HOLD,held)):
            p.write_text(json.dumps(data,sort_keys=True,indent=2)+'\n')
            git('add','--',p.name)
    # Keep original receipts immutable. A changed phase is a separate observation,
    # never proof of acceptance. Do not bind another engine to it.
    dirty=False
    for row in current_rows(history):
        url=row['url']
        old=row.get('revision') or {}
        if row.get('public_watch') or not old.get('google'):continue
        prior=old['google']
        if not isinstance(prior,str) or prior.split(':')[-1] not in LEGACY_VIDEOS:continue
        current=revision_state(work,url)
        equal=standard_google(prior)==current.get('google')
        prev=row.get('inspection_followup',{})
        if equal and not row.get('legacy_equivalence'):
            row['legacy_equivalence']={'google':current['google'],'verified_at':now}
            for item in prev.get('engines',[]):
                if item.get('engine')=='google':
                    item.update(plan_engine(item,row,current,item))
                    if item['followup_status']=='scheduled':item['next_check']=0
            prev.update(queue_status='scheduled',next_check=0,complete=False)
            row['inspection_followup']=prev
            dirty=True
        elif (not equal and prior.startswith('upcoming:') and
              standard_google(prior)[9:]==current.get('google') and url in held and held[url]['phase']=='live'
              and not row.get('observed_google_live')):
            row['observed_google_live']={'digest':current['google'],'at':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime(now))}
            if prev:row['pre_live_inspection']=prev
            row['inspection_followup']={'next_check':0,'queue_status':'scheduled'}
            dirty=True
    if dirty:
        audit.write_text(json.dumps(history,ensure_ascii=False,indent=2)+'\n')
        git('add','--',audit.name)
    if changed or dirty:
        git('-c','user.name=Tennis2025','-c','user.email=bot@users.noreply.github.com','commit','-m','Reconcile verified video aliases and isolate incomplete deliveries [skip actions]')
        push_receipt(git,work)
        print('INDEX_RECONCILED',len(queue),len(held),flush=True)

def followup_pass(work,git):
    # Durable read-only queue: latest event per URL, never the submission queue.
    # Store only observations in the existing audit journal. No URL submission or page writes.
    path=work/'render_audit.json'
    if not path.exists():return
    history=json.loads(path.read_text())
    try:rank_restore(history)
    except Exception as exc:print("TS_MATCH_RESTORE",type(exc).__name__,flush=True)
    try:daily_video_probe(history)
    except Exception as exc:print('VIDEO_SEARCH_PENDING',type(exc).__name__,flush=True)
    now=time.time()
    due=[]
    for row in current_rows(history):
        previous=row.get('inspection_followup',{})
        if previous.get('complete') or previous.get('queue_status')=='closed' or previous.get('next_check',0)>now:continue
        due.append(row)
    if not due:return
    ordered=sorted(due,key=lambda x:x.get('inspection_followup',{}).get('next_check',0))
    selected=ordered[:2]+sorted(ordered[2:],key=lambda x:x.get('recorded_at',''),reverse=True)[:6]
    sitemap=read_watch_sitemap() if any(row.get('public_watch') for row in selected) else {}
    inspection_budget=time.monotonic()+32
    for row in selected:
        if time.monotonic()>inspection_budget:break
        url=row['url']
        if row.get('public_watch'):
            row['public_watch']['observation']=public_watch_read(row,sitemap)
            if row['public_watch']['observation']['status']=='pending':
                row.setdefault('inspection_followup',{})['next_check']=int(now+900)
                print('PUBLIC_WATCH_READ_ONLY',url,'pending',flush=True)
                continue
        current=revision_state(work,url)
        row['inspection_followup']=inspect_due(row,current,now)
        print('INDEX_READ_ONLY',url,json.dumps(row['inspection_followup'],ensure_ascii=False),flush=True)
    path.write_text(json.dumps(history,ensure_ascii=False,indent=2)+'\n')
    git('add','--',path.name)
    if git('diff','--cached','--name-only'):
        git('-c','user.name=Tennis2025','-c','user.email=bot@users.noreply.github.com','commit','-m','Record read-only index inspection follow-up [skip actions]')
        push_receipt(git,work)

def missing_final(row,current,now):
    from datetime import datetime
    if row.get('public_watch') or not row.get('revision'):return []
    try:age=now-datetime.fromisoformat(row['recorded_at'].replace('Z','+00:00')).timestamp()
    except Exception:return []
    if not 0<=age<=86400:return []
    return [i for i,k in enumerate(('google','yandex')) if current.get(k)==(standard_google(row['revision'].get(k)) if k=='google' else row['revision'].get(k)) and re.fullmatch(r'(?:upcoming:)?[a-f0-9]{64}',current.get(k) or '')]

def public_final(url):
    import requests
    from bs4 import BeautifulSoup
    from datetime import datetime
    r=requests.get(url,timeout=(3,6),allow_redirects=False,headers={'Cache-Control':'no-cache'})
    if r.status_code!=200:return False
    doc=BeautifulSoup(r.content.decode('utf-8'),'html.parser')
    if not doc.find('link',rel='canonical',href=url) or not doc.select_one('[data-broadcast-status="ended"]'):return False
    if 'Матч завершён' not in doc.get_text(' ',strip=True):return False
    for script in doc.select('script[type="application/ld+json"]'):
        graph=json.loads(script.string or '{}')
        if not isinstance(graph,dict):continue
        nodes=graph.get('@graph',[])
        ends=[n.get('endDate') for n in nodes if n.get('@type')=='SportsEvent']
        for n in nodes:
            if n.get('@type')!='VideoObject':continue
            pub=n.get('publication') or {}
            end=pub.get('endDate')
            if pub.get('@type')=='BroadcastEvent' and end and ends==[end] and n.get('embedUrl'):
                if datetime.fromisoformat(pub['startDate']).timestamp()<datetime.fromisoformat(end).timestamp()<=time.time():return True
    return False

def recovery_rows(work):
    path=work/'render_audit.json'
    if not path.exists():return []
    rows=current_rows(json.loads(path.read_text()))
    return [(x['url'],(current,engines)) for x in reversed(rows) if (engines:=missing_final(x,(current:=revision_state(work,x['url'])),time.time()))][:8]

pending_checks={}
def inspect_pending(target):
    # A missing receipt is not a failed submission. Never replay it automatically.
    now=time.monotonic()
    count,due=pending_checks.get(target,(0,0))
    if count>=3 or now<due:return
    pending_checks[target]=(count+1,now+3600)
    evidence=inspect_search(target)
    status={x["engine"]:x["search_index"] for x in evidence}
    if all(status.get(e)=="confirmed" for e in SEARCH_ENGINES):
        pending_checks[target]=(3,now)
    print("TS_PENDING_INSPECTION",target,json.dumps(status),flush=True)


# Read-only discovery from the existing publication feed and static schedule.
# No new service, cron, paid API, or public endpoint.
from datetime import datetime as RankTime, timedelta as RankDelta, timezone as RankZone
import unicodedata as _ud
from prestart import Deadlines
T60=Deadlines()
RANK_COOLDOWN={}
RANK_SITE='https://tennis2025.ru/'
RANK_LOCK=threading.Lock()
RANK_WAKE=threading.Event()
RANK_PENDING={}
RANK_TRACK={}
RANK_SEEN={}
# Permanent redirect verified against project 11765689. History stays immutable.
RANK_MOVES={'noskova_sakkari_2027_0201':'samson_sakkari_2027_0201'}



# An announcement has no eligible Google Indexing API payload. Submit only
# the existing first-party sitemap; never treat a sitemap receipt as indexing.
MAP_URL=RANK_SITE+'sitemap.xml'
MAP_WAKE=threading.Event()
MAP_JOBS={}
MAP_DONE=set()

def queue_map(row):
    url=row.get('url','')
    if row.get('discovery')!='announcement_v1' or not re.fullmatch(r'https://tennis2025\.ru/[a-z0-9_-]{1,120}',url):return
    stamp=RankTime.fromisoformat(row['recorded_at'].replace('Z','+00:00')).timestamp()
    if not -60<=time.time()-stamp<86400:return
    with RANK_LOCK:
        if url in MAP_DONE or url in MAP_JOBS:return
        MAP_JOBS[url]=(stamp,0,0)
    MAP_WAKE.set()

def refresh_public_map(url,lastmod):
    try:
        modified=RankTime.fromisoformat(lastmod.replace('Z','+00:00'))
        if not modified.tzinfo or not 0<=time.time()-modified.timestamp()<7*86400:return
    except (ValueError,AttributeError):return
    with RANK_LOCK:
        if url in MAP_JOBS:return
        MAP_JOBS[url]=(modified.timestamp(),0,0)
    MAP_WAKE.set()
    print('TS_T60_MAP_CHECK',url,flush=True)

def map_access():
    import requests
    from inspect_index import service_token
    from urllib.parse import quote
    headers={'Authorization':'Bearer '+service_token()}
    for prop in (RANK_SITE,'sc-domain:tennis2025.ru'):
        site='https://www.googleapis.com/webmasters/v3/sites/'+quote(prop,safe='')
        r=requests.get(site,headers=headers,timeout=5,allow_redirects=False)
        level=r.json().get('permissionLevel') if r.status_code==200 else r.status_code
        print('TS_ANNOUNCE_ACCESS',prop,level,flush=True)
        if level in ('siteOwner','siteFullUser'):
            return site+'/sitemaps/'+quote(MAP_URL,safe=''),headers
    raise PermissionError('sitemap access unavailable')

def put_main_map(endpoint):
    import requests
    from google.oauth2.service_account import Credentials
    from google.auth.transport.requests import Request
    info=json.loads(ENV['GOOGLE_SERVICE_ACCOUNT_JSON'])
    if info.get('token_uri')!='https://oauth2.googleapis.com/token':raise ValueError('token endpoint')
    cred=Credentials.from_service_account_info(info,scopes=['https://www.googleapis.com/auth/webmasters'])
    transport=Request()
    def bounded(*args,**kwargs):
        kwargs['timeout']=6
        return transport(*args,**kwargs)
    cred.refresh(bounded)
    return requests.put(endpoint,headers={'Authorization':'Bearer '+cred.token},timeout=8,allow_redirects=False).status_code

def map_pass(jobs):
    import requests
    from bs4 import BeautifulSoup
    urls=read_watch_sitemap()
    ready=set()
    for url in jobs:
        if url not in urls:continue
        try:
            page=requests.get(url,timeout=(3,6),allow_redirects=False)
            if page.status_code!=200:continue
            raw=page.content.decode('utf-8','replace')
            soup=BeautifulSoup(raw,'html.parser')
            if [x.get('href') for x in soup.select('link[rel="canonical"]')]!=[url]:continue
            rules=[page.headers.get('X-Robots-Tag','')]+[m.get('content','') for m in soup.select('meta[name]') if m['name'].lower() in ('robots','googlebot')]
            if re.search(r'\b(noindex|none)\b',' '.join(rules),re.I):continue
            if not any(e['start']>time.time() for e in rank_parse(raw,url[len(RANK_SITE):])):continue
            ready.add(url)
        except Exception as exc:print('TS_ANNOUNCE_CHECK',url,type(exc).__name__,flush=True)
    if not ready:return set()
    endpoint,headers=map_access()
    r=requests.get(endpoint,headers=headers,timeout=6,allow_redirects=False)
    if r.status_code not in (200,404):raise ValueError('map read '+str(r.status_code))
    doc=r.json() if r.status_code==200 else {}
    if doc.get('isPending'):return set()
    def epoch(key):
        return RankTime.fromisoformat(doc[key].replace('Z','+00:00')).timestamp() if doc.get(key) else 0
    sent=epoch('lastSubmitted')
    if not int(doc.get('errors') or 0) and max(sent,epoch('lastDownloaded'))>=max(jobs[u][0] for u in ready):
        print('TS_ANNOUNCE_MAP_ALREADY_CURRENT',sorted(ready),flush=True)
        return ready
    if time.time()-sent<300:return set()
    status=put_main_map(endpoint)
    print('TS_ANNOUNCE_MAP_PUT',status,sorted(ready),flush=True)
    if status in (200,204):
        for delay in (8,30):
            time.sleep(delay)
            try:
                reply=requests.get(endpoint,headers=headers,timeout=6,allow_redirects=False)
                reply.raise_for_status()
                result=reply.json()
                print('TS_MAP_RECEIPT',json.dumps({k:result.get(k) for k in ('lastSubmitted','lastDownloaded','isPending','errors','warnings')}),flush=True)
                if not result.get('isPending') and result.get('lastDownloaded')!=doc.get('lastDownloaded'):break
            except Exception as exc:print('TS_MAP_RECEIPT_PENDING',type(exc).__name__,flush=True)
        return ready
    return set()

def watch_announcements():
    if not enabled():return
    try:map_access()
    except Exception as exc:print('TS_ANNOUNCE_PERMISSION_CHECK',type(exc).__name__,flush=True)
    while enabled():
        MAP_WAKE.clear()
        with RANK_LOCK:
            jobs={u:j for u,j in MAP_JOBS.items() if j[1]<=time.time()}
            delay=min([600]+[j[1]-time.time() for j in MAP_JOBS.values()])
        if not jobs:
            MAP_WAKE.wait(max(1,delay))
            continue
        done=set()
        try:done=map_pass(jobs)
        except Exception as exc:print('TS_ANNOUNCE_MAP_RETRY',type(exc).__name__,flush=True)
        with RANK_LOCK:
            for url,(stamp,_,n) in jobs.items():
                if url in done or time.time()-stamp>=86400:
                    if url not in done:print('TS_ANNOUNCE_MAP_EXPIRED',url,flush=True)
                    MAP_JOBS.pop(url,None)
                    MAP_DONE.add(url)
                else:
                    MAP_JOBS[url]=(stamp,time.time()+(60,300,900,3600)[min(n,3)],n+1)

def rank_notice(url,stamp):
    if not isinstance(url,str) or not re.fullmatch(r'https://tennis2025\.ru/[a-z0-9_-]{1,120}',url):return
    slug=url[len(RANK_SITE):]
    if slug in RANK_MOVES:
        print('TS_MATCH_MOVED',slug,RANK_MOVES[slug],flush=True)
        slug=RANK_MOVES[slug]
    with RANK_LOCK:
        if RANK_SEEN.get(slug,'')>=stamp:return
        RANK_SEEN[slug]=stamp
        RANK_PENDING[slug]=0
    RANK_WAKE.set()

def rank_restore(history):
    floor=time.time()-14*86400
    for row in reversed(current_rows(history)):
        try:
            if row.get('url','').removeprefix(RANK_SITE) not in RANK_MOVES:
                queue_map(row)
            stamp=row['recorded_at']
            if RankTime.fromisoformat(stamp.replace('Z','+00:00')).timestamp()>=floor:
                rank_notice(row['url'],stamp)
        except (TypeError,KeyError,ValueError,AttributeError):continue

def rank_words(text):
    text=text.casefold().replace('ё','е').replace('ł','l').replace('ø','o').replace('đ','d').replace('ı','i')
    text=''.join(c for c in _ud.normalize('NFD',text.replace('й','\ue000')) if not _ud.combining(c))
    return re.findall('[a-zа-я]+',text.replace('\ue000','й').lower())

def rank_family(label,variants,explicit=None):
    if explicit and isinstance(explicit,str) and label.endswith(' '+explicit):return explicit
    words=label.split()
    if not words:return ''
    splits=[' '.join(words[i:]) for i in range(1,len(words)) if ' '.join(words[i:]+words[:i]) in variants]
    if len(splits)==1:return splits[0]
    if len(words)<=2:return words[-1]
    return label

def rank_event(event):
    start=RankTime.fromisoformat(event['startDate'].replace('Z','+00:00'))
    if not start.tzinfo:raise ValueError('missing zone')
    people=event.get('competitor') or event.get('performer') or []
    if isinstance(people,dict):people=[people]
    players=[]
    for p in people:
        members=p.get('athlete') or p.get('member') or [p]
        players.extend(members if isinstance(members,list) else [members])
    if not players:
        players=[{'name':x.strip()} for x in re.split(r'\s+(?:—|–|/)\s+',event.get('name',''))]
    if len(players) not in (2,4):raise ValueError('unresolved competitors')
    ru=[];latin=[]
    for p in players:
        name=p['name'].strip()
        variants=p.get('alternateName') or []
        if isinstance(variants,str):variants=[variants]
        variants=[x for x in variants if isinstance(x,str)]
        choices=[name]+variants
        for dest,pattern in ((ru,'[а-яё]'),(latin,'[a-z]')):
            label=next((x for x in choices if re.search(pattern,x,re.I) and '.' not in x),'')
            fam=rank_family(label,choices,p.get('familyName'))
            if dest is latin and label.split()[:1] in (['Wang'],['Zhang'],['Bu']) and len(label.split())==2:
                fam=label.split()[0]
            forms=[rank_words(fam)]
            if dest is ru:
                alias={'хвалинска':'хвалинская','ямалапалли':'ямалапали','музетти':'мусетти'}.get(fam.casefold())
                if alias:forms.append(rank_words(alias))
                for alt in variants:
                    if ' ' in label and alt.startswith(label.rsplit(' ',1)[0]+' ') and '.' not in alt and len(alt.split())==len(label.split())==2:
                        forms.append(rank_words(alt.split()[-1]))
            dest.append([x for i,x in enumerate(forms) if x and x not in forms[:i]])
    if not all(ru) and not all(latin):raise ValueError('missing names')
    return dict(ru=ru,latin=latin,start=start.timestamp())

def rank_parse(raw,slug):
    url=RANK_SITE+slug
    records=[]
    for doc in re.findall(r'<script\b[^>]*\btype=["\x27]application/ld\+json["\x27][^>]*>(.*?)</script>',raw,re.S|re.I):
        try:data=json.loads(doc)
        except ValueError:continue
        for n in data if isinstance(data,list) else data.get('@graph',[data]) if isinstance(data,dict) else []:
            if isinstance(n,dict) and n.get('@type')=='SportsEvent' and (n.get('url')==url or str(n.get('@id','')).startswith(url+'#')):
                records.append(n)
    if not records:raise ValueError('event not available')
    events=[]
    for n in records:
        for event in n.get('subEvent') or [n]:
            if not isinstance(event,dict):continue
            try:events.append(rank_event(event))
            except (ValueError,KeyError,TypeError,AttributeError):continue
    if not events:raise ValueError('participants pending')
    return events

def rank_match(q,parts):
    words=rank_words(q)
    for choices in parts:
        found=False
        for form in choices:
            for i in range(len(words)-len(form)+1):
                if words[i:i+len(form)]==form:
                    del words[i:i+len(form)]
                    found=True
                    break
            if found:break
        if not found:return False
    return bool(parts)

def position_summary(rows,event,lang,prior=False):
    buckets={}
    for day,query,position,shows,clicks in rows:
        if not day or not shows or shows<=0 or not position or position<1:continue
        if prior and (RankTime.fromisoformat(day).replace(tzinfo=RankZone(RankDelta(hours=3)))+RankDelta(days=1)).timestamp()>event['start']:continue
        if not rank_match(query,event[lang]):continue
        a=buckets.setdefault(day,[0,0,0])
        a[0]+=position*shows
        a[1]+=shows
        a[2]+=clicks or 0
    return {d:[round(s/n,2),int(n),int(c)] for d,(s,n,c) in buckets.items()}

def rank_schedule(page):
    now=time.time()
    clocks={}
    for row in page.select('.ts-match'):
        a=row.select_one('a.ts-link[href]')
        clock=row.select_one('time[datetime]')
        if not a or not clock:continue
        slug=a['href'].removeprefix(RANK_SITE).lstrip('/')
        if not re.fullmatch('[a-z0-9_-]{1,120}',slug):continue
        try:dt=RankTime.fromisoformat(clock['datetime'])
        except (TypeError,ValueError):continue
        if dt.tzinfo and now-86400<dt.timestamp()<now+7*86400:
            clocks.setdefault(slug,[]).append(dt.timestamp())
            match_notice(RANK_SITE+slug,dt)
            with RANK_LOCK:
                if slug in RANK_SEEN:continue
                RANK_SEEN[slug]=RankTime.now(RankZone.utc).isoformat()
                RANK_PENDING[slug]=0
            RANK_WAKE.set()
    for slug,starts in clocks.items():T60.observe(slug,starts,schedule=True)

# Before-start observations are independent of video submission receipts.
# Emit only aggregate statistics, never raw searches or tokens.
PRE_COOLDOWN={}
PRE_DONE={}
PRE_DISCOVERY={}
def discovery_backoff(slug,info,version):
    # Read-only, per publication. Never resubmit on timeouts or inferred absence.
    if info.get('http') in (401,403,429) or info.get('search_index')=='confirmed':
        PRE_DISCOVERY.pop(slug,None)
        return
    prev,count,_=PRE_DISCOVERY.get(slug,(None,0,0))
    if prev!=version:count=0
    unknown=info.get('coverage_state','').casefold()=='url is unknown to google'
    transient=info.get('search_index')=='unavailable'
    seconds=(600,1200,2400,3600)[min(3,count)] if (unknown or transient) else 3600
    PRE_DISCOVERY[slug]=(version,count+1,seconds)
    if unknown:
        print('TS_GOOGLE_DISCOVERY '+slug+' unknown_url inspect_again_seconds='+str(seconds),flush=True)

def read_pre_engine(url,engine):
    info=inspect_search(url,(engine,))[0]
    if (engine=='google' and info.get('search_index')=='unavailable' and
            info.get('http') in (None,502,503,504) and
            info.get('reason') in (None,'ConnectTimeout','ReadTimeout','ConnectionError')):
        time.sleep(2)
        info=inspect_search(url,(engine,))[0]
        info['read_retry']=True
    return info
def pre_delay(events,now):
    future=[e['start']-now for e in events if e['start']>now]
    if not future:return 21600
    remaining=min(future)
    if remaining>86400:return min(21600,max(600,remaining-86400))
    if remaining>10800:return min(3600,max(600,remaining-10800))
    return 1200

def pre_visible(events,now):
    # Match the seven-day public schedule. Keep the existing low-frequency
    # pre_delay and quota cooldowns outside the final 24 hours.
    return any(0 < e['start']-now <= 7*86400 for e in events)

def pre_index(slug,events):
    now=time.time()
    if not pre_visible(events,now):return
    url=RANK_SITE+slug
    version=RANK_SEEN.get(slug)
    # Expire per-URL notes, and discard evidence when the publication changes.
    for key in list(PRE_DONE):
        if key[0] not in RANK_TRACK or PRE_DONE[key][0]!=RANK_SEEN.get(key[0]):
            PRE_DONE.pop(key,None)
    for engine in SEARCH_ENGINES:
        if PRE_COOLDOWN.get(engine,0)>now:continue
        old=PRE_DONE.get((slug,engine))
        if old and old[0]==version and now-old[1]<7200:continue
        info=read_pre_engine(url,engine)
        if engine=='google':discovery_backoff(slug,info,version)
        if info.get('http') in (401,403,429):
            PRE_COOLDOWN[engine]=time.time()+21600
        stamp=time.time()
        if not any(e['start']>stamp for e in events):continue
        if info.get('search_index')=='confirmed':
            PRE_DONE[slug,engine]=(version,stamp)
        fields={k:info[k] for k in ('checked_at','search_index','http','source','verdict','last_crawl',
                'exact_url_in_search','google_canonical','fetch_state','indexing_state','reason',
                'coverage_state','robots_state','sitemap_count','main_sitemap','referrer_count','from_home','read_retry') if k in info}
        print('TS_PRE_INDEX '+slug+' '+engine+' '+json.dumps(fields),flush=True)

def pre_metric(rows,event,lang):
    n=clicks=exact_n=0
    weighted=exact=0.
    parts=event[lang]
    for day,q,pos,shows,c in rows:
        if not shows or shows<1 or not pos or pos<1 or not rank_match(q,parts):continue
        weighted+=pos*shows
        n+=shows
        clicks+=c or 0
        words=rank_words(q)
        if sum(max((len(f) for f in choices if any(words[j:j+len(f)]==f for j in range(len(words)))),default=0)
               for choices in parts)==len(words):
            exact+=pos*shows
            exact_n+=shows
    return dict(impressions=int(n),clicks=int(clicks),avg=round(weighted/n,2) if n else None,
                top10_avg=weighted<=10*n if n else None,exact_impressions=int(exact_n),
                exact_avg=round(exact/exact_n,2) if exact_n else None,exact_top10_avg=exact<=10*exact_n if exact_n else None)

def pre_report(engine,slug,i,event,rows,checkpoint=False):
    now=time.time()
    if not now<event['start']<=now+86400:return
    result={lang:pre_metric(rows,event,lang) for lang in ('ru','latin')}
    result.update(as_of=int(now),start=int(event['start']),scope='available_before_start')
    if checkpoint:
        result['scope']='t60_available_averages'
        result['latest_day']=max((day for day,q,p,n,c in rows if n and p and
            any(rank_match(q,event[lang]) for lang in ('ru','latin'))),default=None)
        print('TS_T60_POSITION '+slug+' '+engine+' '+str(i)+' '+json.dumps(result),flush=True)
        return
    print('TS_PRE_POSITION '+slug+' '+engine+' '+str(i)+' '+json.dumps(result),flush=True)

def match_positions(engine,targets,checkpoint=False):
    import requests
    from datetime import datetime,timezone
    from urllib.parse import quote
    site='https://tennis2025.ru/'
    def fetch(method,url,**kw):
        for attempt in range(2):
            try:
                r=requests.request(method,url,timeout=(4,15),allow_redirects=False,**kw)
                if r.status_code not in (502,503,504) or attempt:return r
            except (requests.Timeout,requests.ConnectionError):
                if attempt:raise
            time.sleep(2)
    if engine=='google':
        from inspect_index import service_token
        headers={'Authorization':'Bearer '+service_token()}
        endpoint='https://www.googleapis.com/webmasters/v3/sites/'+quote(site,safe='')+'/searchAnalytics/query'
    else:
        headers={'Authorization':'OAuth '+ENV['YANDEX_OAUTH_TOKEN']}
        base='https://api.webmaster.yandex.net/v4/user'
        user=fetch('GET',base,headers=headers)
        user.raise_for_status()
        endpoint=base+'/'+str(int(user.json()['user_id']))+'/hosts/https:tennis2025.ru:443/query-analytics/list'
        control=None if checkpoint else fetch('POST',endpoint,headers=headers,json={'text_indicator':'URL','limit':100})
        if control is not None and control.status_code==200:
            dates=[f['date'] for item in control.json().get('text_indicator_to_statistics',[]) for f in item.get('statistics',[]) if f['field']=='IMPRESSIONS' and f.get('value')]
            print('TS_MATCH_LATEST yandex '+max(dates,default='unknown'),flush=True)
    for slug,events in targets.items():
        url=site+slug
        try:
            rows=[]
            if engine=='google':
                payload={'type':'web','dimensions':['page','query','date'],'startDate':(datetime.now(timezone.utc)-RankDelta(days=14)).date().isoformat(),
                         'endDate':datetime.now(timezone.utc).date().isoformat(),'dataState':'all','rowLimit':25000,
                         'dimensionFilterGroups':[{'filters':[{'dimension':'page','operator':'equals','expression':url}]}]}
                r=fetch('POST',endpoint,headers=headers,json=payload)
                r.raise_for_status()
                data=r.json().get('rows',[])
                for row in data:
                    page,q,d=row['keys']
                    if page==url:rows.append((d,q,row.get('position'),row.get('impressions'),row.get('clicks')))
                total=len(data)
            else:
                payload={'text_indicator':'QUERY','device_type_indicator':'ALL','search_location':'WEB_LOCATION',
                         'filters':{'text_filters':[{'text_indicator':'URL','operation':'TEXT_MATCH','value':url}]},
                         'limit':500,'offset':0}
                total=1
                while payload['offset']<total and payload['offset']<5000:
                    r=fetch('POST',endpoint,headers=headers,json=payload)
                    r.raise_for_status()
                    doc=r.json()
                    total=doc['count']
                    data=doc.get('text_indicator_to_statistics',[])
                    if not data and not total and payload['filters']['text_filters'][0]['operation']=='TEXT_MATCH':
                        payload['filters']['text_filters'][0].update(operation='TEXT_CONTAINS',value='/'+slug)
                        total=1
                        continue
                    if not data:break
                    for row in data:
                        key=row['text_indicator']
                        page=row.get('popular_complementary_indicator') or {}
                        fallback=payload['filters']['text_filters'][0]['operation']=='TEXT_CONTAINS'
                        address=page.get('value','' if fallback else url).rstrip('/')
                        if key['type']!='QUERY' or address not in (url,'/'+slug,'tennis2025.ru/'+slug):continue
                        daily={}
                        for field in row['statistics']:
                            daily.setdefault(field['date'],{})[field['field']]=field['value']
                        for day,v in daily.items():
                            rows.append((day,key['value'],v.get('POSITION'),v.get('IMPRESSIONS'),v.get('CLICKS')))
                    payload['offset']+=len(data)
            for i,event in enumerate(events):
                pre_report(engine,slug,i,event,rows,checkpoint)
                if checkpoint:continue
                result={lang:position_summary(rows,event,lang) for lang in ('ru','latin')}
                if engine=='yandex':
                    result['pre_day']={lang:position_summary(rows,event,lang,True) for lang in ('ru','latin')}
                print('TS_MATCH_POSITION '+engine+' '+slug+' '+str(i)+' '+str(total)+' '+json.dumps(result),flush=True)
            if not checkpoint and engine=='google' and rows and min(e['start'] for e in events)>time.time()-9*86400:
                hourly=dict(payload,dimensions=['page','query','hour'],dataState='hourly_all',
                            startDate=(datetime.now(timezone.utc)-RankDelta(days=9)).date().isoformat())
                hr=fetch('POST',endpoint,headers=headers,json=hourly)
                if hr.status_code!=200:
                    print('TS_MATCH_HOUR_PENDING '+slug+' '+str(hr.status_code),flush=True)
                    continue
                for i,event in enumerate(events):
                    before=[]
                    for row in hr.json().get('rows',[]):
                        page,q,h=row['keys']
                        if page!=url:continue
                        try:dt=RankTime.fromisoformat(h.replace('Z','+00:00'))
                        except ValueError:continue
                        if dt.tzinfo and dt.timestamp()+3600<=min(event['start'],time.time()):
                            before.append((h,q,row.get('position'),row.get('impressions'),row.get('clicks')))
                    print('TS_MATCH_PRE_HOUR '+slug+' '+str(i)+' '+json.dumps({lang:position_summary(before,event,lang) for lang in ('ru','latin')}),flush=True)
        except Exception as exc:
            status=getattr(getattr(exc,'response',None),'status_code',0)
            print('TS_MATCH_ERROR',engine,slug,status,type(exc).__name__,flush=True)
            if checkpoint or status in (400,401,403,429):raise

_gsc_map_due=0
def catch_up_public_map(doc,targets):
    """Compare the actual public lastmod with GSC, never the clock of a restart."""
    if doc.get('isPending'):return
    def epoch(stamp):
        try:
            dt=RankTime.fromisoformat(stamp.replace('Z','+00:00'))
            return dt.timestamp() if dt.tzinfo else 0
        except (ValueError,AttributeError):return 0
    seen=max(epoch(doc.get(k)) for k in ('lastDownloaded','lastSubmitted'))
    now=time.time()
    if not seen or now-seen<3600:return
    candidates=[RANK_SITE+s for s,events in targets.items() if pre_visible(events,now)
                and re.fullmatch('[a-z0-9_-]{1,120}',s)]
    if not candidates:return
    urls=read_watch_sitemap()
    newer=[u for u in candidates if max(now-7*86400,seen)<epoch(urls.get(u))<=now]
    if newer:
        # One current, verified page is sufficient for the whole sitemap.
        url=max(newer,key=lambda u:epoch(urls[u]))
        refresh_public_map(url,urls[url])

def google_sitemap_health(targets=None):
    """Read the main sitemap's processing state once per hour, outside request handling."""
    global _gsc_map_due
    if time.time()<_gsc_map_due:return
    _gsc_map_due=time.time()+600
    try:
        import requests
        from inspect_index import service_token
        from urllib.parse import quote
        headers={'Authorization':'Bearer '+service_token()}
        path=RANK_SITE+'sitemap.xml'
        for prop in (RANK_SITE,'sc-domain:tennis2025.ru'):
            endpoint='https://www.googleapis.com/webmasters/v3/sites/'+quote(prop,safe='')+'/sitemaps/'+quote(path,safe='')
            response=requests.get(endpoint,headers=headers,timeout=(4,10),allow_redirects=False)
            result={'site':prop,'http':response.status_code}
            if response.status_code==200:
                doc=response.json()
                result.update({k:doc.get(k) for k in ('lastSubmitted','lastDownloaded','isPending','errors','warnings','type')})
                result['submitted']=sum(int(x.get('submitted',0)) for x in doc.get('contents',[]))
                last=doc.get('lastDownloaded')
                try:lag=time.time()-RankTime.fromisoformat(last.replace('Z','+00:00')).timestamp()
                except (ValueError,TypeError,AttributeError):lag=None
                result['download_age_hours']=round(lag/3600,1) if lag is not None else None
                result['review']=bool(int(doc.get('errors') or 0) or lag is None or lag>86400)
                _gsc_map_due=time.time()+(900 if result['review'] else 3600)
            print('TS_GOOGLE_MAP '+json.dumps(result),flush=True)
            if response.status_code==200 and targets and (result.get('review') or (lag is not None and lag>=3600)):
                catch_up_public_map(doc,targets)
            if response.status_code not in (403,404):break
    except Exception as exc:print('TS_GOOGLE_MAP_PENDING '+type(exc).__name__,flush=True)

def pre_batch(targets):
    if any(pre_visible(events,time.time()) for events in targets.values()):
        google_sitemap_health(targets)
    for slug,events in targets.items():
        try:pre_index(slug,events)
        except Exception as exc:print('TS_PRE_RETRY '+slug+' '+type(exc).__name__,flush=True)

RANK_VERIFIED={}
def remember_verified_match(slug,raw,checks):
    if not all(checks.get(k) for k in ('direct','canonical','clocks','dates')) or checks.get('robots_block') is not False:
        return
    try:events=rank_parse(raw,slug)
    except (ValueError,TypeError,KeyError,AttributeError):return
    with RANK_LOCK:
        RANK_VERIFIED[slug]=(time.monotonic(),events)
        while len(RANK_VERIFIED)>128:del RANK_VERIFIED[next(iter(RANK_VERIFIED))]
        if RANK_PENDING.get(slug,0)>time.time():
            RANK_PENDING[slug]=0
            RANK_WAKE.set()

def position_events(slug,get):
    with RANK_LOCK:
        cached=RANK_VERIFIED.get(slug)
    if cached and time.monotonic()-cached[0]<120:return cached[1]
    r=get(RANK_SITE+slug,timeout=(3,7),allow_redirects=False,
          headers={'Cache-Control':'no-cache','User-Agent':'Tennis2025-public-verification/1.0'})
    if r.status_code in (301,308):
        location=r.headers.get('Location','')
        target=location.removeprefix(RANK_SITE) if location.startswith(RANK_SITE) else location.removeprefix('/')
        # Only trust an already verified target. No arbitrary redirect requests.
        with RANK_LOCK:
            pair=RANK_VERIFIED.get(target)
        if (target!=slug and re.fullmatch('[a-z0-9_-]{1,120}',target)
                and location in ('/'+target,RANK_SITE+target) and pair and time.monotonic()-pair[0]<120):
            print('TS_MATCH_MOVED',slug,target,flush=True)
            rank_notice(RANK_SITE+target,RANK_SEEN.get(slug) or RankTime.now(RankZone.utc).isoformat())
            return []
    if r.status_code!=200:raise ValueError('page HTTP '+str(r.status_code))
    return rank_parse(r.content.decode('utf-8','replace'),slug)

def watch_positions():
    import requests
    retry={}
    while enabled():
        RANK_WAKE.clear()
        try:
            now=time.time()
            with RANK_LOCK:
                batch=[s for s,t in RANK_PENDING.items() if t<=now][:24]
                for s in batch:RANK_PENDING.pop(s,None)
            for slug in batch:
                try:
                    events=position_events(slug,requests.get)
                    if not events:
                        RANK_TRACK.pop(slug,None)
                        PRE_DISCOVERY.pop(slug,None)
                        continue
                    T60.observe(slug,[e["start"] for e in events])
                    expiry=max(e['start'] for e in events)+14*86400
                    if expiry>=now:
                        previous=RANK_TRACK.get(slug,{})
                        RANK_TRACK[slug]=dict(events=events,expiry=expiry,due=previous.get('due',0) if events==previous.get('events') else 0)
                        print('TS_MATCH_TRACK '+slug+' '+str(len(events)),flush=True)
                except Exception as exc:
                    print('TS_MATCH_PENDING '+slug+' '+type(exc).__name__,flush=True)
                    with RANK_LOCK:
                        if RANK_SEEN.get(slug) and now-RankTime.fromisoformat(RANK_SEEN[slug].replace('Z','+00:00')).timestamp()<2*86400:
                            cached=RANK_VERIFIED.get(slug)
                            delay=0 if cached and time.monotonic()-cached[0]<120 else 1800
                            RANK_PENDING.setdefault(slug,now+delay)
                            if not delay:RANK_WAKE.set()
            for slug in list(RANK_TRACK):
                if RANK_TRACK[slug]['expiry']<now:
                    del RANK_TRACK[slug]
                    PRE_DISCOVERY.pop(slug,None)
            due=sorted((s for s,t in RANK_TRACK.items() if t['due']<=now),key=lambda s:(not any(e['start']>now for e in RANK_TRACK[s]['events']),RANK_TRACK[s]['due']))
            targets={s:RANK_TRACK[s]['events'] for s in due[:24]}
            if targets:
                with ThreadPoolExecutor(3) as pool:
                    pool.submit(pre_batch,targets)
                    tasks={k:pool.submit(match_positions,k,targets) for k in SEARCH_ENGINES if now>=max(retry.get(k,0),RANK_COOLDOWN.get(k,0))}
                    for k,t in tasks.items():
                        try:t.result()
                        except Exception as exc:
                            retry[k]=time.time()+3600
                            if getattr(getattr(exc,'response',None),'status_code',0) in (400,401,403,429):
                                RANK_COOLDOWN[k]=retry[k]
                            print('TS_MATCH_ERROR '+k+' '+type(exc).__name__,flush=True)
                for s in targets:
                    next_delay=pre_delay(targets[s],time.time())
                    if s in PRE_DISCOVERY and next_delay<=3600:
                        next_delay=min(next_delay,PRE_DISCOVERY[s][2])
                    if any(t>time.time() for t in retry.values()):next_delay=min(3600,next_delay)
                    RANK_TRACK[s]['due']=time.time()+next_delay
            with RANK_LOCK:
                for s,stamp in list(RANK_SEEN.items()):
                    if s not in RANK_TRACK and s not in RANK_PENDING and now-RankTime.fromisoformat(stamp.replace('Z','+00:00')).timestamp()>15*86400:
                        del RANK_SEEN[s]
            if len(due)>24 or len(batch)==24:continue
        except Exception as exc:print('TS_MATCH_RETRY '+type(exc).__name__,flush=True)
        pause=min((t['due']-time.time() for t in RANK_TRACK.values()),default=600)
        RANK_WAKE.wait(min(600,max(30,pause)))

_coverage_ready=threading.Event()
_coverage={}
_covered={}
_coverage_lock=threading.Lock()

def cover_match(url,start,checks):
    if not enabled() or checks.get('robots_block') is not False:return
    if not all(checks.get(k) for k in ('direct','canonical','sitemap','dates','clocks','video_fields','embeds')):return
    phase={'scheduled':'upcoming','live_start':'live','live':'live','ended':'ended'}.get(checks.get('marker'))
    if not phase or not re.fullmatch(r'https://tennis2025\.ru/[a-z0-9_-]{1,120}',url):return
    with _coverage_lock:
        _coverage[url]=(start,phase)

def cover_due(work):
    now=time.time()
    with _coverage_lock:
        for u,(start,_) in list(_coverage.items()):
            if start<now-86400:
                del _coverage[u]
                _covered.pop(u,None)
        targets=list(_coverage.items())
    pending=work/'render_pending.json'
    blocked=set(holds(work))|set(json.loads(pending.read_text()) if pending.exists() else {})
    jobs=[]
    for url,(start,phase) in targets:
        if url in blocked or (start+10800)//86400!=(now+10800)//86400:continue
        if phase=='upcoming' and not 0<start-now<=3600:continue
        prev=_covered.get(url)
        if prev and prev[:2]==(start,phase) and (phase!='upcoming' or now-prev[2]<900):continue
        jobs.append((url,start,phase))
    return sorted(jobs,key=lambda job:(job[2]!='live',_covered.get(job[0],(0,0,0))[2],job[1]))[:8]

def coverage_needed(work,url,phase,modified):
    if url in holds(work) or url in REMOVED_THROUGH:return False
    state=revision_state(work,url)
    def stage(v):
        if not v:return 'missing'
        return v.split(':')[0] if ':' in v else 'live'
    phases=[stage(v) for v in state.values()]
    if any(advanced(phase,p) for p in phases):return False
    audit=work/'render_audit.json'
    rows=json.loads(audit.read_text()) if audit.exists() else []
    latest=next((r for r in reversed(rows) if r.get('url')==url),None)
    if latest:
        if latest.get('public_watch') or retired_receipt(latest):return False
        stamp=RankTime.fromisoformat(latest['recorded_at'].replace('Z','+00:00')).timestamp()
        if stamp>=modified and all(p==phase for p in phases):return False
    return True

def cover_public(url,start,phase):
    from email.utils import parsedate_to_datetime
    import requests
    from bs4 import BeautifulSoup
    r=requests.get(url,timeout=(3,6),allow_redirects=False,headers={'Cache-Control':'no-cache'})
    if r.status_code!=200:return
    modified=parsedate_to_datetime(r.headers['Last-Modified']).timestamp()
    if not start-86400<=modified<=time.time()-75:return
    page=BeautifulSoup(r.content,'html.parser')
    if [t.get('href') for t in page.select('link[rel="canonical"]')]!=[url]:return
    if phase=='upcoming' and not page.select_one('p[data-ts-fresh^="hour:"]'):return
    if public_phase(url)!=phase:return
    prev=_covered.get(url)
    if prev and prev[:2]==(start,phase) and prev[3]==modified:return
    ok=run(url,coverage=(phase,modified))
    _covered[url]=(start,phase,time.time(),modified)
    print('TS_COVER',url,phase,ok,flush=True)

def transient_refusal(record):
    return record.get('http') in ([500],[502],[503],[504]) and not record.get('indexnow_http')

def watch_inspection():
    # Use existing Render service, not ChatGPT or Actions scheduling.
    _coverage_ready.wait(65)
    while True:
        try:
            if enabled():
                finals,jobs=run(None,scan=True)
                for url,rev in finals:
                    try:
                        if public_final(url):
                            print('FINAL_RECONCILE',url,run(url,recover=rev),flush=True)
                    except Exception as exc:print('FINAL_PENDING',url,type(exc).__name__,flush=True)
                for job in jobs:
                    try:cover_public(*job)
                    except Exception as exc:print('TS_COVER_PENDING',job[0],type(exc).__name__,flush=True)
                run(None,read_only=True)
        except Exception as exc:
            print('INDEX_READ_ONLY pending',type(exc).__name__,flush=True)
        time.sleep(600)

_edition_seen=set()
_edition_lock=threading.Lock()

def edition_recrawl(url,inspect_only=False):
    """Repair a skipped delivery only for today's verified, published match revision."""
    from datetime import datetime,timezone,timedelta
    from email.utils import parsedate_to_datetime
    import requests
    from bs4 import BeautifulSoup
    if not enabled() or not re.fullmatch(r'https://tennis2025\.ru/[a-z0-9_-]{1,120}',url):return
    slug=url.rsplit('/',1)[1]
    try:
        msk=timezone(timedelta(hours=3))
        now=datetime.now(msk)
        r=requests.get(url,timeout=10,allow_redirects=False,headers={'Cache-Control':'no-cache'})
        if r.status_code!=200:return
        page=BeautifulSoup(r.content,'html.parser')
        if [x.get('href') for x in page.select('head link[rel="canonical"]')]!=[url]:return
        tags=page.select('head meta[name="article:published_time"]')
        if len(tags)!=1:return
        stamp=tags[0]['content']
        pub=datetime.fromisoformat(stamp)
        updated=parsedate_to_datetime(r.headers['Last-Modified'])
        nodes=[]
        for tag in page.select('script[type="application/ld+json"]'):
            obj=json.loads(tag.get_text())
            if isinstance(obj,dict):nodes.extend(obj.get('@graph',[obj]))
        dates=[n.get('datePublished') for n in nodes if n.get('@type')=='WebPage' and
               (n.get('url')==url or n.get('@id')==url+'#webpage')]
        starts=[datetime.fromisoformat(n['startDate']) for n in nodes if n.get('@type')=='SportsEvent'
                and (n.get('url')==url or n.get('@id')==url+'#event')]
        if (dates!=[stamp] or not starts or pub.utcoffset()!=timedelta(hours=3)
                or not pub<=updated<=datetime.now(msk) or pub.date()!=now.date()
                or min(starts).astimezone(msk).date()!=now.date()):return
        version=(url,stamp,int(updated.timestamp()))
        with _edition_lock:
            if not inspect_only and version in _edition_seen:return
            api='https://api.webmaster.yandex.net/v4/user'
            auth={'Authorization':'OAuth '+ENV['YANDEX_OAUTH_TOKEN']}
            def get(endpoint,**params):
                res=requests.get(endpoint,headers=auth,params=params,timeout=8,allow_redirects=False)
                res.raise_for_status()
                return res.json()
            uid=int(get(api)['user_id'])
            queue=f'{api}/{uid}/hosts/https:tennis2025.ru:443/recrawl/queue'
            since=(updated-timedelta(minutes=2)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            for offset in range(0,1000,50):
                batch=get(queue,offset=offset,limit=50,date_from=since)['tasks']
                if not isinstance(batch,list):return
                for item in batch:
                    if item['url'].rstrip('/')!=url:continue
                    added=datetime.fromisoformat(item['added_time'].replace(',','.'))
                    if added>=updated:
                        print('YA_EDITION_EXISTING',slug,stamp,item['state'],added.isoformat(),flush=True)
                        _edition_seen.add(version)
                        return
                if len(batch)<50:break
            else:return
            if inspect_only:return
            check=requests.get(url,timeout=8,allow_redirects=False,headers={'Cache-Control':'no-cache'})
            if check.status_code!=200 or check.headers.get('Last-Modified')!=r.headers['Last-Modified'] or stamp not in check.text:return
            _edition_seen.add(version)
            reply=requests.post(queue,headers=auth,json={'url':url},timeout=12,allow_redirects=False)
            print('YA_EDITION_POST',slug,stamp,updated.isoformat(),reply.status_code,flush=True)
            return reply.status_code
    except Exception as exc:
        print('YA_EDITION_CHECK',slug,type(exc).__name__,flush=True)

def verify_jan1_edition():
    from datetime import datetime,timezone,timedelta
    if datetime.now(timezone(timedelta(hours=3))).date().isoformat()!='2027-01-01':return
    url=RANK_SITE+'chwalinska_bencic_2027_0101'
    if edition_recrawl(url)==202:
        time.sleep(20)
        edition_recrawl(url,inspect_only=True)

def run(url, accepted=None, retry=False, read_only=False, scan=False, recover=None, coverage=None):
    with LOCK, tempfile.TemporaryDirectory() as tmp:
        base={"PATH":ENV["PATH"],"HOME":tmp,"LANG":"C.UTF-8"}
        ask=Path(tmp)/"ask"
        ask.write_text('#!/bin/sh\necho "$INDEXING_GIT_TOKEN"\n')
        ask.chmod(0o700)
        work=Path(tmp)/"repo"
        def git(*args):
            return subprocess.run(["git",*args],cwd=work if work.exists() else tmp,
                env=dict(base,GIT_ASKPASS=str(ask),GIT_TERMINAL_PROMPT="0",INDEXING_GIT_TOKEN=ENV["INDEXING_GIT_TOKEN"]),
                capture_output=True,check=True,timeout=90).stdout
        git("clone","--single-branch","-b","main","--depth=128","https://x-access-token@github.com/"+REPO+".git","repo")
        for name in FILES[:2]:
            if not isinstance(json.loads((work/name).read_text()),dict):
                raise ValueError()
        if isinstance(scan,dict):
            pending=work/'render_pending.json'
            queue=json.loads(pending.read_text()) if pending.exists() else {}
            audit=work/'render_audit.json'
            last={r['url']:r for r in json.loads(audit.read_text()) if r.get('url') in scan} if audit.exists() else {}
            todo=[]
            for u,ts in scan.items():
                q=last.get(u,{})
                reason='pending' if u in queue else 'protected' if u in holds(work) else 'watch' if q.get("public_watch") else 'eligible' if coverage_needed(work,u,'upcoming',ts) else 'existing'
                if reason=='eligible':todo.append(u)
                print('V03 status',u.split('/')[-1],reason,str(q.get('recorded_at',''))[:19], [str(x.get('api_acceptance')) for x in q.get('engines',[]) if isinstance(x,dict)],flush=True)
            return todo
        if scan:return recovery_rows(work),cover_due(work)
        if read_only:
            reconcile(work,git)
            pending=work/"render_pending.json"
            if pending.exists():
                for target,state in json.loads(pending.read_text()).items():
                    if state=="inflight" and re.fullmatch(r"https://tennis2025\.ru/[a-z0-9_-]{1,120}",target):
                        inspect_pending(target)
            return followup_pass(work,git)
        if url is None:
            print("INDEX_AUTH_V1 git_history ok",flush=True)
            git("push","--dry-run","origin","HEAD:refs/heads/render-index-probe")
            print("INDEX_AUTH_V1 git_push_dry_run ok",flush=True)
            pages=json.loads((work/FILES[0]).read_text())["pages"]
            return next((u for u in reversed(pages) if re.fullmatch(r"https://tennis2025\.ru/[a-z0-9_-]{1,120}",u)),None)
        pending=work/"render_pending.json"
        queue=json.loads(pending.read_text()) if pending.exists() else {}
        if coverage is not None:
            if url in queue or not coverage_needed(work,url,*coverage):return 'already_checked_or_protected'
        def save():
            pending.write_text(json.dumps(queue,sort_keys=True,indent=2)+"\n")
            git("add","--",pending.name,*[f for f in FILES if (work/f).exists()])
            if git("diff","--cached","--name-only"):
                git("-c","user.name=Tennis2025","-c","user.email=bot@users.noreply.github.com","commit","-m","Record indexing event and state [skip actions]")
                push_receipt(git,work)
        held=holds(work)
        if url in held and not advanced(held[url].get('phase'),public_phase(url)):
            print('INDEX_PROTECTED_NO_REPLAY',url,flush=True)
            if accepted:accepted.set()
            return False
        if queue.get(url)=="inflight" or (accepted and not retry and url in queue):
            raise RuntimeError("Review previous unconfirmed run")
        if retry and url not in queue:
            return True
        previous=queue.get(url)
        engines=previous if retry and isinstance(previous,list) else [0,1]
        if recover is not None:
            if url in queue or (url,recover) not in recovery_rows(work):return False
            engines=recover[1]
            if not engines:return False
        if url in held:
            del held[url]
            (work/HOLD).write_text(json.dumps(held,sort_keys=True,indent=2)+'\n')
            git('add','--',HOLD)
        queue[url]="inflight"
        save()
        if accepted: accepted.set()
        def execute(pair,second=False):
            i,code=pair
            try:
                env=dict(base,TENNIS2025_TARGET_URL=url)
                if i: env["YANDEX_OAUTH_TOKEN"]=ENV["YANDEX_OAUTH_TOKEN"]
                else: env["GOOGLE_ACCESS_TOKEN"]=token()
                result=subprocess.run([sys.executable,"-u","-"],input=code,cwd=work,env=env,
                    text=True,capture_output=True,timeout=240)
                print(("google","yandex")[i],url,result.returncode,
                    re.findall(r"^(?:New submissions|Errors|Remaining quota|Remaining daily limit|Deferred public reads): [0-9]+$",result.stdout,re.M),flush=True)
                ok=result.returncode==0 and "Errors: 0" in result.stdout and not re.search(r"Daily limit reached|Daily quota exhausted|Deferred until next run|Deferred public reads: [1-9]|Temporary failures: [1-9]|Blocked pages .*: [1-9]",result.stdout)
                evidence=engine_evidence(i,result.stdout,url,result.returncode)
                if not second and not ok and transient_refusal(evidence):
                    print('TS_ENGINE_RETRY',url,i,evidence['http'],flush=True)
                    time.sleep(3)
                    return execute(pair,True)
                if i==1 and ok and 'New submissions: 0' in result.stdout and 'Skipped noncanonical:' not in result.stdout and 'Skipped previously accepted' not in result.stdout and not evidence['http']:
                    evidence['check_edition']=True
                return ok,evidence
            except Exception:
                return False,engine_evidence(i,'',url,None)
        with ThreadPoolExecutor(2) as pool:
            codes=scripts()
            results=list(pool.map(execute,[(i,codes[i]) for i in engines]))
            records=[record for _,record in results]
            # Persist delivery before making any slow inspection requests.
            inspection=[dict(engine=k,search_index="not_checked") for k in SEARCH_ENGINES]
            by_engine={i['engine']:i for i in inspection}
            for record in records:
                evidence=by_engine[record['engine']]
                record['search_index']=evidence['search_index']
                record['inspection']=evidence
            if coverage is None or any(not success or rec['http'] or rec['indexnow_http'] for success,rec in results):
                append_audit(work,url,records)
            failed=[i for i,(success,record) in zip(engines,results)
                    if not success and record.get('api_acceptance')!='confirmed']
            ok=not failed
        if ok: del queue[url]
        else: queue[url]=failed if accepted or recover is not None or coverage is not None else "retry"
        save()
        print('INDEX_RECEIPT_SAVED',url,ok,flush=True)
        if ok and 1 in engines and results[engines.index(1)][1].get('check_edition') and not retry and recover is None:
            threading.Thread(target=edition_recrawl,args=(url,),daemon=True).start()
        return ok

def panel_url(header, data):
    from google.auth import jwt
    import requests, base64
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    issuer='https://token.actions.githubusercontent.com'
    slug=data['slug']
    if not re.fullmatch(r'[a-z0-9_-]{1,120}',slug) or slug=='broadcast-admin':
        return
    if not header.startswith('Bearer '): return
    token=header[7:]
    meta=jwt.decode_header(token)
    if meta['alg']!='RS256': return
    keys=requests.get(issuer+'/.well-known/jwks',timeout=6,allow_redirects=False).json()['keys']
    key=next(k for k in keys if k['kid']==meta['kid'] and k['kty']=='RSA')
    def number(field):
        return int.from_bytes(base64.urlsafe_b64decode(key[field]+'==='),'big')
    pem=RSAPublicNumbers(number('e'),number('n')).public_key().public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo)
    claims=jwt.decode(token,certs={meta['kid']:pem},audience='https://tennis2025-index-events.onrender.com/publication/'+slug)
    repo='temastyle2013-bit/tennis2025-monitoring'
    if claims.get('iss')!=issuer or claims.get('repository')!=repo or claims.get('ref')!='refs/heads/main': return
    allowed={repo+'/.github/workflows/'+name+'.yml@refs/heads/main':trigger for name,trigger in
        [('admin-publication','issues'),('manual-match-control','issues'),('public-recheck','push')]}
    if slug=="auth-probe":
        if claims.get("event_name")=="push" and claims.get("workflow_ref")==repo+"/.github/workflows/admin-publication.yml@refs/heads/main":
            return "probe"
        return
    if claims['event_name']!=allowed.get(claims['workflow_ref']): return
    return 'https://tennis2025.ru/'+slug

def owner_live_feed(entries, now, ready_only=True):
    """Publish a unique, fresh owner LIVE observation immediately."""
    ids=[v['id'] for v in entries.values()]
    return {k:v for k,v in entries.items()
            if type(v.get('first')) is int and type(v.get('checked')) is int
            and 0<v['first']<=v['checked']<=now and now-v['checked']<22
            and ids.count(v['id'])==1}

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self,status):
        self.send_response(status)
        self.end_headers()
    def do_GET(self):
        if self.path in ('/ok-live.json','/ok-live-observed.json'):
            entries=OK_FEED.copy()
            body=json.dumps(owner_live_feed(entries,time.time(),self.path=='/ok-live.json')).encode()
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Cache-Control','no-store')
            self.send_header('Access-Control-Allow-Origin','https://tennis2025.ru')
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            try:self.wfile.write(body)
            except (BrokenPipeError,ConnectionResetError):return
            return
        self.reply(200 if self.path=="/health" else 503 if self.path=="/ready" and not enabled() else 200 if self.path=="/ready" else 404)
    def do_POST(self):
        if self.path not in ("/issues","/publication"): return self.reply(404)
        if not ENV.get("INDEXING_WEBHOOK_SECRET"): return self.reply(503)
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=131072: return self.reply(413)
            raw=self.rfile.read(n)
            if self.path=="/publication":
                try:
                    url=panel_url(self.headers.get("Authorization",""),json.loads(raw))
                except Exception as exc:
                    print("INDEX_PANEL",type(exc).__name__,flush=True)
                    return self.reply(403)
                if url=="probe":
                    print("INDEX_PANEL verified",flush=True)
                    return self.reply(204)
                if not url: return self.reply(403)
            else:
                sig="sha256="+hmac.new(ENV["INDEXING_WEBHOOK_SECRET"].encode(),raw,hashlib.sha256).hexdigest()
                header=self.headers.get("X-Hub-Signature-256","")
                if not hmac.compare_digest(sig,header):
                    print("INDEX_REJECT", "signature_mismatch" if header else "signature_missing",flush=True)
                    return self.reply(403)
                data=json.loads(raw)
                kind=self.headers.get("X-GitHub-Event")
                if kind=="ping":
                    if data.get("repository",{}).get("full_name")!=REPO or not data.get("zen"):
                        print("INDEX_REJECT ping_identity",flush=True)
                        return self.reply(403)
                    subscribed="issues" in data.get("hook",{}).get("events",[])
                    print("INDEX_PING_V1 signed", "issues" if subscribed else "check_subscription",flush=True)
                    return self.reply(200)
                if kind!="issues": return self.reply(204)
                url=event(data)
                if not url: return self.reply(204)
            if not enabled():
                print("INDEX_EVENT_V1 standby",flush=True)
                return self.reply(503)
            match_notice(url)
            accepted=threading.Event()
            def process():
                try:
                    cycle_event.set()
                    if run(url,accepted):
                        return
                    print("Review delivery; no automatic repeat",url,flush=True)
                except Exception:
                    print("Review delivery",url,type(sys.exc_info()[1]).__name__,flush=True)
            threading.Thread(target=process,daemon=False).start()
            self.reply(202 if accepted.wait(65 if self.path=="/publication" else 7) else 503)
        except Exception:
            self.reply(503)

def preflight():
    import requests
    def report(name, status):
        print("INDEX_AUTH_V1",name,status,flush=True)
    secret=ENV.get("INDEXING_WEBHOOK_SECRET","")
    report("webhook_format","outer_whitespace" if secret!=secret.strip() else "set" if secret else "missing")
    match=None
    if ENV.get("INDEXING_GIT_TOKEN"):
        try:
            match=run(None)
        except Exception as exc:
            report("git_probe",type(exc).__name__)
    if ENV.get("GOOGLE_SERVICE_ACCOUNT_JSON"):
        stage="json"
        try:
            info=json.loads(ENV["GOOGLE_SERVICE_ACCOUNT_JSON"])
            stage="identity"
            if info.get("client_email")!="tennis2025-indexing@tennis2025-indexing.iam.gserviceaccount.com":
                raise ValueError()
            stage="oauth"
            access=token()
            report("google_oauth","ok")
            # Use metadata returned by publish, scoped to the actual submission.
            report("google_metadata_source","publish_response")
        except Exception as exc:
            report("google_"+stage,type(exc).__name__)
    if ENV.get("YANDEX_OAUTH_TOKEN"):
        try:
            base="https://api.webmaster.yandex.net/v4/user"
            headers={"Authorization":"OAuth "+ENV["YANDEX_OAUTH_TOKEN"]}
            r=requests.get(base,headers=headers,timeout=12,allow_redirects=False)
            report("yandex_user",r.status_code)
            uid=int(r.json()["user_id"])
            r=requests.get(f"{base}/{uid}/hosts/https:tennis2025.ru:443/recrawl/quota",headers=headers,timeout=12,allow_redirects=False)
            report("yandex_quota",r.status_code)
        except Exception as exc:
            report("yandex",type(exc).__name__)
    if match:
        for evidence in inspect_search(match):
            print("INDEX_INSPECTION_PROBE",match,json.dumps(evidence,ensure_ascii=False),flush=True)


def fetch_watch_schedule(get, base, stamp):
    """Read-only retry on the canonical site; do not treat a challenge page as an empty schedule."""
    failures=[]
    for url in (base, base+'?ts-watch='+str(int(stamp)//20)):
        try:
            page=get(url)
            if not page.select('.ts-match') and 'checkOwnerStart' not in str(page):
                raise ValueError('schedule_markup_missing')
            return page
        except Exception as exc:
            reason=str(exc) if re.fullmatch(r'http[0-9]{3}|schedule_markup_missing',str(exc)) else type(exc).__name__
            failures.append(reason)
    raise ValueError('/'.join(failures))


def provider_id(url):
    from urllib.parse import urlsplit, parse_qs
    u=urlsplit(url)
    if u.scheme!='https' or u.fragment:return None
    if u.netloc=='rutube.ru':
        m=re.fullmatch(r'/play/embed/([0-9a-f]{32})/?',u.path)
        if m:return 'rutube:'+m[1]
    if u.netloc in ('vk.com','vkvideo.ru') and u.path=='/video_ext.php':
        q=parse_qs(u.query)
        a,b=q.get('oid',[]),q.get('id',[])
        if len(a)==len(b)==1 and re.fullmatch(r'-?\d{1,20}',a[0]) and re.fullmatch(r'[1-9]\d{0,19}',b[0]):
            return 'vk:'+a[0]+':'+b[0]

def vk_online(raw,oid,vid):
    # Parse only JSON, never execute embedded scripts.
    decoder=json.JSONDecoder()
    for m in re.finditer(r'\{\s*"[^"]{1,64}"\s*:',raw):
        if '"live"' not in raw[m.start():m.start()+65536]:continue
        try:d,_=decoder.raw_decode(raw,m.start())
        except (ValueError,RecursionError):continue
        if str(d.get('oid',d.get('owner_id')))!=oid or str(d.get('vid',d.get('id')))!=vid:continue
        return d.get('live') in (2,'2') and any(str(d.get(k,'')).startswith('https://') for k in ('hls','hls_live','dash','dash_live'))
    return False

def ru_online(d,vid):
    if str(d.get('id',d.get('video_id','')))!=vid or d.get('is_livestream') is not True:return False
    if d.get('is_online') is False or d.get('is_live') is False or d.get('is_ended') or d.get('is_upcoming'):return False
    if d.get('live_status') not in (None,'online','live','ONLINE','LIVE'):return False
    if not (d.get('is_online') is True or d.get('is_live') is True or d.get('live_status') in ('online','live','ONLINE','LIVE')):return False
    return any(str((d.get('video_balancer') or {}).get(k,'')).startswith('https://') for k in ('m3u8','hls','dash'))

def external_online(vid,url):
    import requests
    def read(target):
        r=requests.get(target,timeout=(2,4),allow_redirects=False,headers={'Cache-Control':'no-cache'})
        if r.status_code!=200:raise ValueError('provider unavailable')
        return r
    if provider_id(url)!=vid:return False
    if vid.startswith('rutube:'):
        key=vid.split(':')[1]
        d=read('https://rutube.ru/api/play/options/'+key+'/?format=json').json()
        if not d.get('id') and not d.get('video_id'):
            info=read('https://rutube.ru/api/video/'+key+'/?format=json').json()
            if info.get('id')!=key:return False
            d={**info,**d,'id':key}
        return ru_online(d,key)
    return vk_online(read(url).text,*vid.split(':')[1:])

def watch_page_binding(page, slug, raw_html=None):
    """Only an explicitly waiting, identified match can supply a primary OK ID."""
    url='https://tennis2025.ru/'+slug
    nodes=[]
    for script in page.select('script[type="application/ld+json"]'):
        try:
            graph=json.loads(script.string or '{}').get('@graph',[])
            if isinstance(graph,list):nodes.extend(n for n in graph if isinstance(n,dict))
        except (ValueError,TypeError,AttributeError):continue
    identity=any(n.get('@type')=='SportsEvent' and n.get('@id')==url+'#event' for n in nodes)
    if not identity:raise ValueError('match_markup_missing')
    roots=page.select('section[data-broadcast-status="scheduled"][data-ts-prelive]')
    if len(roots)!=1 or page.select_one('section[data-ts-ok-live]'):
        return None
    primary=[n for n in nodes if n.get('@type')=='VideoObject' and n.get('@id')==url+'#video']
    if not primary:
        videos=[n for n in nodes if n.get('@type')=='VideoObject']
        if len(videos)==1:primary=videos
    if len(primary)!=1:return None
    ref=re.fullmatch(r'https://ok\.ru/videoembed/(\d{8,18})(?:\?.*)?',primary[0].get('embedUrl') or '')
    provider=roots[0].get('data-ts-prelive')
    url=primary[0].get('embedUrl') or ''
    if provider!='ok':
        key=provider_id(url)
        if not key or provider!=key.split(':')[0]:return None
        frames=page.select('iframe[src]')
        if [x['src'] for x in frames if provider_id(x['src'])]!=[url]:return None
        return key
    if not ref:return None
    # CSS selectors can skip HTML template contents in some BeautifulSoup versions.
    # Inspect the original markup using the standard-library HTML parser.
    from html.parser import HTMLParser
    class MainFrames(HTMLParser):
        def __init__(self):
            super().__init__()
            self.templates=[]
            self.frames=[]
        def handle_starttag(self,tag,attrs):
            a=dict(attrs)
            if tag=='template':
                self.templates.append(a.get('data-ts-stream') in ('main','1'))
            elif tag=='iframe' and any(self.templates):
                self.frames.append(a.get('src') or '')
        def handle_endtag(self,tag):
            if tag=='template' and self.templates:self.templates.pop()
    parser=MainFrames()
    parser.feed(raw_html if raw_html is not None else (getattr(page,'_ts_raw',None) or str(page)))
    if parser.frames:
        if len(parser.frames)!=1:return None
        match=re.fullmatch(r'https://ok\.ru/videoembed/(\d{8,18})(?:\?.*)?',parser.frames[0])
        if not match or match[1]!=ref[1]:return None
    return ref[1]

def test_watch_binding():
    from bs4 import BeautifulSoup
    slug='fixture_1912'; url='https://tennis2025.ru/'+slug; vid='17460909317837'
    graph={'@graph':[{'@type':'SportsEvent','@id':url+'#event'},
                     {'@type':'VideoObject','@id':url+'#video','embedUrl':'https://ok.ru/videoembed/'+vid}]}
    schema='<script type="application/ld+json">'+json.dumps(graph)+'</script>'
    waiting='<section data-broadcast-status="scheduled" data-ts-prelive="ok"></section>'
    def resolve(markup):return watch_page_binding(BeautifulSoup(markup+schema,'html.parser'),slug,markup+schema)
    assert resolve(waiting)==vid
    assert resolve('<section data-ts-ok-live="'+vid+'"></section>') is None
    assert resolve('<section data-broadcast-status="ended"></section>') is None
    assert resolve('<section data-broadcast-status="paused"></section>') is None
    assert resolve('<section data-broadcast-status="scheduled"></section>') is None
    assert resolve(waiting+'<section data-ts-ok-live="'+vid+'"></section>') is None
    wrong=waiting.replace('</section>','<template data-ts-stream="main"><iframe src="https://ok.ru/videoembed/99999999999"></iframe></template></section>')
    assert resolve(wrong) is None
    graph['@graph'].append({'@type':'VideoObject','@id':url+'#video-other','embedUrl':'https://ok.ru/videoembed/99999999999'})
    schema='<script type="application/ld+json">'+json.dumps(graph)+'</script>'
    assert resolve(waiting)==vid
    try:watch_page_binding(BeautifulSoup('<html>unavailable</html>','html.parser'),slug)
    except ValueError:pass
    else:raise AssertionError('unidentified page accepted')
    print('OKWATCH binding tests passed',flush=True)

OK_FEED={}
# Only the timestamp survives restart. A fresh positive player check is
# still required for every item returned by the public feed.
_FIRST_LOCK=threading.Lock()
_FIRST_PENDING={k+'|'+v[0]:v[1] for k,v in {"liutova_cabrera_2027_0101":["17644375318221",1798761923],"sasnovich_inglis_2027_0101":["17644258401997",1798762457],"zakharova_begucrivoi_2027_0101":["17644439150285",1798762482]}.items()}
_FIRST_SAVED={}
_FIRST_RETRY=0

def save_first_live(changes):
    ref='refs/heads/render-live-clock-v1'
    with tempfile.TemporaryDirectory() as tmp:
        ask=Path(tmp)/'ask'
        ask.write_text('#!/bin/sh\necho "$INDEXING_GIT_TOKEN"\n')
        ask.chmod(0o700)
        env=dict(PATH=ENV['PATH'],HOME=tmp,LANG='C.UTF-8',GIT_ASKPASS=str(ask),
                 GIT_TERMINAL_PROMPT='0',INDEXING_GIT_TOKEN=ENV['INDEXING_GIT_TOKEN'])
        def git(*args):
            return subprocess.run(['git',*args],cwd=tmp,env=env,check=True,
                                  capture_output=True,timeout=10).stdout
        git('init','-q')
        git('remote','add','origin','https://x-access-token@github.com/'+REPO+'.git')
        old={}
        if git('ls-remote','--heads','origin',ref).strip():
            git('fetch','-q','--depth=1','origin',ref)
            git('checkout','-q','--detach','FETCH_HEAD')
            old=json.loads((Path(tmp)/'first.json').read_text())
            if not isinstance(old,dict) or not all(type(v) is int and v>0 for v in old.values()):
                raise ValueError('invalid live clock')
        data=dict(old)
        for key,ts in changes.items():data[key]=min(ts,data.get(key,ts))
        if old!=data:
            (Path(tmp)/'first.json').write_text(json.dumps(data,sort_keys=True,indent=2)+'\n')
            git('add','first.json')
            git('-c','user.name=Tennis2025','-c','user.email=render@users.noreply.github.com',
                'commit','-qm','Remember first verified LIVE [skip actions] [skip ci]')
            # Non-fast-forward or uncertain acknowledgements are reconciled on the next read.
            git('push','origin','HEAD:'+ref)
        return data

def verified_first(slug,vid,ts):
    global _FIRST_RETRY
    key=slug+'|'+vid
    with _FIRST_LOCK:
        if key in _FIRST_SAVED:return _FIRST_SAVED[key]
        _FIRST_PENDING[key]=min(ts,_FIRST_PENDING.get(key,ts))
        if time.monotonic()<_FIRST_RETRY:return None
        try:
            data=save_first_live(_FIRST_PENDING)
        except Exception as exc:
            _FIRST_RETRY=time.monotonic()+8
            print('LIVE_CLOCK retry',type(exc).__name__,flush=True)
            return None
        _FIRST_SAVED.update(data)
        _FIRST_PENDING.clear()
        print('LIVE_CLOCK durable',len(data),flush=True)
        return data[key]

def cycle_dates(events,videos,visible,announcement=False):
    from datetime import datetime
    def dt(s):
        v=datetime.fromisoformat(s)
        if not v.tzinfo:raise ValueError('missing zone')
        return v
    try:
        start=dt(events[0]['startDate'])
        end=dt(events[-1]['endDate'])
        if announcement and not videos:
            return bool(len(events)==1 and len(visible)>=2 and end>start and start==dt(visible[0]) and end==dt(visible[-1]))
        return bool(videos and end>start and start==dt(visible[0]) and end==dt(visible[-1])
                    and all(dt(v['publication']['endDate'])==end and v.get('uploadDate') for v in videos))
    except (ValueError,TypeError,KeyError,IndexError):return False

def schedule_audit(page,path,day):
    from datetime import timedelta
    if path=="tomorrow":day+=timedelta(days=1)
    names=("January February March April May June July August September October November December" if path=="en" else
           "января февраля марта апреля мая июня июля августа сентября октября ноября декабря").split()
    expected=f"{day.day} {names[day.month-1]} {day.year}"
    fields={}
    for key,sel in [('title','title'),('h1','h1#ts-schedule-h1'),('description','meta[name="description"]')]:
        tag=page.select_one(sel)
        value=(tag.get('content','') if key=='description' else tag.get_text(' ',strip=True)) if tag else ''
        fields[key]=expected in ' '.join(value.split())
    print('TS_SCHEDULE_SEO',path or '/',expected,json.dumps(fields),flush=True)
    return all(fields.values())

_page_metrics_due=0

def page_metrics(slugs):
    """Report exact page averages separately from paired-name queries and live ranks."""
    global _page_metrics_due
    if not enabled() or time.monotonic()<_page_metrics_due:return
    import requests
    from inspect_index import service_token
    from urllib.parse import quote
    urls={RANK_SITE+s:s for s in slugs if re.fullmatch('[a-z0-9_-]{1,100}',s)}
    if not urls:return
    _page_metrics_due=time.monotonic()+3600
    today=RankTime.now(RankZone.utc).date()
    since=(today-RankDelta(days=3)).isoformat()
    def report(engine,rows):
        matched={}
        for url,day,pos,shows in rows:
            if url not in urls or not day or day<since or not shows or not pos or pos<1:continue
            key=urls[url]
            if key not in matched or day>matched[key][0]:
                matched[key]=[day,round(pos,2),int(shows)]
        for slug in sorted(urls.values()):
            print('TS_PAGE_AVG '+engine+' '+slug+' '+json.dumps(matched.get(slug)),flush=True)
    def read(endpoint,headers,body=None):
        opts={} if body is None else {'json':body}
        r=requests.request('GET' if body is None else 'POST',endpoint,headers=headers,
                           timeout=(4,15),allow_redirects=False,**opts)
        r.raise_for_status()
        return r.json()
    try:
        g={'Authorization':'Bearer '+service_token()}
        api='https://www.googleapis.com/webmasters/v3/sites/'+quote(RANK_SITE,safe='')+'/searchAnalytics/query'
        data=read(api,g,dict(type='web',dimensions=['page','date'],startDate=since,endDate=today.isoformat(),
                             dataState='all',rowLimit=25000,aggregationType='byPage'))
        report('google',[(r['keys'][0],r['keys'][1],r.get('position'),r.get('impressions')) for r in data.get('rows',[])])
    except Exception as exc:print('TS_PAGE_ERROR google',type(exc).__name__,getattr(getattr(exc,'response',None),'status_code',0),flush=True)
    try:
        y={'Authorization':'OAuth '+ENV['YANDEX_OAUTH_TOKEN']}
        base='https://api.webmaster.yandex.net/v4/user'
        api=base+'/'+str(int(read(base,y)['user_id']))+'/hosts/https:tennis2025.ru:443/query-analytics/list'
        rows=[]
        for offset in range(0,2000,500):
            data=read(api,y,dict(text_indicator='URL',device_type_indicator='ALL',search_location='WEB_LOCATION',limit=500,offset=offset))
            batch=data.get('text_indicator_to_statistics',[])
            for item in batch:
                key=item['text_indicator']
                if key['type']!='URL':continue
                addr=key['value']
                if addr.startswith('/'):addr=RANK_SITE.rstrip('/')+addr
                if addr.startswith('tennis2025.ru/'):addr='https://'+addr
                daily={}
                for field in item['statistics']:
                    daily.setdefault(field['date'],{})[field['field']]=field['value']
                rows.extend((addr,d,v.get('POSITION'),v.get('IMPRESSIONS')) for d,v in daily.items())
            if not batch or offset+len(batch)>=data['count']:break
        report('yandex',rows)
    except Exception as exc:print('TS_PAGE_ERROR yandex',type(exc).__name__,getattr(getattr(exc,'response',None),'status_code',0),flush=True)

def cycle_read():
    import requests
    from bs4 import BeautifulSoup
    from datetime import datetime,timezone,timedelta
    base='https://tennis2025.ru/'
    zone=timezone(timedelta(hours=3))
    def get(url):
        selector='.ts-match,h1#ts-schedule-h1' if url in (base,base+'en') else '[data-broadcast-status],section[data-ts-ok-live]'
        for target in (url,url+'?ts-watch='+str(int(time.time())//20)):
            r=requests.get(target,timeout=(3,6),allow_redirects=False,headers={'Cache-Control':'no-cache','User-Agent':'Tennis2025-public-verification/1.0'})
            if r.status_code!=200:continue
            page=BeautifulSoup(r.content,'html.parser')
            if page.select_one(selector):
                page._ts_raw=r.content.decode('utf-8','replace')
                page._ts_direct=target==url
                page._ts_robots_header=r.headers.get('X-Robots-Tag','')[:200]
                return page
        raise ValueError('markup unavailable')
    def rows(page):
        result={}
        for row in page.select('.ts-match'):
            a=row.select_one('a.ts-link') or row.select_one('a[href]')
            t=row.select_one('time[datetime]')
            if not a or not t:continue
            slug=a.get('href','').removeprefix(base).lstrip('/')
            if not re.fullmatch('[a-z0-9_-]{2,100}',slug):continue
            try:clock=datetime.fromisoformat(t['datetime'])
            except ValueError:continue
            if clock.tzinfo and clock.astimezone(zone).date()==datetime.now(zone).date():
                result.setdefault(slug,[]).append(clock)
        return result
    today=datetime.now(zone).date()
    def audit(path):
        for suffix in ('','?ts-watch='+str(int(time.time())//60)):
            try:
                response=requests.get(base+path+suffix,timeout=(3,6),allow_redirects=False,
                    headers={'Cache-Control':'no-cache','User-Agent':'Tennis2025-public-verification/1.0'})
                if response.status_code!=200:continue
                doc=BeautifulSoup(response.content.decode('utf-8','replace'),'html.parser')
                if path=='tomorrow':rank_schedule(doc)
                if doc.select_one('h1#ts-schedule-h1'):
                    return schedule_audit(doc,path,today)
            except Exception:pass
        print('TS_SCHEDULE_PENDING',path,flush=True)
        return False
    with ThreadPoolExecutor(2) as pool:list(pool.map(audit,['tomorrow','live','russian-tennis']))
    def verified_rows(path):
        try:
            page=get(base+path)
            if not path:rank_schedule(page)
            schedule_audit(page,path,today)
            return rows(page)
        except Exception as exc:
            print('TS_SCHEDULE_PENDING',path or '/',type(exc).__name__,flush=True)
            return {}
    ru=verified_rows('')
    en=verified_rows('en')
    if ru:threading.Thread(target=page_metrics,args=(list(ru)[:60],),daemon=True).start()
    sitemap=read_watch_sitemap()
    def check(slug):
        url=base+slug
        try:
            page=get(url)
            section=page.select_one('[data-broadcast-status],section[data-ts-ok-live]')
            nodes=[]
            for tag in page.select('script[type="application/ld+json"]'):
                doc=json.loads(tag.string or '')
                nodes.extend(doc if isinstance(doc,list) else doc.get('@graph',[doc]))
            events=[n for n in nodes if n.get('@type')=='SportsEvent']
            videos=[n for n in nodes if n.get('@type')=='VideoObject']
            times=[t['datetime'] for t in (section.select('time[data-ts-local][datetime]') or section.select('time[datetime]'))]
            from html.parser import HTMLParser
            frames=set()
            class Frames(HTMLParser):
                def handle_starttag(self,tag,attrs):
                    if tag=='iframe' and dict(attrs).get('src'):frames.add(dict(attrs)['src'])
            Frames().feed(page._ts_raw)
            kw=page.select_one('meta[name="keywords"]')
            announcement=(section.get('data-broadcast-status')=='scheduled' and not videos and not frames
                          and not section.has_attr('data-ts-prelive') and 'Видеоплеер пока не добавлен.' in section.get_text(' ',strip=True))
            rules=[x.get('content','') for x in page.select('meta[name]') if str(x.get('name','')).lower() in ('robots','googlebot')]
            rules.append(page._ts_robots_header)
            result=dict(direct=page._ts_direct,robots_block=any(re.search(r'\b(?:noindex|none)\b',v,re.I) for v in rules),
                sitemap_lastmod=sitemap.get(url),announcement=announcement,keywords=None if announcement else bool(kw and 0<len(kw.get('content','').strip())<=240),
                alternatives='alternateName' in json.dumps(nodes),
                video_fields=bool(videos) and all(v.get('thumbnailUrl') and v.get('uploadDate') and 'BroadcastEvent' in json.dumps(v.get('publication')) for v in videos),
                focus='ts-watch-focus-v4' in page._ts_raw,url_sync='ts-video-url-sync-v1' in page._ts_raw,
                frames=len(frames),marker=section.get('data-broadcast-status') or ('live_start' if section.get('data-ts-ok-live') and any('/videoembed/'+section['data-ts-ok-live']+'?' in src for src in frames) else 'unknown'),ru=len(ru[slug]),en=len(en.get(slug,[])),
                clocks=ru[slug]==en.get(slug) and ru[slug][0]==datetime.fromisoformat(events[0]['startDate']),
                dates=cycle_dates(events,videos,times,announcement),videos=len(videos),
                embeds=bool(videos) and all(v.get('embedUrl') in frames for v in videos),
                geo=bool(page.select_one('script#ts-geo-v1')),sitemap=(url in sitemap if sitemap else None),
                canonical=[a.get('href') for a in page.select('link[rel="canonical"]')]==[url])
            remember_verified_match(slug,page._ts_raw,result)
            if 'data-ts-watch-page=' in page._ts_raw:
                active_html=re.sub(r'<!--.*?-->', '',page._ts_raw,flags=re.S)
                result['yan_split']=bool('id="ts-yan-slot-v3"' in active_html and 'statId:' in active_html)
                result['yan_auto']=active_html.count('data-page-id="19245216"')==1
                result['yan_manual']=active_html.count('blockId:"R-A-19372595-23"')==1
            cover_match(url,ru[slug][0].timestamp(),result)
            if announcement:
                for field in ('video_fields','focus','url_sync','embeds'):result[field]=None
        except Exception as exc:result={'pending':type(exc).__name__}
        print('TS_CYCLE',slug,json.dumps(result),flush=True)
    with ThreadPoolExecutor(2) as pool:list(pool.map(check,list(ru)[:60]))
    _coverage_ready.set()
    print('TS_CYCLE_COUNT',len(ru),len(en),flush=True)

cycle_event=threading.Event()
def cycle_monitor():
    while True:
        try:cycle_read()
        except Exception as exc:print('TS_CYCLE_PENDING',type(exc).__name__,flush=True)
        # Recheck at Moscow midnight even without a new publication.
        now=time.time()
        cycle_event.wait(86400-(now+10800)%86400+5)
        cycle_event.clear()
        time.sleep(12)

def started_broadcasts(page,base,now):
    import datetime
    started=set()
    for row in page.select('.ts-match[data-ts-confirmed-live-until]'):
        link=row.select_one('a.ts-link[href]')
        clock=row.select_one('time[datetime]')
        if not link or not clock or 'Матч начался' not in link.get_text(' ',strip=True):continue
        slug=link['href'].removeprefix(base).lstrip('/')
        if not re.fullmatch(r'[a-z0-9_-]{2,100}',slug):continue
        try:age=now-datetime.datetime.fromisoformat(clock['datetime']).timestamp()
        except (ValueError,TypeError,OverflowError):continue
        if 0<=age<43200:started.add(slug)
    return started

def watch_ok():
    import requests,datetime
    from bs4 import BeautifulSoup
    base='https://tennis2025.ru/'
    pinned={"sharipov_trotter_1912":"17460909317837","gakhov_nagel_1912":"17460912725709","egorova_efremova_1912":"17460914560717","gulin_travaglia_1912":"17460916395725","alexandrova_zheng_1912":"17460917509837","wawrinka_geneva_1912":"17460960435917"}
    cache={}
    targets={}
    def get(url):
        try:
            r=requests.get(url,timeout=(3,5),allow_redirects=False)
        except requests.exceptions.Timeout:
            # One bounded retry for read-only match and OK embed checks.
            r=requests.get(url,timeout=(2,3),allow_redirects=False)
            if r.status_code==200:
                print('OKWATCH retry recovered', 'embed' if url.startswith('https://ok.ru/') else 'page',flush=True)
        if r.status_code!=200: raise ValueError('http'+str(r.status_code))
        page=BeautifulSoup(r.content,'html.parser')
        page._ts_raw=r.text
        return page
    def check(item):
        slug,stamp=item
        try:
            now=time.time()
            if slug not in cache or now-cache[slug][0]>(12 if cache[slug][1] else 20):
                try:
                    page=get(base+slug)
                    vid=watch_page_binding(page,slug)
                    if vid and ':' in vid:
                        targets[slug]=next(x['src'] for x in page.select('iframe[src]') if provider_id(x['src'])==vid)
                except Exception:
                    # An earlier verified non-waiting page is never replaced by a pinned ID.
                    # A short read outage can retain only the last verified binding.
                    if slug in cache:
                        if cache[slug][1] is None or now-cache[slug][0]<=180:
                            vid=cache[slug][1]
                        else:raise
                    elif slug in pinned and now<1797714000:
                        vid=pinned[slug]
                        cache[slug]=(now,vid)
                    else:raise
                else:
                    previous=cache.get(slug)
                    cache[slug]=(now,vid)
                    if previous is None or previous[1]!=vid:
                        print('OKWATCH binding '+slug+' '+(vid or 'not_waiting'),flush=True)
            vid=cache[slug][1]
            if not vid:
                OK_FEED.pop(slug,None)
                return
            if ':' in vid:
                online=external_online(vid,targets[slug])
                if seen.get(slug)!=(vid,online):
                    print('PLAYER_STATE',slug,vid,online,flush=True)
                    seen[slug]=(vid,online)
                if online:
                    ts=int(time.time())
                    first=verified_first(slug,vid,ts)
                    if first is None:return
                    OK_FEED[slug]=dict(id=vid,first=first,checked=ts)
                else:OK_FEED.pop(slug,None)
                return
            doc=get('https://ok.ru/videoembed/'+vid)
            for el in doc.select('[data-options]'):
                meta=json.loads(el['data-options']).get('flashvars',{}).get('metadata') or {}
                if isinstance(meta,str):meta=json.loads(meta)
                movie=meta.get('movie',{})
                if str(movie.get('id'))!=vid:continue
                owned=str(movie.get('groupId')) in ('70000042833613','70000048805837')
                online=owned and movie.get('isLive') is True and movie.get('status')=='ONLINE' and bool(meta.get('hlsMasterPlaylistUrl') or meta.get('liveDashManifestUrl'))
                state=(vid,owned,movie.get('status'),online)
                if seen.get(slug)!=state:
                    print('OKSTATE '+slug+' '+str(state)+' '+str(movie.get('groupId'))[:18],flush=True)
                    seen[slug]=state
                if online:
                    ts=int(time.time())
                    first=verified_first(slug,vid,ts)
                    if first is None:return
                    OK_FEED[slug]=dict(id=vid,first=first,checked=ts)
                else:OK_FEED.pop(slug,None)
                return
        except Exception as e:
            if seen.get(slug)!=type(e).__name__:
                print('OKWATCH',slug,type(e).__name__,flush=True)
                seen[slug]=type(e).__name__
    verified_first('liutova_cabrera_2027_0101','17644375318221',1798761923)
    seen={}
    jobs={slug:0 for slug in pinned} if time.time()<1797714000 else {}
    refresh=0
    lastlog=0
    wake=0
    check_at=0
    def signal(count=0):
        try:
            r=requests.get('https://tennis2025-turbo-gateway.onrender.com/healthz',timeout=12,allow_redirects=False)
            if count:print('OKWATCH active gateway',count,r.status_code,flush=True)
        except Exception as exc:print('OKWATCH gateway error',type(exc).__name__,flush=True)
    with ThreadPoolExecutor(8) as pool, ThreadPoolExecutor(1) as schedule_pool:
        schedule_future=None
        while True:
            tick=time.monotonic()
            try:
                page=None
                # A slow homepage must never delay checking already known players.
                if schedule_future is not None and schedule_future.done():
                    try:page=schedule_future.result()
                    except Exception as exc:
                        print('OKWATCH schedule unavailable; retaining known matches',str(exc),flush=True)
                    schedule_future=None
                if tick>=refresh and schedule_future is None:
                    refresh=tick+20
                    schedule_future=schedule_pool.submit(fetch_watch_schedule,get,base,time.time())
                    if not jobs:
                        # Consume a cold-start schedule immediately, without an extra poll interval.
                        page=schedule_future.result()
                        schedule_future=None
                if page is not None:
                    if tick-lastlog>300:print('OKWATCH public script', 'checkOwnerStart' in str(page),flush=True)
                    active={}
                    clocks={}
                    for row in page.select('.ts-match'):
                        link=row.select_one('a.ts-link')
                        clock=row.select_one('time[datetime]')
                        if not link or not clock:continue
                        slug=link.get('href','').removeprefix(base).lstrip('/')
                        if not re.fullmatch(r'[a-z0-9_-]{2,100}',slug):continue
                        try:
                            parsed_clock=datetime.datetime.fromisoformat(clock['datetime'])
                            ts=parsed_clock.timestamp()
                            if parsed_clock.tzinfo and -43200<ts-time.time()<7*86400:
                                clocks.setdefault(slug,[]).append(ts)
                        except (ValueError,TypeError):continue
                        if -43200<ts-time.time()<86400:active[slug]=ts
                    for slug,starts in clocks.items():T60.observe(slug,starts,schedule=True)
                    jobs=active
                    if tick>=check_at:
                        started=started_broadcasts(page,base,time.time())
                        if started:
                            pool.submit(signal,len(started))
                            check_at=tick+240
                    if time.time()<1797714000:
                        for slug in pinned:jobs.setdefault(slug,0)
                    for key in list(OK_FEED):
                        if key not in jobs:OK_FEED.pop(key,None)
                    refresh=tick+20
                    if tick-lastlog>300:
                        print('OKWATCH schedule',len(jobs),'seen',len(seen),flush=True)
                        lastlog=tick
                list(pool.map(check,jobs.items()))
                if any(time.time()-v['checked']<20 for v in OK_FEED.values()) and tick>=wake:
                    pool.submit(signal)
                    wake=tick+25
            except Exception as e:print('OKWATCH loop',type(e).__name__,flush=True)
            time.sleep(max(1,(3 if any(v[1] for v in cache.values()) else 10)-(time.monotonic()-tick)))

def quarter_rows(data):
    import html
    clean=re.sub(r'(?is)<(script|style)\b.*?</\1>', '', data)
    rows=[]
    for tr in re.findall(r'(?is)<tr\b[^>]*>(.*?)</tr>',clean):
        cells=[' '.join(html.unescape(re.sub('<[^>]+>', ' ', c)).split())
               for c in re.findall(r'(?is)<td\b[^>]*>(.*?)</td>',tr)]
        if len(cells)>=2 and re.match(r'^\d+\.',cells[0]):
            rows.append(' | '.join(cells))
    return rows

def economy_entry_watch():
    # Temporary, read-only copy of observe48.quarters. No Tilda, AI, GitHub or messages.
    from collections import Counter
    from datetime import datetime, timezone
    from urllib.request import build_opener, HTTPRedirectHandler, Request
    UTC=timezone.utc
    end=datetime.fromisoformat('2026-12-27T16:23:00+03:00').timestamp()
    if time.time()>=end:return
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self,*a,**k):return None
    base='https://canaltenis.com/entry-list-'
    feeds={k:base+k+'-2027/' for k in (
        'atp-brisbane','atp-hong-kong','atp-adelaida','atp-auckland',
        'wta-brisbane','wta-auckland','wta-125-canberra',
        'atp-challenger-nottingham','atp-challenger-noumea',
        'atp-challenger-los-angeles-chile','atp-challenger-canberra',
        'atp-challenger-bengaluru')}
    feeds.update(index='https://canaltenis.com/category/entrylist/',
                 itf='https://www.toursharetennis.com/tracker')
    print('TS15 read-only until 2026-12-27 16:23 MSK',flush=True)
    last={}
    cooldown={}
    slot=-1
    while time.time()<end:
        now=time.time()
        if int(now//900)==slot:
            time.sleep(max(1,min(end,(slot+1)*900)-now))
            continue
        slot=int(now//900)
        report={'slot':slot,'utc':datetime.now(UTC).isoformat(),'ok':0,'gaps':{},'changes':{}}
        for key,url in feeds.items():
            if time.time()>=end:break
            if cooldown.get(key,0)>time.time():
                report['gaps'][key]='cooldown'
                continue
            try:
                with build_opener(NoRedirect()).open(Request(url,headers={'User-Agent':'Tennis2025-source-monitor/1.0'}),timeout=7) as resp:
                    data=resp.read(768001)
                    if len(data)>768000 or resp.status!=200:raise ValueError()
                doc=data.decode('utf-8')
                if key=='index':
                    rows=sorted(set(re.findall(r'href=["\x27](https://canaltenis.com/entry-list-[^"\x27 ]+/)',doc)))
                elif key=='itf':
                    rows=sorted(set(re.findall(r'List[s]? published [^<]{1,55}UTC',doc)))+sorted(set(re.findall(r'/tracker/([mw]-itf-[a-z]+-\d{4}-\d{3})',doc)))
                else:
                    rows=quarter_rows(doc)
                if len(rows)<(2 if key in ('index','itf') else 16):raise ValueError()
                old=last.get(key)
                if old and rows!=old:
                    report['changes'][key]=[list((Counter(rows)-Counter(old)).elements())[:3],list((Counter(old)-Counter(rows)).elements())[:3]]
                if old and len(rows)<len(old):
                    report['gaps'][key]='shorter-review'
                else:
                    last[key]=rows
                report['ok']+=1
                time.sleep(1)
            except Exception as exc:
                status=getattr(exc,'code',type(exc).__name__)
                report['gaps'][key]=status
                if status in (403,429):
                    delay=exc.headers.get('Retry-After','')
                    cooldown[key]=time.time()+max(3600,int(delay) if delay.isdigit() else 86400)
        print('TS15 shadow',json.dumps(report,ensure_ascii=False)[:3800],flush=True)


def draws_relay_2027():
    import base64,json,time,re,requests
    from datetime import datetime,timezone
    branch='draw-notifications-2027'
    url='https://api.github.com/repos/temastyle2013-bit/tennis2025-indexing/contents/draw-events.json'
    headers={'Authorization':'Bearer '+ENV['INDEXING_GIT_TOKEN']}
    sent=set()
    while time.time()<1830297600:
        try:
            res=requests.get('https://tennis2025-observe48.onrender.com/draws-2027',timeout=24,allow_redirects=False)
            res.raise_for_status()
            rows=res.json()
            programs={}
            batch={}
            if 'WTA-800-qs' in rows and 'ATP-339-mds' in rows and time.time()<1798589400:
                batch['TEST-1735']={'test':True,'checked':datetime.now(timezone.utc).isoformat(),'sources':len(rows)}
            for k,row in rows.items():
                if not re.fullmatch(r'(ATP|WTA)-\d{1,6}-(qs|mds|op)',k) or row.get('status')!='candidate':continue
                tour,num,stage=k.split('-')
                target=(f'https://www.protennislive.com/posting/2027/{num}/{stage}.pdf' if tour=='ATP' else f'https://wtafiles.wtatennis.com/pdf/draws/2027/{num}/{stage.upper()}.pdf')
                when=datetime.fromisoformat(row['checked'])
                if row['url']==target and abs(time.time()-when.timestamp())<3600:
                    if stage=='op':
                        import hashlib
                        program=row.get('program','')
                        if not 100<=len(program)<=400000:continue
                        k+='-'+hashlib.sha256(program.encode()).hexdigest()[:20]
                        programs[k]=program
                    batch[k]=dict(url=target,checked=when.isoformat(),city=re.sub(r'[^\w .,-]','',row['city'])[:60])
            if batch.keys()-sent:
                r=requests.get(url,params={'ref':branch},headers=headers,timeout=12,allow_redirects=False)
                r.raise_for_status()
                doc=r.json()
                old=json.loads(base64.b64decode(doc['content']))
                new={k:v for k,v in batch.items() if k not in old}
                if new:
                    for key in new.keys() & programs.keys():
                        fileurl=url.rsplit('/',1)[0]+'/oop/'+key+'.txt'
                        payload=base64.b64encode(programs[key].encode()).decode()
                        saved=requests.put(fileurl,headers=headers,json=dict(branch=branch,content=payload,message='Order of play '+key+' [skip ci] [skip render]'),timeout=20,allow_redirects=False)
                        if saved.status_code in (409,422):
                            check=requests.get(fileurl,params={'ref':branch},headers=headers,timeout=12,allow_redirects=False)
                            check.raise_for_status()
                            if base64.b64decode(check.json()['content']).decode()!=programs[key]:raise ValueError('snapshot mismatch')
                        else:saved.raise_for_status()
                    old.update(new)
                    content=base64.b64encode(json.dumps(old,ensure_ascii=False,indent=2).encode()).decode()
                    w=requests.put(url,headers=headers,json=dict(branch=branch,sha=doc['sha'],content=content,message='DRAW27 '+','.join(new)+' [skip ci] [skip render]'),timeout=14,allow_redirects=False)
                    w.raise_for_status()
                    print('INDEX_DRAW27',list(new),w.json()['commit']['sha'],flush=True)
                sent.update(old)
        except Exception as exc:
            print('INDEX_DRAW27 retry',type(exc).__name__,getattr(getattr(exc,'response',None),'status_code',0),flush=True)
        time.sleep(20)

def check_jan2_search():
    """Read the January 2 Webmaster sample once for all published fixtures."""
    if not enabled() or not 1798789800 < time.time() < 1798797600:return
    import requests
    from inspect_index import yandex_result
    slugs=["stoiana_gorgodze_2027_0201","parry_raducanu_2027_0201","nohaakugue_gadecki_2027_0201","sasnovich_cabrera_2027_0201","fils_fery_2027_0201","cocciaretto_tauson_2027_0201","zhang_yaneva_2027_0201","day_begucrivoi_2027_0201","bronzetti_sramkova_2027_0201","selekhmeteva_barry_2027_0201","montgomery_podoroska_2027_0201","france_greatbritain_mixed_2027_0201","cobolli_rune_2027_0201","timofeeva_teichmann_2027_0201","italy_denmark_mixed_2027_0201","samson_sakkari_2027_0201","lehecka_tsitsipas_2027_0201","gauff_putintseva_2027_0201","czechia_greece_mixed_2027_0201","shelton_shevchenko_2027_0201","usa_kazakhstan_mixed_2027_0201"]
    base="https://api.webmaster.yandex.net/v4/user"
    headers={"Authorization":"OAuth "+ENV["YANDEX_OAUTH_TOKEN"]}
    def get(api,**params):
        r=requests.get(api,headers=headers,params=params,timeout=(4,12),allow_redirects=False)
        r.raise_for_status()
        return r.json()
    try:
        uid=int(get(base)['user_id'])
        host=f"{base}/{uid}/hosts/https:tennis2025.ru:443"
        url=host+'/search-urls/in-search/samples'
        first=get(url,offset=0,limit=100)
        items=list(first['samples'])
        count=int(first['count'])
        def fetch(offset):
            return get(url,offset=offset,limit=100)['samples']
        with ThreadPoolExecutor(3) as pool:
            for batch in pool.map(fetch,range(100,min(count,3000),100)):items.extend(batch)
        hits=[s for s in slugs if yandex_result(items,RANK_SITE+s)['search_index']=='confirmed']
        print('JAN2_SEARCH',len(items),count,len(hits),json.dumps(hits),flush=True)
        status={}
        for offset in range(0,500,50):
            tasks=get(host+'/recrawl/queue',offset=offset,limit=50,date_from='2027-01-01T07:57:00Z')['tasks']
            for row in tasks:
                target=row['url'].rstrip('/')
                key=target.split('/')[-1]
                if key in slugs and target==RANK_SITE+key:
                    status[key]=max(status.get(key,('','')),(row.get('added_time') or '',row['state']))
            if len(tasks)<50 or len(status)==len(slugs):break
        print('JAN2_QUEUE',json.dumps({s:v[1] for s,v in status.items()}),flush=True)
    except Exception as exc:
        print('JAN2_CHECK_FAILED',type(exc).__name__,flush=True)

def check_jan1_publications():
    """Confirm Jan 1 meta revisions against the Webmaster queue. Leave ambiguous entries on hold."""
    from datetime import datetime
    import requests
    from bs4 import BeautifulSoup
    after={"oliynykova_gadecki_2027_0101":1798780314,"chwalinska_bencic_2027_0101":1798780602,"sasnovich_inglis_2027_0101":1798780223,"zhang_hunter_2027_0101":1798780412,"timofeeva_kostovic_2027_0101":1798780503,"sobolieva_nohaakugue_2027_0101":1798780365,"kazakhstan_croatia_mixed_2027_0101":1798780579,"poland_switzerland_mixed_2027_0101":1798780690,"shevchenko_prizmic_2027_0101":1798780287,"liutova_cabrera_2027_0101":1798780171,"zakharova_begucrivoi_2027_0101":1798780247,"hurkacz_kym_2027_0101":1798780663,"kudermetova_sramkova_2027_0101":1798780343,"putintseva_vekic_2027_0101":1798780709,"teichmann_kawa_2027_0101":1798780731}
    if not enabled() or not 1798780080<=time.time()<1798797600:return
    api="https://api.webmaster.yandex.net/v4/user"
    auth={"Authorization":"OAuth "+ENV["YANDEX_OAUTH_TOKEN"]}
    def get(url,params=None):
        r=requests.get(url,headers=auth,params=params,timeout=12,allow_redirects=False)
        r.raise_for_status()
        return r.json()
    key="oliynykova_gadecki_2027_0101"
    attempted=False
    for wait in (3,55,120,300,600,1200,1800):
        time.sleep(wait)
        try:
            uid=int(get(api)['user_id'])
            queue=f"{api}/{uid}/hosts/https:tennis2025.ru:443/recrawl/queue"
            latest={}
            complete=False
            uncertain=False
            for offset in range(0,500,50):
                batch=get(queue,dict(offset=offset,limit=50,date_from='2027-01-01T05:08:00Z')).get('tasks')
                if not isinstance(batch,list):raise ValueError()
                for item in batch:
                    url=item['url'].rstrip('/')
                    slug=url.split('/')[-1]
                    if slug not in after or url!='https://tennis2025.ru/'+slug:continue
                    if not item.get('added_time'):
                        if slug==key:uncertain=True
                        continue
                    stamp=datetime.fromisoformat(item['added_time'].replace(',','.')).timestamp()
                    if stamp>=after[slug] and stamp>latest.get(slug,(0,''))[0]:
                        latest[slug]=(stamp,item['state'])
                if len(batch)<50:
                    complete=True
                    break
            print('EDITION_YA_QUEUE',json.dumps({s:latest.get(s,(0,'absent'))[1] for s in after}),flush=True)
            if all(s in latest and latest[s][1]=='DONE' for s in after):return
            # Reconcile the one interrupted delivery only when the history proves absence.
            if (not attempted and not uncertain and key not in latest and complete and len(latest)>=13
                    and time.time()<1798783200):
                url='https://tennis2025.ru/'+key
                r=requests.get(url,timeout=10,allow_redirects=False)
                page=BeautifulSoup(r.content,'html.parser')
                tags=page.select('head meta[name="article:published_time"]')
                if (r.status_code!=200 or len(tags)!=1 or tags[0].get('content')!='2027-01-01T06:20:11+03:00'
                    or [x.get('href') for x in page.select('head link[rel="canonical"]')]!=[url]
                    or not page.select_one('[data-broadcast-status="ended"]')):continue
                # A past delivery with missing receipt must never be resubmitted.
                # Only reconcile the new public edition and only after the history
                # contains the other pages of this batch.
                from email.utils import parsedate_to_datetime
                updated=parsedate_to_datetime(r.headers['Last-Modified']).timestamp()
                if int(updated)!=after[key]:continue
                documents=[json.loads(s.get_text()) for s in page.select('script[type="application/ld+json"]')]
                editions=[item.get('datePublished') for d in documents if isinstance(d,dict)
                          for item in d.get('@graph',[]) if item.get('@type')=='WebPage' and item.get('url')==url]
                if editions!=[tags[0]['content']]:continue
                attempted=True
                result=requests.post(queue,headers=auth,json={'url':url},timeout=20,allow_redirects=False)
                print('EDITION_YA_RECOVERY',key,result.status_code,flush=True)
        except Exception as exc:
            print('EDITION_YA_PENDING',type(exc).__name__,getattr(getattr(exc,'response',None),'status_code',None),flush=True)

def january3_players():
    import requests
    from bs4 import BeautifulSoup
    from email.utils import parsedate_to_datetime
    if not enabled() or time.time()>=RankTime.fromisoformat('2027-01-03T00:00:00+03:00').timestamp():return
    matches={"stoiana_siskova_2027_0301":"17703354179277","mandlik_ku_2027_0301":"17703385374413","maristany_hontama_2027_0301":"17703413096141","blockx_etcheverry_2027_0301":"17702835199693","pigato_das_2027_0301":"17703371022029","selekhmeteva_dolehide_2027_0301":"17703399530189","arango_mikulskyte_2027_0301":"17703425744589","rakhimova_kasatkina_2027_0301":"17703205805773","potapova_nohaakugue_2027_0301":"17703264657101","rocha_purcell_2027_0301":"17703524245197","bu_travaglia_2027_0301":"17703585128141","mertens_sierra_2027_0301":"17702865280717","hanfmann_kym_2027_0301":"17703001071309","krueger_birrell_2027_0301":"17703108615885","jones_bucsa_2027_0301":"17703228546765","dimitrov_harris_2027_0301":"17703513104077","nakashima_arnaldi_reynolds_watt_2027_0301":"17703532371661","fearnley_bonzi_2027_0301":"17703596007117","belgium_argentina_mixed_2027_0301":"17702915219149","korpatsch_bencic_2027_0301":"17703014440653","dedura_faria_2027_0301":"17703490035405","sasnovich_joint_2027_0301":"17703239622349","parks_ruse_2027_0301":"17703277895373","quinn_virtanen_2027_0301":"17703574380237","droguet_basavareddy_2027_0301":"17703604199117","germany_switzerland_mixed_2027_0301":"17703027613389","deminaur_hewitt_borges_rinderknech_2027_0301":"17703505043149","jacquet_passaro_2027_0301":"17703610818253","gibson_raducanu_2027_0301":"17702943334093","bartunkova_frech_2027_0301":"17703249387213","alexandrova_potapova_kalinskaya_muchova_2027_0301":"17703289626317","andreeva_shnaider_errani_paolini_2027_0301":"17703158619853","sonego_sakamoto_2027_0301":"17703625694925","hijikata_fery_2027_0301":"17702960832205","mboko_cocciaretto_2027_0301":"17703047339725","teichmann_snigur_2027_0301":"17703319838413","australia_greatbritain_mixed_2027_0301":"17702975971021","augeraliassime_cobolli_2027_0301":"17703056187085","canada_italy_mixed_2027_0301":"17703092297421"}
    candidates={}
    for slug,vid in matches.items():
        url='https://tennis2025.ru/'+slug
        try:
            if not enabled() or time.time()>=RankTime.fromisoformat('2027-01-03T00:00:00+03:00').timestamp():break
            r=requests.get(url,timeout=(4,9),allow_redirects=False,headers={'Cache-Control':'no-cache'})
            if r.status_code!=200:
                print('V03 http',slug,r.status_code,flush=True)
                if r.status_code in (401,403,429):break
                continue
            doc=BeautifulSoup(r.content.decode('utf-8'),'html.parser')
            src='https://ok.ru/videoembed/'+vid+'?nochat=1&autoplay=1'
            if not doc.find('iframe',src=[src,src[:-1]+'0']) or not doc.select_one('[data-ts-prelive="ok"]') or not doc.find('link',rel='canonical',href=url):
                print('V03 pending',slug,flush=True);continue
            if public_phase(url)!='upcoming':print('V03 phase',slug,flush=True);continue
            modified=parsedate_to_datetime(r.headers['Last-Modified']).timestamp()
            candidates[url]=modified
        except Exception as exc:print('V03 check',slug,type(exc).__name__,flush=True)
        time.sleep(.2)
    print('V03 audit',len(candidates),flush=True)
    pending=run(None,scan=candidates) if candidates else []
    for url in pending:
        try:print('V03 checked',url,run(url,coverage=('upcoming',candidates[url])),flush=True)
        except Exception as exc:print('V03 error',url,type(exc).__name__,flush=True)
    print('V03 complete',len(pending),flush=True)

if __name__=="__main__":
    scripts()
    if "--test" in sys.argv:
        d=dict(repository=dict(full_name=REPO),action="opened",issue=dict(user=dict(login="temastyle2013-bit"),title="Tennis2025 Index: verified publication",body="https://tennis2025.ru/test"))
        assert event(d)==d["issue"]["body"]
        d["issue"]["body"]+="?bad"
        assert not event(d)
        subprocess.run([sys.executable, str(ROOT/"test_prestart.py")], check=True, timeout=30)
        test_watch_binding()
        from bs4 import BeautifulSoup
        sample='<div class="ts-match" data-ts-confirmed-live-until="x"><time datetime="2026-12-23T08:22:00+03:00"></time><a class="ts-link" href="/unit_test">Матч начался · Смотреть</a></div>'
        for label,expected in [('Матч начался',{'unit_test'}),('Эфир завершён',set()),('Смотреть',set())]:
            assert started_broadcasts(BeautifulSoup(sample.replace('Матч начался',label),'html.parser'),'https://tennis2025.ru/',1798009615)==expected
        live={'a':dict(id='123456789',first=1000,checked=1059)}
        assert owner_live_feed(live,1059.999)==live
        assert owner_live_feed(live,1058)=={}
        assert owner_live_feed({'a':dict(id='123456789',first=1000,checked=1000)},1000)
        assert owner_live_feed(live,1060)==live
        assert owner_live_feed(live,1059,False)==live
        assert owner_live_feed(live,1081)=={}
        assert owner_live_feed({**live,'b':dict(id='123456789',first=1000,checked=1060)},1060)=={}
        repeated={'a':dict(id='123456789',first=1000,checked=1061)}
        assert owner_live_feed(repeated,1061)==repeated
        print('LIVE_2312 immediate and raw priority tests passed')
        for key in ('1','main'):
            fixture=f'<section data-broadcast-status="ended"><h1>x</h1><div data-ts-watch="primary"><template data-ts-stream="{key}"><iframe width="560" height="315" src="x"></iframe></template><div data-ts-view="{key}"></div></div></section>'
            expected=dict(marker='ended',main_embed='x',visible_dates=[],graph={},geo='',canonical='',cover='')
            checks=public_watch_html(fixture,expected)
            assert checks['player_primary'] and checks['embed_preserved']
            assert not public_watch_html(fixture.replace('data-ts-view=', 'wrong='),expected)['player_primary']
        print('Primary player label tests passed')
        sample={'oid':-25,'vid':35,'live':2,'hls':'https://example.org/live'}
        assert vk_online(json.dumps(sample),'-25','35')
        assert not vk_online(json.dumps(sample),'-25','36')
        for state in (0,1,3,None):
            assert not vk_online(json.dumps(dict(sample,live=state)),'-25','35')
        key='a'*32
        ru=dict(id=key,is_livestream=True,is_online=True,video_balancer={'m3u8':'https://example.org/live'})
        assert ru_online(ru,key)
        assert not ru_online(ru,'b'*32)
        for override in (dict(is_online=False),dict(is_ended=True),dict(is_upcoming=True),dict(video_balancer={}),dict(is_online=None)):
            assert not ru_online({**ru,**override},key)
        assert provider_id('https://vk.com/video_ext.php?oid=-25&id=35')=='vk:-25:35'
        assert provider_id('https://rutube.ru/play/embed/'+key)=='rutube:'+key
        assert not provider_id('https://example.org/play/embed/'+key)
        print("Compiled both engines and tested event validation")
    else:
        if enabled():match_notice(RANK_SITE+'fixture_only_2027_0101',test=True)
        threading.Thread(target=preflight,daemon=True).start()
        threading.Thread(target=verify_jan1_edition,daemon=True).start()
        threading.Thread(target=check_jan2_search,daemon=True).start()
        threading.Thread(target=check_jan1_publications,daemon=True).start()
        threading.Thread(target=watch_ok,daemon=True).start()
        threading.Thread(target=cycle_monitor,daemon=True).start()
        threading.Thread(target=watch_announcements,daemon=True).start()
        for _ in range(3):
            threading.Thread(target=T60.worker,args=(sys.modules[__name__],),daemon=True).start()
        threading.Thread(target=watch_positions,daemon=True).start()
        threading.Thread(target=watch_inspection,daemon=True).start()
        threading.Thread(target=january3_players,daemon=True).start()
        threading.Thread(target=draws_relay_2027,daemon=True).start()
        threading.Thread(target=economy_entry_watch,daemon=True).start()
        ThreadingHTTPServer(("0.0.0.0",int(ENV.get("PORT","10000"))),Handler).serve_forever()


