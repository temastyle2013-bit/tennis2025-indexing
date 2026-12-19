"""Read-only inspection; no recrawl submissions and no site mutations."""
import json, os, re, sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import requests

SITE='https://tennis2025.ru/'
VALID=re.compile(r'https://tennis2025\.ru/[a-z0-9_-]{1,120}')
def stamp():return datetime.now(timezone.utc).isoformat()
def google_result(doc,url):
    a=doc.get('inspectionResult',{}).get('indexStatusResult',{})
    verdict=a.get('verdict')
    return {'search_index':'confirmed' if verdict=='PASS' and a.get('googleCanonical')==url else 'not_confirmed',
            'verdict':verdict,'canonical_matches':a.get('googleCanonical')==url,
            'last_crawl':a.get('lastCrawlTime'),'indexing_state':a.get('indexingState'),'fetch_state':a.get('pageFetchState')}
def google(url):
    from google.oauth2.service_account import Credentials
    from google.auth.transport.requests import Request
    info=json.loads(os.environ['GOOGLE_SERVICE_ACCOUNT_JSON'])
    if info.get('token_uri')!='https://oauth2.googleapis.com/token':raise ValueError('token endpoint')
    cred=Credentials.from_service_account_info(info,scopes=['https://www.googleapis.com/auth/webmasters.readonly'])
    req=Request()
    def bounded(*args,**kw):
        kw['timeout']=5
        return req(*args,**kw)
    cred.refresh(bounded)
    headers={'Authorization':'Bearer '+cred.token}
    for prop in (SITE,'sc-domain:tennis2025.ru'):
        r=requests.post('https://searchconsole.googleapis.com/v1/urlInspection/index:inspect',
            json={'inspectionUrl':url,'siteUrl':prop,'languageCode':'en-US'},headers=headers,timeout=5,allow_redirects=False)
        if r.status_code==200:return {'http':200,**google_result(r.json(),url)}
        if r.status_code not in (403,404):break
    return {'http':r.status_code,'search_index':'unavailable'}
def yandex_result(samples,url):
    for item in samples:
        if item.get('url')==url:
            return {'search_index':'confirmed','last_crawl':item.get('last_access')}
    return {'search_index':'not_confirmed'}
def yandex(url):
    base='https://api.webmaster.yandex.net/v4/user'
    h={'Authorization':'OAuth '+os.environ['YANDEX_OAUTH_TOKEN']}
    r=requests.get(base,headers=h,timeout=5,allow_redirects=False)
    if r.status_code!=200:return {'http':r.status_code,'search_index':'unavailable'}
    uid=int(r.json()['user_id'])
    endpoint=f'{base}/{uid}/hosts/https:tennis2025.ru:443/search-urls/in-search/samples'
    def page(offset):
        r=requests.get(endpoint,headers=h,params={'offset':offset,'limit':100},timeout=5,allow_redirects=False)
        return r.status_code,r.json() if r.status_code==200 else {}
    status,first=page(0)
    if status!=200:return {'http':status,'search_index':'unavailable'}
    count=int(first['count'])
    items=first['samples']
    result=yandex_result(items,url)
    if result['search_index']=='confirmed':return {'http':200,**result}
    offsets=list(range(100,min(count,1000),100))
    with ThreadPoolExecutor(5) as pool:
        for status,doc in pool.map(page,offsets):
            if status==200:items.extend(doc['samples'])
    # Samples are positive evidence only; even a full returned list can't prove absence.
    return {'http':200,'samples_checked':len(items),'sample_total':count,**yandex_result(items,url)}
def inspect(url):
    if not VALID.fullmatch(url):raise ValueError('target')
    def safe(engine):
        try:result=engine(url)
        except Exception as exc:result={'search_index':'unavailable','reason':type(exc).__name__}
        return {'engine':engine.__name__,'checked_at':stamp(),**result}
    with ThreadPoolExecutor(2) as pool:return list(pool.map(safe,(google,yandex)))
if __name__=='__main__':print(json.dumps(inspect(sys.argv[1]),ensure_ascii=False))
