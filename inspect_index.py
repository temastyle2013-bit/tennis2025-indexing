"""Read-only inspection; no recrawl submissions and no site mutations."""
import json, os, re, sys, tempfile, time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import requests
from urllib.parse import quote

SITE='https://tennis2025.ru/'
VALID=re.compile(r'https://tennis2025\.ru/[a-z0-9_-]{1,120}')
def stamp():return datetime.now(timezone.utc).isoformat()
def google_result(doc,url):
    a=doc.get('inspectionResult',{}).get('indexStatusResult',{})
    verdict=a.get('verdict')
    return {'search_index':'confirmed' if verdict=='PASS' and a.get('googleCanonical')==url else 'not_confirmed',
            'verdict':verdict,'canonical_matches':(a['googleCanonical']==url if a.get('googleCanonical') else None),
            'coverage_state':str(a.get('coverageState') or '')[:180],
            'robots_state':a.get('robotsTxtState'),
            'sitemap_count':len(a.get('sitemap') or []),
            'main_sitemap':SITE+'sitemap.xml' in (a.get('sitemap') or []),
            'referrer_count':len(a.get('referringUrls') or []),
            'from_home':SITE in (a.get('referringUrls') or []),
            'google_canonical':a.get('googleCanonical'),'user_canonical':a.get('userCanonical'),
            'last_crawl':a.get('lastCrawlTime'),'indexing_state':a.get('indexingState'),'fetch_state':a.get('pageFetchState')}
def google_error(response):
    out={'http':response.status_code}
    try:
        e=response.json().get('error',{})
        if not isinstance(e,dict):return out
        reason=[]
        for x in (e.get('details') or [])+(e.get('errors') or []):
            v=x.get('reason') if isinstance(x,dict) else None
            if isinstance(v,str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}',v) and v not in reason:reason.append(v)
        status=e.get('status')
        if isinstance(status,str) and re.fullmatch(r'[A-Z_]{1,80}',status):out['status']=status
        out['reasons']=reason
    except (ValueError,TypeError,AttributeError):pass
    return out

def google_property_access(prop,headers,request):
    try:
        r=request('https://www.googleapis.com/webmasters/v3/sites/'+quote(prop,safe=''),headers=headers,timeout=5,allow_redirects=False)
        if r.status_code!=200:return google_error(r)
        p=r.json().get('permissionLevel')
        return {'http':200,'permission_level':p if p in ('siteOwner','siteFullUser','siteRestrictedUser','siteUnverifiedUser') else 'unknown'}
    except Exception as exc:return {'error':type(exc).__name__}

READ_SCOPE='https://www.googleapis.com/auth/webmasters.readonly'
class OAuthConfigError(ValueError):pass

def parse_readonly(raw):
    fields=('client_id','client_secret','refresh_token')
    s=raw.strip().lstrip('\ufeff').strip()
    if not s:raise OAuthConfigError('empty_setting')
    s=s.removeprefix('GSC_READONLY_OAUTH_JSON=').strip()
    if s.startswith(chr(96)*3) and s.endswith(chr(96)*3):
        s=s[3:-3].removeprefix('json').strip()
    if s.startswith("'") and s.endswith("'"):s=s[1:-1].strip()
    s=s.translate(str.maketrans('“”„«»','"""""'))
    def unique(pairs):
        obj={}
        for k,v in pairs:
            if k in obj:raise OAuthConfigError('duplicate_field')
            obj[k]=v
        return obj
    try:
        info=json.loads(s,object_pairs_hook=unique)
        if isinstance(info,str):info=json.loads(info,object_pairs_hook=unique)
    except json.JSONDecodeError:
        info={}
        body=s.removeprefix('{').removesuffix('}').strip()
        for line in re.split(r'[,\n]+',body):
            if not line.strip():continue
            m=re.fullmatch(r"""\s*["']?(client_id|client_secret|refresh_token)["']?\s*[:=]\s*["']?([a-zA-Z0-9._~+/\-=]+)["']?\s*""",line)
            if not m or m[1] in info:
                if re.fullmatch(r'1/[a-zA-Z0-9._~+/\-=]+',s):raise OAuthConfigError('only_refresh_token')
                if re.fullmatch(r'GOCSPX-[a-zA-Z0-9_-]+',s):raise OAuthConfigError('only_client_secret')
                if re.fullmatch(r'[\w.-]+\.apps\.googleusercontent\.com',s):raise OAuthConfigError('only_client_id')
                if s.startswith('ya29.'):raise OAuthConfigError('access_instead_of_refresh')
                missing=[k for k in fields if k not in s]
                if missing:raise OAuthConfigError('invalid_format_missing_'+'_'.join(missing))
                raise OAuthConfigError('malformed_json')
            info[m[1]]=m[2]
    if not isinstance(info,dict):raise OAuthConfigError('expected_object')
    if 'web' in info and isinstance(info['web'],dict):
        info={**info['web'],'refresh_token':info.get('refresh_token')}
    missing=[k for k in fields if not isinstance(info.get(k),str) or not info[k].strip()]
    if missing:raise OAuthConfigError('missing_'+'_'.join(missing))
    info={k:info[k].strip() for k in fields}
    if info['refresh_token'].startswith('ya29.'):raise OAuthConfigError('access_instead_of_refresh')
    return info

def readonly_token(raw,post):
    data=parse_readonly(raw)
    data.update(grant_type='refresh_token',scope=READ_SCOPE)
    response=post('https://oauth2.googleapis.com/token',data=data,timeout=5,allow_redirects=False)
    if response.status_code!=200:
        try:reason=response.json().get('error')
        except Exception:reason=None
        raise OAuthConfigError(reason if reason in ('invalid_client','invalid_grant','invalid_scope','unauthorized_client','invalid_request') else 'refresh_failed')
    body=response.json()
    if body.get('scope','').split()!=[READ_SCOPE] or body.get('token_type','').lower()!='bearer':
        raise PermissionError('scope mismatch')
    if not isinstance(body.get('access_token'),str) or not body['access_token']:raise ValueError('empty token')
    return body['access_token']

def service_token():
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
    return cred.token

def google(url):
    primary={'search_index':'unavailable','reason':'service_missing'}
    if 'GOOGLE_SERVICE_ACCOUNT_JSON' in os.environ:
        try:
            token=service_token()
        except Exception as exc:
            primary={'search_index':'unavailable','reason':type(exc).__name__}
        else:
            primary=inspect_google(url,token,False)
            primary['auth_source']='service_readonly'
            if primary.get('http') not in (401,403,404):
                return primary
    if 'GSC_READONLY_OAUTH_JSON' not in os.environ:
        return primary
    try:
        token=readonly_token(os.environ['GSC_READONLY_OAUTH_JSON'],requests.post)
    except OAuthConfigError as exc:
        return dict(primary,fallback_error='oauth_config_'+str(exc))
    except Exception as exc:
        return dict(primary,fallback_error=type(exc).__name__)
    return dict(inspect_google(url,token,True),auth_source='user_readonly',primary_http=primary.get('http'))

def inspect_google(url,token,user):
    headers={'Authorization':'Bearer '+token}
    attempts=[]
    for prop in ((SITE,) if user else (SITE,'sc-domain:tennis2025.ru')):
        r=requests.post('https://searchconsole.googleapis.com/v1/urlInspection/index:inspect',
            json={'inspectionUrl':url,'siteUrl':prop,'languageCode':'en-US'},headers=headers,timeout=12 if prop==SITE else 5,allow_redirects=False)
        if r.status_code==200:return {'http':200,'property':prop,**google_result(r.json(),url)}
        evidence={'property':prop,**google_error(r)}
        attempts.append(evidence)
        if r.status_code not in (403,404):break
    # Inspect the exact approved URL-prefix property once, after failed inspections.
    # Preserve each inspection response separately; never infer permission from
    # a different property, submit a URL, or modify access.
    access=google_property_access(SITE,headers,requests.get) if any(a['http'] in (403,404) for a in attempts) else None
    reason=next((reason for a in attempts for reason in a.get('reasons',[])),'unknown')
    return {'http':r.status_code,'search_index':'unavailable','reason':reason,
            'inspection_attempts':attempts,'url_prefix_access':access}
def yandex_result(samples,url):
    for item in samples:
        if item.get('url')==url:
            return {'search_index':'confirmed','last_crawl':item.get('last_access'),'exact_url_in_search':True,'source':'in_search_samples'}
    return {'search_index':'not_confirmed','source':'in_search_samples'}
def yandex(url):
    # Share a short-lived list of public indexed URLs across separate event processes.
    # No tokens or response headers are stored. Cache is not evidence of absence.
    cache=Path(tempfile.gettempdir())/'ts-yandex-search-samples-v1.json'
    try:
        saved=json.loads(cache.read_text())
        if 0<=time.time()-saved['at']<120:
            return {'http':200,'samples_checked':len(saved['items']),'sample_total':saved['count'],
                    'sample_cache_age_seconds':int(time.time()-saved['at']),**yandex_result(saved['items'],url)}
    except Exception:pass
    base='https://api.webmaster.yandex.net/v4/user' 
    h={'Authorization':'OAuth '+os.environ['YANDEX_OAUTH_TOKEN']}
    r=requests.get(base,headers=h,timeout=5,allow_redirects=False)
    if r.status_code!=200:return {'http':r.status_code,'search_index':'unavailable'}
    uid=int(r.json()['user_id'])
    host=f'{base}/{uid}/hosts/https:tennis2025.ru:443'
    # Read existing important URLs only; never add tracking entries or request recrawl.
    try:
        important=requests.get(host+'/important-urls',headers=h,timeout=4,allow_redirects=False)
        if important.status_code==200:
            for item in important.json().get('urls',[]):
                if item.get('url')!=url:continue
                status=item.get('search_status') or {}
                if not isinstance(status.get('searchable'),bool):break
                target=status.get('target_url')
                result={'http':200,'source':'important_urls','search_index':'confirmed' if status['searchable'] else 'not_confirmed',
                        'last_crawl':status.get('last_access'),'robot_last_access':(item.get('indexing_status') or {}).get('access_date'),
                        'excluded_url_status':status.get('excluded_url_status'),'canonical_target':target}
                if status.get('excluded_url_status') in ('NOT_CANONICAL','DUPLICATE','NOT_MAIN_MIRROR'):
                    result['canonical_matches']=False
                elif target:result['canonical_matches']=target==url
                return result
    except (requests.RequestException,ValueError,TypeError):pass
    endpoint=host+'/search-urls/in-search/samples'
    def page(offset):
        r=requests.get(endpoint,headers=h,params={'offset':offset,'limit':100},timeout=5,allow_redirects=False)
        return r.status_code,r.json() if r.status_code==200 else {}
    status,first=page(0)
    if status!=200:return {'http':status,'search_index':'unavailable'}
    count=int(first['count'])
    items=first['samples']
    result=yandex_result(items,url)
    if result['search_index']=='confirmed':return {'http':200,**result}
    offsets=list(range(100,min(count,3000),100))
    with ThreadPoolExecutor(10) as pool:
        for status,doc in pool.map(page,offsets):
            if status==200:items.extend(doc['samples'])
    try:
        items=[{'url':x.get('url'),'last_access':x.get('last_access')} for x in items if isinstance(x,dict)]
        with tempfile.NamedTemporaryFile(mode='w',dir=cache.parent,delete=False) as f:
            json.dump({'at':time.time(),'count':count,'items':items},f)
            tmp=f.name
        os.replace(tmp,cache)
    except Exception:pass
    # Samples are positive evidence only; even a full returned list can't prove absence.
    return {'http':200,'samples_checked':len(items),'sample_total':count,**yandex_result(items,url)}
def inspect(url, engines=('google','yandex')):
    if not VALID.fullmatch(url):raise ValueError('target')
    readers={'google':google,'yandex':yandex}
    if not engines or len(set(engines))!=len(engines) or not set(engines)<=readers.keys():
        raise ValueError('engines')
    def safe(name):
        try:result=readers[name](url)
        except OAuthConfigError as exc:result={'search_index':'unavailable','reason':'oauth_config_'+str(exc)}
        except Exception as exc:result={'search_index':'unavailable','reason':type(exc).__name__}
        return {'engine':name,'checked_at':stamp(),**result}
    with ThreadPoolExecutor(2) as pool:return list(pool.map(safe,engines))
if __name__=='__main__':
    print(json.dumps(inspect(sys.argv[1],sys.argv[2:] or ('google','yandex')),ensure_ascii=False))
