"""Stage 2: five source-grounded quick facts and separate sourced static GK."""
import os
os.environ['STAGE_NAME']='02-facts'
from common import *

def numbers(s):
    return set(re.findall(r'(?<![\w.])[+-]?\d+(?:\.\d+)?',re.sub(r'(?<=\d),(?=\d)','',s)))

FACT_PROMPT="""Write exactly five SHORT, distinct, simple English bullet points covering the full cleaned article: who, what, when, where, amounts, purpose and outcome when present. Use only the provided original sentences. Preserve attribution, units, signs, dates, quantities, scope and qualifications. Do not add background facts or infer unstated claims. If the source cannot support five distinct facts, return fewer rather than inventing. Every fact must include evidence_ids containing the original sentence IDs supporting the full claim. Return only JSON {\"facts\":[{\"text\":\"...\",\"evidence_ids\":[0]}]}."""

def generate_facts(doc):
    selected=doc['selected_sentences']; mapping={v['id']:v['text'] for v in selected}
    best=[]
    for attempt in range(2):
        result=ai(FACT_PROMPT,{'sentences':selected},1400)
        if not isinstance(result,dict) or not isinstance(result.get('facts'),list):
            if attempt: raise ValueError('Invalid facts JSON')
            continue
        facts=[]; seen=set()
        for f in result['facts']:
            if not isinstance(f,dict) or not isinstance(f.get('text'),str): continue
            text=f['text'].strip(); ids=f.get('evidence_ids')
            if not text or private(text) or not isinstance(ids,list) or not ids or any(type(i) is not int or i not in mapping for i in ids): continue
            if normalize(text) in seen or not numbers(text)<=numbers(' '.join(mapping[i] for i in ids)): continue
            seen.add(normalize(text)); facts.append({'text':text,'evidence_ids':sorted(set(ids))})
        facts=facts[:5]
        if facts:
            verdict=ai('Verify each bullet against its cited source. Reject changed signs, units, numbers, missing qualifications or attribution, unsupported inferences, and duplicates. Return only {"valid_ids":[0,1]}.',[{'id':i,'fact':f['text'],'evidence':[mapping[n] for n in f['evidence_ids']]} for i,f in enumerate(facts)],500)
            if not isinstance(verdict,dict) or not valid_ids(verdict.get('valid_ids'),len(facts)): raise ValueError('Invalid evidence validation')
            facts=[facts[i] for i in sorted(verdict['valid_ids'])]
        if len(facts)>len(best): best=facts
        if len(best)==5 or not can_start(): break
    return {'id':doc['id'],'article_key':key_for(doc),'quick_facts':[f['text'] for f in best],'fact_evidence':best,'status':'complete' if len(best)==5 else 'insufficient_supported_facts','verification':'ai_source_check_not_independent'}

ALIASES={'rbi':'reserve bank of india','reserve bank of india':'reserve bank of india','sebi':'securities and exchange board of india','securities and exchange board of india':'securities and exchange board of india','isro':'indian space research organisation','indian space research organisation':'indian space research organisation','nasa':'national aeronautics and space administration','national aeronautics and space administration':'national aeronautics and space administration'}
PROPERTIES={'P571':'Founded','P159':'Headquarters','P17':'Country','P31':'Type','P749':'Parent organization','P361':'Part of','P452':'Field','P137':'Operator','P138':'Named after','P1001':'Jurisdiction','P1037':'Director or manager'}
# No dynamic office-holder or personal facts.
PROPERTIES.pop('P1037')

def static_key(topic):
    k=normalize(topic)
    if k in ALIASES: return ALIASES[k]
    for alias in sorted(ALIASES,key=len,reverse=True):
        if k.startswith(alias+' '): return ALIASES[alias]
    return k

def wiki(**params):
    req=urllib.request.Request('https://www.wikidata.org/w/api.php?'+urllib.parse.urlencode({'format':'json','maxlag':5,**params}),headers={'User-Agent':'ExamStudyAgent/8.0 (educational knowledge lookup; GitHub Actions)'})
    with urllib.request.urlopen(req,timeout=8) as response:
        obj=json.load(response)
    if 'error' in obj: raise RuntimeError('Wikidata API error')
    return obj

def wikidata_facts(topic):
    key=static_key(topic)
    found=wiki(action='wbsearchentities',search=key,language='en',type='item',limit=8).get('search',[])
    matches=[e for e in found if normalize(e.get('label',''))==key or normalize((e.get('match') or {}).get('text',''))==key]
    ids={e['id'] for e in matches if re.fullmatch(r'Q\d+',e.get('id',''))}
    if len(ids)!=1: return []
    qid=next(iter(ids)); entity=wiki(action='wbgetentities',ids=qid,props='claims|labels',languages='en').get('entities',{}).get(qid,{})
    claims=entity.get('claims',{}); label=entity.get('labels',{}).get('en',{}).get('value',topic)
    # Skip humans, even if a name matches the requested topic.
    if any(c.get('mainsnak',{}).get('datavalue',{}).get('value',{}).get('id')=='Q5' for c in claims.get('P31',[]) if isinstance(c.get('mainsnak',{}).get('datavalue',{}).get('value'),dict)): return []
    candidates=[]; targets=set()
    for prop,caption in PROPERTIES.items():
        for c in claims.get(prop,[]):
            if c.get('rank')=='deprecated' or c.get('qualifiers'): continue
            refs=[]
            for ref in c.get('references',[]):
                for snak in ref.get('snaks',{}).get('P854',[]):
                    v=snak.get('datavalue',{}).get('value')
                    if isinstance(v,str) and urllib.parse.urlsplit(v).scheme=='https' and not private(v): refs.append(v)
            if not refs: continue
            v=c.get('mainsnak',{}).get('datavalue',{}).get('value')
            if not isinstance(v,dict): continue
            if re.fullmatch(r'Q\d+',v.get('id','')):
                value=v['id']; targets.add(value)
            elif isinstance(v.get('time'),str):
                m=re.match(r'\+(\d{4})-(\d{2})-(\d{2})T',v['time'])
                if not m or v.get('precision',0)<9: continue
                y,mo,d=m.groups(); value=y
                if v.get('precision',0)>=10 and mo!='00': value+='-'+mo
                if v.get('precision',0)>=11 and d!='00': value+='-'+d
            else: continue
            candidates.append((caption,value,refs[0]))
            if len(candidates)>=12: break
        if len(candidates)>=12: break
    labels={}
    if targets:
        values=wiki(action='wbgetentities',ids='|'.join(sorted(targets)),props='labels',languages='en').get('entities',{})
        labels={k:v.get('labels',{}).get('en',{}).get('value','') for k,v in values.items()}
    out=[]; seen=set()
    for caption,value,ref in candidates:
        if value in targets: value=labels.get(value,'')
        if not value: continue
        fact=f'{label} — {caption}: {value}.'
        if fact in seen or private(fact): continue
        seen.add(fact); out.append({'fact':fact,'source':f'https://www.wikidata.org/wiki/{qid}','reference_url':ref,'verification':'reference_present_not_independently_checked'})
    return out[:5]


# Prefer the named topic. Use a broader institution only when explicitly named
# in the cleaned text. Keep these facts separate from the news.
def topic_for(doc,seed):
    topic=static_key(doc.get('topic',''))
    if topic in seed: return topic
    return topic

def static_lookup(topic,seed):
    if topic in seed:
        entries=seed[topic][:5]; return entries,'curated_seed'
    facts=wikidata_facts(topic) if topic else []
    return facts,'reference_review_required' if facts else 'pending'

def main():
    print('02 — quick facts and static knowledge',flush=True)
    docs=load_clean(); path=ROOT/'quick_facts.json'; spath=ROOT/'static_facts.json'
    old={d['id']:d for d in read(path,[]) if isinstance(d,dict) and 'id' in d}
    quick={d['id']:old[d['id']] for d in docs if d['id'] in old and old[d['id']].get('article_key')==key_for(d)}
    seed=read(ROOT/'static_gk_seed.json',{}); cachepath=ROOT/'static_gk_cache.json'; cache=read(cachepath,{})
    old_static={d['id']:d for d in read(spath,[]) if isinstance(d,dict) and 'id' in d}; static={}
    for d in docs:
        prior=old_static.get(d['id'])
        if prior and prior.get('article_key')==key_for(d): static[d['id']]=prior
    def persist():
        save(path,[quick[d['id']] for d in docs if d['id'] in quick]); save(spath,[static[d['id']] for d in docs if d['id'] in static]); save(cachepath,cache)
        REPORT.update(input_count=len(docs),quick_complete=sum(x.get('status')=='complete' for x in quick.values()),static_seed_complete=sum(x.get('status')=='curated_seed' and len(x['static_facts'])==5 for x in static.values())); report()
    persist()
    pending=[d for d in docs if quick.get(d['id'],{}).get('status')!='complete']
    for i,(d,result,error) in enumerate(parallel(pending,generate_facts),1):
        if error: print('Quick facts error',d['id'],type(error).__name__,flush=True); REPORT['article_errors']+=1
        elif len(result['quick_facts'])>=len(quick.get(d['id'],{}).get('quick_facts',[])): quick[d['id']]=result
        print(f'Facts {i}/{len(pending)}',flush=True); persist()
    # Use separate bounded network pool (no Cloudflare calls for static facts).
    topics={topic_for(d,seed) for d in docs}; missing=[t for t in sorted(topics) if t and t not in seed and not (t in cache and len(cache[t].get('facts',[]))>=5)]
    deadline=time.monotonic()+max(10,int(os.getenv('STATIC_SOFT_SECONDS','80')))
    def research(t):
        if time.monotonic()>=deadline: return [],'pending'
        return static_lookup(t,seed)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures={pool.submit(research,t):t for t in missing}
        for future in as_completed(futures):
            t=futures[future]
            try:
                vals,status=future.result()
                if len(vals)>=len(cache.get(t,{}).get('facts',[])): cache[t]={'facts':vals,'status':status}
            except Exception as exc: print('Static lookup error',t,type(exc).__name__,flush=True)
            save(cachepath,cache)
    for d in docs:
        t=topic_for(d,seed)
        if t in seed: vals,status=static_lookup(t,seed)
        else: vals,status=cache.get(t,{}).get('facts',[]),cache.get(t,{}).get('status','pending')
        static[d['id']]={'id':d['id'],'article_key':key_for(d),'topic':t,'static_facts':vals[:5],'status':status,'count':len(vals[:5]),'review_required':status!='curated_seed' or len(vals)<5}
    # Preserve independent results even when another stage is incomplete.
    for d in docs:
        quick.setdefault(d['id'],{'id':d['id'],'article_key':key_for(d),'quick_facts':[],'fact_evidence':[],'status':'pending'})
    REPORT['status']='complete' if all(x.get('status')=='complete' for x in quick.values()) and all(not x['review_required'] for x in static.values()) else 'partial'; persist()
    print('Quick facts:',REPORT['quick_complete'],'/',len(docs),'| Static GK with curated seed:',REPORT['static_seed_complete'],flush=True)

if __name__=='__main__': main()
