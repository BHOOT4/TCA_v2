"""Stage 1: collect and deduplicate news. No AI calls or secrets."""
import os,json,re,hashlib,datetime as dt,urllib.request,urllib.parse,time,calendar
from pathlib import Path
from html.parser import HTMLParser
from lxml import html
import feedparser
import trafilatura
ROOT=Path('collected'); ROOT.mkdir(exist_ok=True)
DAY=dt.datetime.now(dt.timezone.utc).date().isoformat()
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
    REPORT['feeds'].append(info); rows=[]
    try:
        req=urllib.request.Request(url,headers={'User-Agent':'ExamStudyCollector/4.0'})
        with urllib.request.urlopen(req,timeout=25) as res: page=res.read(4000000); info['http_status']=res.status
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
    print('FEED:',json.dumps(info,ensure_ascii=False)); report(); return rows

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

def collect():
    raw=Path(os.getenv('RAW_NEWS_FILE','raw_news.json')); rows=[]
    if raw.exists():
        obj=json.loads(raw.read_text(encoding='utf-8')); incoming=obj if isinstance(obj,list) else obj['articles']
        if not isinstance(incoming,list): raise ValueError('raw_news.json must contain an article list')
        rows.extend(incoming); print('Existing collector input:',len(incoming)); REPORT['existing_input']=len(incoming)
    # Keep existing collector as primary; add feeds when it provides too few unique items.
    distinct={canonical_url(str(r.get('url',r.get('link','')))) for r in rows if isinstance(r,dict) and r.get('title') and str(r.get('url',r.get('link',''))).startswith(('https://','http://'))}
    if len(distinct)>=100 and os.getenv("SKIP_RSS_IF_INPUT_FULL", "0") == "1": return rows
    hours=int(os.getenv('NEWS_LOOKBACK_HOURS','72'))
    for url in json.loads(Path('feeds.json').read_text()):
        info={'url':url,'entries':0,'recent':0,'old':0,'undated':0}; REPORT['feeds'].append(info)
        try:
            req=urllib.request.Request(url,headers={'User-Agent':'ExamStudyCollector/2.0','Accept':'application/rss+xml, application/atom+xml, application/xml, text/xml, */*'})
            with urllib.request.urlopen(req,timeout=25) as response:
                info['http_status']=response.status; info['content_type']=response.headers.get('Content-Type',''); payload=response.read(4000000)
            feed=feedparser.parse(payload); info['entries']=len(feed.entries)
            if not feed.entries:
                info['error']=str(getattr(feed,'bozo_exception','Empty or non-RSS response'))[:250]
            for e in feed.entries[:200]:
                stamp=e.get('published_parsed') or e.get('updated_parsed')
                parsed=dt.datetime.fromtimestamp(calendar.timegm(stamp),dt.timezone.utc) if stamp else date_value(e.get('published') or e.get('updated') or e.get('date'))
                if not parsed: info['undated']+=1
                elif not is_recent(parsed,hours): info['old']+=1; continue
                summary=plain(e.get('summary',''))
                content=' '.join(plain(c.get('value','')) for c in e.get('content',[]) if isinstance(c,dict))
                rows.append({'title':plain(e.get('title','')),'url':e.get('link',''),'summary':summary,'body':content if len(content)>len(summary) else '', 'published':parsed.isoformat() if parsed else '', 'date_status':'feed_date' if parsed else 'unknown'})
                if parsed: info['recent']+=1
        except Exception as exc: info['error']=f'{type(exc).__name__}: {str(exc)[:200]}'
        print('FEED:',json.dumps(info,ensure_ascii=False)); report()
    rows.extend(pib_listing(hours))
    return rows


def main():
    print("COLLECTOR V4 — no AI calls",flush=True)
    collected=collect(); REPORT['input_count']=len(collected)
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
        row={'id':hashlib.sha256(canonical.encode()).hexdigest()[:20], 'title':title[:500], 'url':url, 'published':str(r.get('published') or ''), 'date_status':r.get('date_status') or ('input_date' if r.get('published') else 'unknown'), 'summary':plain(r.get('summary',''))[:1200], 'body':plain(r.get('body',r.get('content','')))[:18000]}
        idx=by_url.get(canonical,by_title.get(titlekey))
        if idx is not None:
            REPORT['duplicate_count']+=1
            # Preserve the original source identity; only merge content from same canonical URL.
            if canonical_url(rows[idx]['url'])==canonical:
                if not rows[idx]['published'] and row['published']:
                    rows[idx]['published']=row['published']; rows[idx]['date_status']=row['date_status']
                for field in ('summary','body'):
                    if len(row[field])>len(rows[idx][field]): rows[idx][field]=row[field]
            continue
        by_url[canonical]=len(rows); by_title[titlekey]=len(rows); rows.append(row)
    REPORT['unique_count']=len(rows); REPORT['collection_target_met']=len(rows)>=100
    print('Collected:',len(collected),'Unique raw articles:',len(rows),'Duplicates:',REPORT['duplicate_count'],flush=True)
    if not rows:
        REPORT['status']='collection_failed'; report(); raise RuntimeError('No usable input news; see collection-report.json')
    if len(rows)<100: print('::warning::Collection below target of 100; see collection-report.json')
    allowed=set(json.loads(Path('allowed_hosts.json').read_text()))
    REPORT['full_text_fetched']=0; REPORT['full_text_errors']=0
    for r in rows:
        if (len(r['body'])>=180 and r['published']) or urllib.parse.urlsplit(r['url']).hostname not in allowed: continue
        try:
            # Use a bounded request; do not follow redirects outside the explicit allowlist.
            class AllowedRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self,req,fp,code,msg,headers,newurl):
                    if urllib.parse.urlsplit(newurl).hostname not in allowed or urllib.parse.urlsplit(newurl).scheme!='https':
                        raise ValueError('Redirect outside allowed HTTPS hosts')
                    return super().redirect_request(req,fp,code,msg,headers,newurl)
            if urllib.parse.urlsplit(r['url']).scheme!='https': continue
            opener=urllib.request.build_opener(AllowedRedirect())
            req=urllib.request.Request(r['url'],headers={'User-Agent':'ExamStudyCollector/3.0'})
            with opener.open(req,timeout=12) as res:
                page=res.read(2000000)
            if not date_value(r['published']) and (stamp:=page_date(page)):
                r['published']=stamp.isoformat(); r['date_status']='page_date'
            text=trafilatura.extract(page) or ''
            if len(text)>max(len(r['summary']),len(r['body'])):
                r['body']=text[:18000]; REPORT['full_text_fetched']+=1
            else: REPORT['full_text_errors']+=1
        except Exception as e:
            REPORT['full_text_errors']+=1; print('Full article unavailable:',r['id'],type(e).__name__,flush=True)
    hours=int(os.getenv('NEWS_LOOKBACK_HOURS','72'))
    before=len(rows)
    rows=[r for r in rows if (not (stamp:=date_value(r['published']))) or is_recent(stamp,hours)]
    REPORT['stale_after_date_recovery']=before-len(rows)
    for r in rows:
        if not date_value(r['published']): r['published']=''; r['date_status']='unknown'
    REPORT['unknown_date_count']=sum(not r['published'] for r in rows)
    REPORT['unique_count']=len(rows); REPORT['collection_target_met']=len(rows)>=100
    if not rows:
        REPORT['status']='collection_failed'; report(); raise RuntimeError('No recent or undated candidate news')
    print('FINAL UNIQUE:',len(rows),'Undated:',REPORT['unknown_date_count'],flush=True)
    REPORT['usable_source_count']=sum(max(len(r['body']),len(r['summary']))>=180 for r in rows)
    save(ROOT/'raw.json',rows)
    REPORT['status']='ok' if len(rows)>=100 else 'below_collection_target'
    report(); print('COLLECTION REPORT:',json.dumps(REPORT,ensure_ascii=False),flush=True)

if __name__=="__main__": main()
