"""Stage 1: collect and deduplicate news. No AI calls or secrets."""
import os,json,re,hashlib,datetime as dt,urllib.request,urllib.parse,urllib.error,time,calendar,threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from html.parser import HTMLParser
from lxml import html
import feedparser
import trafilatura
SCRIPT_DIR=Path(__file__).resolve().parent
ROOT=SCRIPT_DIR.parent/'Data'; ROOT.mkdir(parents=True,exist_ok=True)
HISTORY=ROOT/'scraped_urls.json'
REPO=SCRIPT_DIR.parent.parent
DAY=dt.datetime.now(dt.timezone.utc).date().isoformat()
FEED_WORKERS=max(1,min(16,int(os.getenv('FEED_WORKERS','12'))))
ARTICLE_WORKERS=max(1,min(24,int(os.getenv('ARTICLE_WORKERS','20'))))
PER_HOST=max(1,min(4,int(os.getenv('PER_HOST_WORKERS','3'))))
BUDGET=max(20,int(os.getenv('COLLECTION_BUDGET_SECONDS','55')))
TIMEOUT=max(2,min(15,int(os.getenv('FETCH_TIMEOUT_SECONDS','6'))))
UA='ExamStudyCollector/8.0 (educational news index)'
LOCK=threading.Lock()
GATES={}
BLOCKED=set()
DEADLINE=float('inf')

ERROR_PAGE=re.compile(r'(?i)enable javascript|javascript (?:is required|to continue)|access denied|verify (?:that )?you are human|captcha|404 not found|internal server error|technical error message|checking your browser|please turn javascript on')
PERSONAL_ID=re.compile(r'(?i)\b[A-Z]{5}\d{4}[A-Z]\b|\b\d{4}[ -]\d{4}[ -]\d{4}\b')
def is_english(s): return len(re.findall(r'[A-Za-z]',s))>3*len(re.findall(r'[\u0900-\u097f]',s))
def site(host):
    return (host or '').lower().removeprefix('www.')

def fetch(url, hosts=None, max_bytes=4000000):
    host=urllib.parse.urlsplit(url).hostname
    group=site(host)
    with LOCK:
        gate=GATES.setdefault(group,threading.BoundedSemaphore(PER_HOST))
    if not gate.acquire(timeout=max(0,min(TIMEOUT,DEADLINE-time.monotonic()))):
        raise TimeoutError('per-host queue timeout')
    try:
        if time.monotonic()>=DEADLINE: raise TimeoutError('collection budget reached')
        with LOCK:
            if group in BLOCKED: raise RuntimeError('source paused after rate limit')
        class AllowedRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,req,fp,code,msg,headers,newurl):
                u=urllib.parse.urlsplit(newurl)
                if u.scheme!='https' or not u.hostname or u.username or u.password or (hosts is not None and u.hostname not in hosts):
                    raise ValueError('redirect outside allowed HTTPS hosts')
                return super().redirect_request(req,fp,code,msg,headers,newurl)
        u=urllib.parse.urlsplit(url)
        if u.scheme!='https' or not u.hostname or u.username or u.password or (hosts is not None and u.hostname not in hosts): raise ValueError('URL outside allowed HTTPS hosts')
        req=urllib.request.Request(url,headers={'User-Agent':UA,'Accept':'application/rss+xml, application/atom+xml, application/xml, text/xml, text/html, */*'})
        try:
            with urllib.request.build_opener(AllowedRedirect()).open(req,timeout=max(0.5,min(TIMEOUT,DEADLINE-time.monotonic()))) as res:
                data=res.read(max_bytes+1)
                if len(data)>max_bytes: raise ValueError('response size limit')
                return data,res.status,res.headers.get('Content-Type','')
        except urllib.error.HTTPError as exc:
            if exc.code in (429,503):
                with LOCK: BLOCKED.add(group)
            raise
    finally: gate.release()
REPORT={'day':DAY,'feeds':[],'input_count':0,'unique_count':0,'duplicate_count':0,'invalid_count':0,'status':'running'}
def save(path,obj):
    tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf-8'); tmp.replace(path)
def report():
    save(ROOT/'collection-report.json',REPORT)

class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts=[]
    def handle_data(self,data): self.parts.append(data)
    def handle_starttag(self,tag,attrs):
        if tag in ('p','br','div','li','h1','h2','h3'): self.parts.append(' ')
    def handle_endtag(self,tag):
        if tag in ('p','div','li','h1','h2','h3'): self.parts.append(' ')

def plain(value):
    parser=PlainText(); parser.feed(str(value or ''))
    return ' '.join(''.join(parser.parts).split())

def canonical_url(url):
    p=urllib.parse.urlsplit(url)
    host=(p.hostname or '').lower()
    if host in ('pib.gov.in','www.pib.gov.in'):
        params=urllib.parse.parse_qsl(p.query,keep_blank_values=True)
        for k,v in params:
            if k.lower()=='prid' and v.isdigit():
                return 'https://pib.gov.in/release?PRID='+v
    params=[(k,v) for k,v in urllib.parse.parse_qsl(p.query,keep_blank_values=True)
            if not k.lower().startswith('utm_') and k.lower() not in ('fbclid','gclid','mc_cid','mc_eid')]
    return p._replace(scheme=p.scheme.lower(),netloc=p.netloc.lower(),query=urllib.parse.urlencode(sorted(params)),fragment='').geturl()

def date_value(value):
    # Parse explicit publication dates only, never guess from today's date.
    value=str(value or '').strip()
    if not value: return None
    from email.utils import parsedate_to_datetime
    try: parsed=parsedate_to_datetime(value)
    except (ValueError,TypeError,OverflowError):
        try: parsed=dt.datetime.fromisoformat(value.replace('Z','+00:00'))
        except ValueError:
            parsed=None
            match=re.search(r'\b(\d{1,2}[- /]([A-Za-z]{3,9}|\d{1,2})[- /]\d{4})\b',value)
            if match:
                v=match.group(1).replace('-',' ').replace('/',' ')
                for fmt in ('%d %b %Y','%d %B %Y','%d %m %Y'):
                    try: parsed=dt.datetime.strptime(v,fmt); break
                    except ValueError: pass
    if parsed is None: return None
    return parsed.replace(tzinfo=dt.timezone(dt.timedelta(hours=5,minutes=30))) if parsed.tzinfo is None else parsed

def is_recent(stamp,hours):
    age=(dt.datetime.now(dt.timezone.utc)-stamp).total_seconds()
    return -86400<=age<=hours*3600

def pib_listing(hours):
    url='https://www.pib.gov.in/AllRelease.aspx?lang=1&reg=1'
    info={'url':url,'kind':'html_listing','entries':0,'recent':0,'old':0,'undated':0}
    rows=[]
    try:
        page,status,_=fetch(url,{'www.pib.gov.in','pib.gov.in'}); info['http_status']=status
        tree=html.fromstring(page)
        seen=set()
        for a in tree.xpath('//a[@href]'):
            link=urllib.parse.urljoin(url,a.get('href')); title=' '.join(a.text_content().split())
            u=urllib.parse.urlsplit(link)
            if u.hostname not in ('pib.gov.in','www.pib.gov.in') or u.scheme!='https' or not title or not any(k.lower()=='prid' and v.isdigit() for k,v in urllib.parse.parse_qsl(u.query)): continue
            key=canonical_url(link)
            if key in seen: continue
            # Only accept an explicit Posted on date close to the article link.
            stamp=None
            for el in (a,a.getparent(),a.getparent().getparent() if a.getparent() is not None else None):
                if el is None: continue
                text=' '.join(el.text_content().split())
                matches=re.findall(r'Posted\s*on\s*:?\s*(\d{1,2}[- /][A-Za-z]{3,9}[- /]\d{4})',text,re.I)
                if len(text)<1200 and len(matches)==1:
                    stamp=date_value(matches[0]); break
            if stamp is None: continue  # avoid pulling entire undated monthly archive
            seen.add(key); info['entries']+=1
            if not is_recent(stamp,hours): info['old']+=1; continue
            rows.append({'title':title,'url':link,'summary':'','body':'','published':stamp.isoformat(),'date_status':'listing_date'})
            info['recent']+=1
    except Exception as exc: info['error']=f'{type(exc).__name__}: {str(exc)[:200]}'
    return rows,info

def page_date(page):
    tree=html.fromstring(page)
    values=tree.xpath('//meta[@property="article:published_time" or @itemprop="datePublished" or @name="pubdate"]/@content | //time[@itemprop="datePublished"]/@datetime')
    for value in values:
        if (stamp:=date_value(value)): return stamp
    for text in tree.xpath('//script[@type="application/ld+json"]/text()'):
        try: obj=json.loads(text)
        except (ValueError,TypeError): continue
        def find(obj):
            if isinstance(obj,dict):
                if obj.get('datePublished') and (stamp:=date_value(obj['datePublished'])): return stamp
                for v in obj.values():
                    if (stamp:=find(v)): return stamp
            elif isinstance(obj,list):
                for v in obj:
                    if (stamp:=find(v)): return stamp
            return None
        if (stamp:=find(obj)): return stamp
    text=' '.join(tree.text_content().split())
    match=re.search(r'Posted\s*On\s*:?\s*(\d{1,2}[- /][A-Za-z]{3,9}[- /]\d{4})',text,re.I)
    if match: return date_value(match.group(1))
    # RBI publication pages often expose a dedicated date field.
    for el in tree.xpath('//*[@id="lblDate" or @id="ContentPlaceHolder1_lblDate" or contains(concat(" ",normalize-space(@class)," ")," date-display ")]'):
        if (stamp:=date_value(el.text_content())): return stamp
    return None

def entry_date(e):
    # RSS publication dates, not collection timestamps.
    stamp=e.get('published_parsed')
    if stamp:
        try: return dt.datetime.fromtimestamp(calendar.timegm(stamp),dt.timezone.utc)
        except (ValueError,TypeError,OverflowError): pass
    return date_value(e.get('published') or e.get('date') or e.get('dc_date'))

def feed_task(url,hours):
    info={'url':url,'entries':0,'recent':0,'old':0,'undated':0}; rows=[]
    try:
        host=urllib.parse.urlsplit(url).hostname
        allowed={host,site(host),'www.'+site(host)}
        payload,status,ctype=fetch(url,allowed)
        info.update(http_status=status,content_type=ctype)
        feed=feedparser.parse(payload); info['entries']=len(feed.entries)
        if not feed.entries: info['error']=str(getattr(feed,'bozo_exception','Empty or non-RSS response'))[:250]
        for e in feed.entries[:500]:
            stamp=entry_date(e)
            if not stamp: info['undated']+=1
            elif not is_recent(stamp,hours): info['old']+=1; continue
            else: info['recent']+=1
            summary=plain(e.get('summary',''))
            content=' '.join(plain(c.get('value','')) for c in e.get('content',[]) if isinstance(c,dict))
            link=urllib.parse.urljoin(url,e.get('link','')) if e.get('link') else ''
            if link==url: continue
            rows.append({'title':plain(e.get('title','')),'url':link,'summary':summary,'body':content if len(content)>len(summary) else '', 'published':stamp.isoformat() if stamp else '', 'date_status':'feed_date' if stamp else 'unknown'})
    except Exception as exc: info['error']=f'{type(exc).__name__}: {str(exc)[:200]}'
    return rows,info

def collect():
    raw=Path(os.getenv('RAW_NEWS_FILE',str(REPO/'raw_news.json'))); rows=[]
    if raw.exists():
        obj=json.loads(raw.read_text(encoding='utf-8')); incoming=obj if isinstance(obj,list) else obj['articles']
        if not isinstance(incoming,list): raise ValueError('raw_news.json must contain an article list')
        rows.extend(incoming); print('Existing collector input:',len(incoming)); REPORT['existing_input']=len(incoming)
    hours=int(os.getenv('NEWS_LOOKBACK_HOURS','72'))
    config=json.loads((SCRIPT_DIR/'feeds.json').read_text())
    urls=config if isinstance(config,list) else config['feeds']+config.get('approved_extra_feeds',[])
    urls=list(dict.fromkeys(urls))
    print('Parallel feed collection:',len(urls),'RSS + PIB listing;',FEED_WORKERS,'workers',flush=True)
    with ThreadPoolExecutor(max_workers=FEED_WORKERS) as pool:
        futures=[pool.submit(feed_task,url,hours) for url in urls]+[pool.submit(pib_listing,hours)]
        for future in as_completed(futures):
            batch,info=future.result(); rows.extend(batch); REPORT['feeds'].append(info)
            print('FEED:',json.dumps(info,ensure_ascii=False),flush=True)
    report(); return rows

def pdf_text(payload):
    if not payload.startswith(b'%PDF-'): return ''
    import io
    from pypdf import PdfReader
    reader=PdfReader(io.BytesIO(payload))
    return '\n'.join((p.extract_text() or '') for p in reader.pages[:12])[:30000]

def enrich(row,allowed):
    # Never discard a candidate just because an optional page fetch fails.
    if len(row['body'].split())>=65 and len(row['body'])>=250 and row['published'] and not ERROR_PAGE.search(row['body']): return row,'already_full'
    u=urllib.parse.urlsplit(row['url'])
    if u.scheme!='https' or u.hostname not in allowed: return row,'not_allowlisted'
    if time.monotonic()>=DEADLINE: return row,'budget_skipped'
    try:
        page,_,ctype=fetch(row['url'],allowed,5000000)
        if page.startswith(b'%PDF-'):
            text=pdf_text(page)
            if len(text.split())>=65:
                row['body']=text[:30000]; return row,'pdf_full_text'
            return row,'pdf_insufficient'
        if not date_value(row['published']):
            stamp=page_date(page)
            if stamp: row['published']=stamp.isoformat(); row['date_status']='page_date'
        text=''
        if site(u.hostname)=='pib.gov.in':
            tree=html.fromstring(page)
            nodes=tree.xpath('//*[@id="ContentPlaceHolder1_divContent" or @id="divContent" or contains(concat(" ",normalize-space(@class)," ")," releaseContent ")]')
            if nodes and not nodes[0].xpath('.//table'):
                text='\n\n'.join(' '.join(el.text_content().split()) for el in nodes[0].xpath('.//p|.//li') if el.text_content().strip())
        if len(text.split())<65:
            text=trafilatura.extract(page,include_comments=False,include_tables=True) or ''
        if len(text.split())<65 and u.hostname in {'rbi.org.in','www.rbi.org.in','sebi.gov.in','www.sebi.gov.in','pib.gov.in','www.pib.gov.in'} and time.monotonic()<DEADLINE-2:
            for link in html.fromstring(page).xpath('//a[@href]/@href'):
                target=urllib.parse.urljoin(row['url'],link); p=urllib.parse.urlsplit(target)
                if p.scheme=='https' and p.hostname in allowed and p.path.lower().endswith('.pdf'):
                    # Only use document links explicitly labelled by matching article title or a PDF download.
                    links=html.fromstring(page).xpath('//a[@href=$href]',href=link)
                    label=' '.join(a.text_content() for a in links).lower()
                    if not re.search(r'pdf|download|'+re.escape(row['title'][:25].lower()),label): continue
                    try:
                        payload,_,_=fetch(target,allowed,5000000); candidate=pdf_text(payload)
                        if len(candidate.split())>=65: text=candidate; row['document_url']=target
                    except Exception: pass
                    break
        if ERROR_PAGE.search(text): return row,'error_page'
        if re.search(r'(?i)copyright.{0,25}(?:third.party|all rights reserved)|reproduced with permission',text): return row,'rights_review_needed'
        if len(text)>max(len(row['summary']),len(row['body'])):
            row['body']=text[:30000]; return row,'full_text_fetched'
        return row,'no_extra_text'
    except Exception as exc:
        return row,'budget_skipped' if time.monotonic()>=DEADLINE else 'fetch_error:'+type(exc).__name__

def load_history():
    try: data=json.loads(HISTORY.read_text(encoding='utf-8'))
    except (OSError,ValueError): return {}
    today=dt.date.fromisoformat(DAY); out={}
    for url,stamp in data.items():
        try:
            if 0<=(today-dt.date.fromisoformat(stamp)).days<=7: out[url]=stamp
        except (TypeError,ValueError): pass
    return out

def previous_generated():
    # Do not discard news solely because it was fetched; it may still need AI processing.
    # Skip only prior-day, successfully processed items, using the durable history.
    path=REPO/'Cleaned Data'/'Data'/'processed_urls.json'
    try: data=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError): return set()
    today=dt.date.fromisoformat(DAY); out=set()
    for url,stamp in data.items():
        try:
            if 0<(today-dt.date.fromisoformat(stamp)).days<=7: out.add(url)
        except (TypeError,ValueError): pass
    return out


def main():
    global DEADLINE
    started=time.monotonic(); DEADLINE=started+BUDGET
    print("COLLECTOR MODULAR — parallel collection; no AI calls",flush=True)
    planpath=ROOT/'source_urls.json'
    if not planpath.exists(): raise RuntimeError('Run 01_discover_topics.py and 02_find_original_sources.py first')
    plan=json.loads(planpath.read_text()); collected=plan['curated']+plan['fallback']; REPORT['input_count']=len(collected)
    cfg=json.loads((SCRIPT_DIR/'discovery_config.json').read_text())
    REPORT['mode']='curated_first'
    rows=[]; by_url={}; by_title={}
    for r in collected:
        if not isinstance(r,dict):
            REPORT['invalid_count']+=1; continue
        title=plain(r.get('title','')); url=str(r.get('url',r.get('link',''))).strip()
        try:
            parsed=urllib.parse.urlsplit(url)
            if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password or not title: raise ValueError('invalid URL/title')
            canonical=canonical_url(url)
        except ValueError:
            REPORT['invalid_count']+=1; continue
        titlekey=re.sub(r'[^\w]+','',title.casefold())
        if not titlekey:
            REPORT['invalid_count']+=1; continue
        row={'id':hashlib.sha256(canonical.encode()).hexdigest()[:20], 'title':title[:500], 'url':url, 'published':str(r.get('published') or ''), 'date_status':r.get('date_status') or ('input_date' if r.get('published') else 'unknown'), 'summary':plain(r.get('summary',''))[:1200], 'body':str(r.get('body',r.get('content','')) or '').strip()[:30000]}
        for key in ('topic_ids','discovery_providers','exam_hints','match_score','match_method','collection_mode'):
            if key in r: row[key]=r[key]
        idx=by_url.get(canonical,by_title.get(titlekey))
        if idx is not None:
            REPORT['duplicate_count']+=1
            # Preserve the original source identity; only merge content from same canonical URL.
            if canonical_url(rows[idx]['url'])==canonical:
                if is_english(row['title']) and not is_english(rows[idx]['title']):
                    rows[idx]=row
                    by_title[titlekey]=idx
                    continue
                if not rows[idx]['published'] and row['published']:
                    rows[idx]['published']=row['published']; rows[idx]['date_status']=row['date_status']
                for field in ('summary','body'):
                    if is_english(row['title'])==is_english(rows[idx]['title']) and len(row[field])>len(rows[idx][field]): rows[idx][field]=row[field]
            continue
        by_url[canonical]=len(rows); by_title[titlekey]=len(rows); rows.append(row)
    # Reuse unchanged, recent, full bodies from the last saved raw snapshot.
    try: prior=json.loads((ROOT/'raw_articles.json').read_text(encoding='utf-8'))
    except (OSError,ValueError): prior=[]
    cache={canonical_url(v['url']):v for v in prior if isinstance(v,dict) and v.get('url') and len(v.get('body',''))>=180 and not ERROR_PAGE.search(v['body'])}
    for r in rows:
        old=cache.get(canonical_url(r['url']))
        if old and old.get('published')==r.get('published') and len(old['body'])>len(r['body']) and is_english(old['title'])==is_english(r['title']): r['body']=old['body']
    history=previous_generated()
    before_history=len(rows)
    rows=[r for r in rows if canonical_url(r['url']) not in history]
    REPORT['previously_generated_skipped']=before_history-len(rows)
    REPORT['unique_count']=len(rows); REPORT['collection_target_met']=len(rows)>=int(cfg.get('minimum_curated_bodies',20))
    print('Collected:',len(collected),'Unique raw articles:',len(rows),'Duplicates:',REPORT['duplicate_count'],flush=True)
    if not rows:
        REPORT['status']='collection_failed'; report(); raise RuntimeError('No source candidates; see discovery-report.json and source-match-report.json')
    
    allowed=set(json.loads((SCRIPT_DIR/'allowed_hosts.json').read_text()))
    REPORT['full_text_fetched']=0; REPORT['full_text_errors']=0
    stats={}; total=len(rows)
    # Host lanes: queued jobs do not compete for a semaphore before their turn.
    # Reserve the first half of the deadline for curated articles, then fallback.
    from collections import defaultdict
    from concurrent.futures import wait, FIRST_COMPLETED
    from collections import deque
    def run_group(batch,seconds):
        global DEADLINE
        DEADLINE=min(started+BUDGET,time.monotonic()+seconds)
        queues=defaultdict(deque); active=defaultdict(int); pending={}
        for r in batch: queues[site(urllib.parse.urlsplit(r['url']).hostname)].append(r)
        with ThreadPoolExecutor(max_workers=ARTICLE_WORKERS) as pool:
            while pending or any(queues.values()):
                for host,q in queues.items():
                    while q and active[host]<PER_HOST and len(pending)<ARTICLE_WORKERS and time.monotonic()<DEADLINE:
                        r=q.popleft(); f=pool.submit(enrich,r,allowed); pending[f]=host; active[host]+=1
                if not pending: break
                done,_=wait(pending,return_when=FIRST_COMPLETED)
                for f in done:
                    host=pending.pop(f); active[host]-=1
                    _,status=f.result(); stats[status]=stats.get(status,0)+1
        skipped=sum(len(q) for q in queues.values()); stats['budget_skipped']=stats.get('budget_skipped',0)+skipped
    def usable(r):
        stamp=date_value(r['published'])
        return bool(stamp and is_recent(stamp,int(os.getenv('NEWS_LOOKBACK_HOURS','72'))) and len(r['body'].split())>=65 and len(r['body'])>=250 and not ERROR_PAGE.search(r['body']) and not PERSONAL_ID.search(' '.join((r['title'],r['body'],r['url']))))
    curated=[r for r in rows if r.get('collection_mode')=='curated']
    fallback=[r for r in rows if r.get('collection_mode')!='curated']
    if curated: run_group(curated,BUDGET if not fallback else BUDGET*.55)
    good=sum(usable(r) for r in curated)
    REPORT['curated_usable']=good
    REPORT['curated_candidates']=len(curated)
    REPORT['fallback_candidates']=len(fallback)
    if good<int(cfg.get('minimum_curated_bodies',20)) and fallback:
        run_group(fallback,max(0,started+BUDGET-time.monotonic()))
        REPORT['fallback_used']=True
    else:
        fallback=[]; REPORT['fallback_used']=False
    REPORT['fallback_usable']=sum(usable(r) for r in fallback)
    REPORT['unusable_removed']=sum(not usable(r) for r in curated+fallback)
    rows=[r for r in curated+fallback if usable(r)]
    print('CURATED USABLE:',good,'FALLBACK USABLE:',REPORT['fallback_usable'],flush=True)
    REPORT['article_fetch_status']=stats
    REPORT['full_text_fetched']=stats.get('full_text_fetched',0)
    REPORT['full_text_errors']=sum(v for k,v in stats.items() if k.startswith('fetch_error:'))
    hours=int(os.getenv('NEWS_LOOKBACK_HOURS','72'))
    before=len(rows)
    rows=[r for r in rows if (not (stamp:=date_value(r['published']))) or is_recent(stamp,hours)]
    REPORT['stale_after_date_recovery']=before-len(rows)
    before=len(rows)
    rows=[r for r in rows if not PERSONAL_ID.search(' '.join((r['title'],r['url'],r['body'],r['summary']))) and not ERROR_PAGE.search(r['body'])]
    REPORT['unsafe_or_error_source_removed']=before-len(rows)
    for r in rows:
        if not date_value(r['published']): r['published']=''; r['date_status']='unknown'
    REPORT['unknown_date_count']=sum(not r['published'] for r in rows)
    REPORT['unique_count']=len(rows); REPORT['collection_target_met']=len(rows)>=int(cfg.get('minimum_curated_bodies',20))
    if not rows:
        REPORT['status']='collection_failed'; report(); raise RuntimeError('No recent or undated candidate news')
    print('FINAL UNIQUE:',len(rows),'Undated:',REPORT['unknown_date_count'],flush=True)
    REPORT['usable_source_count']=sum(len(r['body'].split())>=65 and len(r['body'])>=250 and bool(r['published']) for r in rows)
    REPORT['full_text_count']=sum(len(r['body'].split())>=65 and len(r['body'])>=250 for r in rows)
    REPORT['headline_only_count']=len(rows)-REPORT['full_text_count']
    REPORT['usable_target_met']=REPORT['usable_source_count']>=int(cfg.get('minimum_curated_bodies',20))
    REPORT['elapsed_seconds']=round(time.monotonic()-started,2)
    print('USABLE SOURCE:',REPORT['usable_source_count'],'FULL TEXT:',REPORT['full_text_count'],'HEADLINE ONLY:',REPORT['headline_only_count'],'SECONDS:',REPORT['elapsed_seconds'],flush=True)
    save(ROOT/'raw_articles.json',rows)
    # Record only successfully fetched dated bodies, not unprocessed headlines.
    history = load_history()
    for r in rows:
        if r['published'] and len(r['body'])>=180: history[canonical_url(r['url'])]=DAY
    save(HISTORY,history)
    REPORT['status']='ok' if rows else 'collection_failed'
    report(); print('COLLECTION REPORT:',json.dumps(REPORT,ensure_ascii=False),flush=True)

if __name__=="__main__": main()
