"""Discover topics, not coaching article bodies. No AI; approved access only."""
import hashlib, json, re, time, urllib.parse, urllib.robotparser
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from lxml import html
import collector as c

CONFIG=c.SCRIPT_DIR/'discovery_config.json'
IST=timezone(timedelta(hours=5,minutes=30))

def topic(title, provider, date='', links=(), exams=()):
    title=' '.join(title.split())
    return {'id':hashlib.sha256(re.sub(r'[^\w]+',' ',title.casefold()).strip().encode()).hexdigest()[:20],
            'title':title[:240],'providers':[provider],'discovered_date':date,
            'original_urls':list(dict.fromkeys(links)), 'exam_hints':list(exams)}

def robots_allowed(url):
    u=urllib.parse.urlsplit(url); host=u.hostname
    try:
        data,_,_=c.fetch(f'https://{host}/robots.txt',{host},200000)
        rp=urllib.robotparser.RobotFileParser(); rp.parse(data.decode('utf-8','replace').splitlines())
        return rp.can_fetch(c.UA,url)
    except Exception:
        return False  # unknown access rules: do not crawl coaching pages

def official(url,hours):
    data,_,_=c.fetch(url,{'pib.gov.in','www.pib.gov.in'})
    tree=html.fromstring(data); out=[]
    for a in tree.xpath('//a[@href]'):
        link=urllib.parse.urljoin(url,a.get('href')); p=urllib.parse.urlsplit(link)
        title=' '.join(a.text_content().split())
        if p.hostname not in {'pib.gov.in','www.pib.gov.in','static.pib.gov.in'} or p.scheme!='https' or len(title)<12: continue
        if not (re.search(r'factsheetdetails|backgrounder|\.pdf$',p.path,re.I) and (p.query or p.path.lower().endswith('.pdf'))): continue
        stamp=None
        for el in (a,a.getparent(),a.getparent().getparent() if a.getparent() is not None else None):
            if el is None: continue
            txt=' '.join(el.text_content().split()); dates=re.findall(r'Posted\s*on\s*:?\s*(\d{1,2}[- /][A-Za-z]{3,9}[- /]\d{4})',txt,re.I)
            if len(txt)<1200 and len(dates)==1: stamp=c.date_value(dates[0]); break
        if stamp and c.is_recent(stamp,hours): out.append(topic(title,'PIB Research Unit',stamp.isoformat(),[link]))
    return out

def daily_date(url,title):
    # Recognise dates in public compilation URLs or titles, not page access date.
    m=re.search(r'/(20\d{2})/(\d{2})/(\d{2})/',url)
    if m:
        try: return datetime(*map(int,m.groups()),tzinfo=IST)
        except ValueError: return None
    value=urllib.parse.unquote(url+' '+title).replace('-',' ')
    m=re.search(r'\b(\d{1,2})(?:st|nd|rd|th)?\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(20\d{2})\b',value,re.I)
    if m:
        try: return datetime.strptime(' '.join(m.groups()),'%d %B %Y').replace(tzinfo=IST)
        except ValueError: pass
    return None

def coaching(cfg,hours,allowed):
    index=cfg['index']; host=urllib.parse.urlsplit(index).hostname; hosts={host,c.site(host),'www.'+c.site(host)}
    if not robots_allowed(index): raise RuntimeError('robots unavailable or disallows index')
    data,_,_=c.fetch(index,hosts); tree=html.fromstring(data); pages={}
    for a in tree.xpath('//a[@href]'):
        url=urllib.parse.urljoin(index,a.get('href')); title=' '.join(a.text_content().split())
        if urllib.parse.urlsplit(url).hostname not in hosts or not re.search(r'current.affairs',url,re.I): continue
        stamp=daily_date(url,title)
        if stamp and c.is_recent(stamp,hours): pages[url]=stamp
    out=[]
    for url,stamp in sorted(pages.items(),key=lambda pair:pair[1],reverse=True)[:3]:
        if not robots_allowed(url): continue
        data,_,_=c.fetch(url,hosts); tree=html.fromstring(data)
        containers=tree.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," entry-content ")]') or tree.xpath('//article') or tree.xpath('//main')
        if not containers: continue
        root=containers[0]
        # Keep only headings and nearby official citations. No coaching prose retained.
        headings=root.xpath('.//h2|.//h3|.//h4|.//p[strong and not(text()[normalize-space()])]')
        for h in headings:
            title=' '.join(h.text_content().split())
            if not 18<=len(title)<=240 or len(title.split())<3 or re.search(r'(?i)^(daily current affairs|current affairs|table of contents|contents|national affairs|international affairs|banking & finance|sports|awards|appointments|important days|download|subscribe|quiz|read more|sources?|key facts|related posts)\s*[:\-]?$',title): continue
            links=[]
            for node in [h,*list(h.itersiblings())[:3]]:
                if node is not h and node.tag in ('h2','h3','h4'): break
                for a in node.xpath('.//a[@href]'):
                    link=urllib.parse.urljoin(url,a.get('href')); p=urllib.parse.urlsplit(link)
                    if p.scheme=='https' and p.hostname in allowed and p.path not in ('','/'): links.append(link)
            out.append(topic(title,cfg['name'],stamp.isoformat(),links,cfg['exams']))
    return out

def main():
    cfg=json.loads(CONFIG.read_text()); allowed=set(json.loads((c.SCRIPT_DIR/'allowed_hosts.json').read_text())); hours=int(cfg.get('lookback_hours',72)); c.DEADLINE=time.monotonic()+55
    sources=[(url,lambda u=url:official(u,hours)) for url in cfg.get('official_topic_indexes',[])]
    sources += [(s['name'],lambda s=s:coaching(s,hours,allowed)) for s in cfg.get('coaching_sources',[]) if s.get('enabled') is True]
    diagnostics=[]; found=[]
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs=[(name,pool.submit(fn)) for name,fn in sources]
        for name,job in jobs:
            try:
                rows=job.result(); found.extend(rows); diagnostics.append({'source':name,'topics':len(rows)})
            except Exception as exc: diagnostics.append({'source':name,'error':type(exc).__name__+': '+str(exc)[:160]})
    for row in cfg.get('manual_topics',[]):
        if isinstance(row,dict) and isinstance(row.get('title'),str) and row['title'].strip():
            stamp=c.date_value(row.get('date'))
            if stamp and c.is_recent(stamp,hours): found.append(topic(row['title'],'manual',stamp.isoformat(),row.get('original_urls',[]),row.get('exam_hints',[])))
    unique={}
    for t in found:
        old=unique.setdefault(t['id'],t)
        for field in ('providers','original_urls','exam_hints'): old[field]=list(dict.fromkeys(old[field]+t[field]))
    c.save(c.ROOT/'discovered_topics.json',list(unique.values())); c.save(c.ROOT/'discovery-report.json',{'topics':len(unique),'sources':diagnostics,'disabled_coaching_sources':[s['name'] for s in cfg.get('coaching_sources',[]) if not s.get('enabled')]})
    print('DISCOVERED TOPICS:',len(unique),json.dumps(diagnostics,ensure_ascii=False),flush=True)
if __name__=='__main__': main()
