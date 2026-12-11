"""Match discovered topics to public original-source indexes; no AI or search API."""
import json,re,math,time,urllib.parse,os
from collections import Counter
from difflib import SequenceMatcher
import collector as c

STOP=set('a an the of on in to for and with by from as at is are was were be has have india indian government ministry union latest new news current affairs upsc daily announced announces launches launch launched releases release released'.split())
def words(s): return set(re.findall(r'[a-z0-9]+',s.casefold()))-STOP

def score(topic,title,weights):
    a,b=words(topic),words(title); common=a&b
    if len(common)<2:return 0.0
    nums=lambda x:set(re.findall(r'\b\d+(?:\.\d+)?\b',x))
    na,nb=nums(topic),nums(title)
    if na and nb and not na&nb:return 0.0
    weight=lambda xs:sum(weights.get(x,1.0) for x in xs)
    return .70*weight(common)/max(weight(a),.001)+.25*weight(common)/max(weight(b),.001)+.05*SequenceMatcher(None,topic.casefold(),title.casefold()).ratio()

def direct_ok(url,allowed):
    p=urllib.parse.urlsplit(url)
    return p.scheme=='https' and p.hostname in allowed and not p.username and not p.password and p.path not in ('','/') and not re.search(r'(?i)/(?:index|allrelease|allfactsheet|about|contact|home)(?:\.|/|$)',p.path)

def match(topics,index,allowed):
    frequencies=Counter(w for r in index for w in words(r['title'])); n=len(index)
    weights={w:1+math.log((n+1)/(freq+1)) for w,freq in frequencies.items()}
    byurl={c.canonical_url(r['url']):r for r in index}; chosen={}; unmatched=[]
    for t in topics:
        candidates=[]
        for url in t.get('original_urls',[]):
            if not direct_ok(url,allowed):continue
            r=byurl.get(c.canonical_url(url))
            if r and score(t['title'],r['title'],weights)>=.48: candidates.append((1.0,r,'direct_index_match'))
            elif 'PIB Research Unit' in t.get('providers',[]) or 'manual' in t.get('providers',[]):
                candidates.append((1.0,{'url':url,'title':t['title'],'summary':'','body':'','published':t.get('discovered_date','') if 'PIB Research Unit' in t.get('providers',[]) else '', 'date_status':'listing_date' if 'PIB Research Unit' in t.get('providers',[]) else 'unknown'},'official_listing' if 'PIB Research Unit' in t.get('providers',[]) else 'manual_link'))
        ranked=sorted(((score(t['title'],r['title'],weights),r) for r in index if c.is_english(r['title'])),key=lambda x:x[0],reverse=True)
        if not candidates and ranked and ranked[0][0]>=.64:
            best,r=ranked[0]; runner=ranked[1][0] if len(ranked)>1 else 0
            if best>=.85 or best-runner>=.07: candidates.append((best,r,'headline_match'))
        if not candidates: unmatched.append(t['id']);continue
        for confidence,r,method in candidates[:2]:
            key=c.canonical_url(r['url']); old=chosen.setdefault(key,{**r,'topic_ids':[],'discovery_providers':[],'exam_hints':[],'match_score':round(confidence,3),'match_method':method,'collection_mode':'curated'})
            for field,vals in [('topic_ids',[t['id']]),('discovery_providers',t['providers']),('exam_hints',t['exam_hints'])]:old[field]=list(dict.fromkeys(old[field]+vals))
    return list(chosen.values()),unmatched

def main():
    cfg=json.loads((c.SCRIPT_DIR/'discovery_config.json').read_text()); topics=json.loads((c.ROOT/'discovered_topics.json').read_text()); allowed=set(json.loads((c.SCRIPT_DIR/'allowed_hosts.json').read_text())); c.DEADLINE=time.monotonic()+55
    if os.getenv('PUBLIC_REPO','false').lower()=='true': allowed &= set(cfg.get('public_reuse_hosts',[]))
    index=[r for r in c.collect() if isinstance(r,dict) and r.get('title') and r.get('url') and direct_ok(r['url'],allowed)]
    # Deduplicate URL before scoring to avoid ambiguity from repeated RSS entries.
    uniq={}
    for r in index:
        k=c.canonical_url(r['url']); old=uniq.get(k)
        if old is None or (c.is_english(r['title']),bool(r.get('published')),len(r.get('body','')))>(c.is_english(old['title']),bool(old.get('published')),len(old.get('body',''))): uniq[k]=r
    index=list(uniq.values()); chosen,unmatched=match(topics,index,allowed)
    chosen=sorted(chosen,key=lambda r:-r['match_score'])[:int(cfg.get('max_curated_candidates',100))]
    keys={c.canonical_url(r['url']) for r in chosen}
    # Fallback ranks only headlines; final exam eligibility still assessed by existing cleaner.
    positive=re.compile(r'\b(cabinet|policy|scheme|agreement|report|index|launch|mission|directions|award|championship|appointment|budget|summit|act|bill|regulation|gdp|inflation|climate|conservation|research|partnership)\b',re.I)
    negative=re.compile(r'\b(tribute|congratulat|condolence|routine|auction results|money market operations|photo gallery)\b',re.I)
    def rank(r):return (bool(r.get('published')),bool(positive.search(r['title'])),not bool(negative.search(r['title'])),len(r.get('body',''))>250,r.get('published',''))
    fallback=sorted([r for r in index if c.canonical_url(r['url']) not in keys and c.is_english(r['title']) and not negative.search(r['title'])],key=rank,reverse=True)[:int(cfg.get('fallback_candidates',40))]
    c.save(c.ROOT/'source_urls.json',{'curated':chosen,'fallback':[{**r,'collection_mode':'bulk_fallback'} for r in fallback]}); c.save(c.ROOT/'source-match-report.json',{'topics':len(topics),'indexed':len(index),'matched_topics':len({t for r in chosen for t in r['topic_ids']}),'unmatched_topic_ids':unmatched,'curated_candidates':len(chosen),'fallback_candidates':len(fallback)})
    print(f'SOURCE MATCH: {len(topics)} topics, {len(chosen)} curated candidates, {len(fallback)} fallback candidates',flush=True)
if __name__=='__main__': main()
