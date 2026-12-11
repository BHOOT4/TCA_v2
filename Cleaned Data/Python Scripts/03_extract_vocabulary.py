"""Stage 3: extract maximum useful vocabulary, then batch bilingual definitions."""
import os
os.environ['STAGE_NAME']='03-vocabulary'
from common import *

VOCAB_PROMPT="""Extract as many useful intermediate/advanced English words, phrasal verbs and technical expressions as possible from the provided cleaned article (up to the requested limit). Each word must appear verbatim in the text. Skip proper names, numbers, basic function words and duplicates. Return JSON array objects with word (exact form), lemma (dictionary form), pos (noun/verb/adjective/adverb/phrase), sense (context meaning), sense_tag (short stable 2-4 word label for the sense). Do not translate the source or invent absent words. Include banking, economy, legal, science and policy terms where educationally useful."""

def vocab_requests(article, items):
    result={}
    if not isinstance(items,list): return []
    for v in items:
        if not isinstance(v,dict): continue
        if private(json.dumps(v,ensure_ascii=False)) or any(not isinstance(v.get(k),str) or not v[k].strip() for k in ('word','lemma','pos','sense','sense_tag')): continue
        w=v['word'].strip(); lemma=normalize(v['lemma']); pos=normalize(v['pos']); tag=normalize(v['sense_tag'])
        if not re.fullmatch(r"[A-Za-z][A-Za-z\s'’-]{1,60}",w) or not re.search(r'(?<!\w)'+re.escape(w)+r'(?!\w)',article,re.I): continue
        if pos not in ('noun','verb','adjective','adverb','phrase') or len(tag)>65: continue
        key='v8|'+lemma+'|'+pos+'|'+tag
        result[key]={'word':w,'lemma':lemma,'pos':pos,'sense':v['sense'],'key':key}
    return list(result.values())[:VOCAB_LIMIT]

def normalize_vocab(entry,req):
    if not isinstance(entry,dict): raise ValueError('Bad vocabulary')
    result={}
    for k in ('hindi_meaning','english_meaning'):
        v=entry.get(k)
        if not isinstance(v,str) or not v.strip() or private(v): raise ValueError('Missing meaning')
        result[k]=v.strip()
    for k in ('synonyms','antonyms'):
        arr=entry.get(k,[])
        if not isinstance(arr,list): raise ValueError('Bad word array')
        result[k]=list(dict.fromkeys(normalize(w) for w in arr if isinstance(w,str) and w.strip() and normalize(w) not in ('none','n/a','not applicable','no antonym','null','not available',normalize(req['word']),req['lemma']) and not private(w)))[:3]
    result['antonym_status']='complete' if len(result['antonyms'])==3 else 'fewer_genuine_equivalents'
    result['synonym_status']='complete' if len(result['synonyms'])==3 else 'fewer_genuine_equivalents'
    return result

def vocabulary_batch(batch):
    data=[{**v,'id':i} for i,v in enumerate(batch)]
    result=ai('Give context-specific Hindi and English meanings, three genuine synonyms and three genuine antonyms of the same part of speech where possible. Do not use mere associations or unrelated opposites. Return fewer if no genuine equivalents exist; never invent. For technical terms, no antonyms is acceptable. Return JSON array objects with numeric id, hindi_meaning, english_meaning, synonyms, antonyms.',data, max(1200,240*len(batch)))
    if not isinstance(result,list): raise ValueError('Invalid vocabulary array')
    out={}
    for v in result:
        if not isinstance(v,dict) or type(v.get('id')) is not int or not 0<=v['id']<len(batch): continue
        req=batch[v['id']]
        try: out[req['key']]=normalize_vocab(v,req)
        except ValueError: continue
    return out



def extract(doc):
    for attempt in range(2):
        ans=ai(VOCAB_PROMPT,{'article':doc['article'],'limit':VOCAB_LIMIT}, min(8500,180*VOCAB_LIMIT))
        if isinstance(ans,list):
            selected=vocab_requests(doc['article'],ans)
            if selected or doc.get('language')!='en': return selected
        if attempt: raise ValueError('Invalid or empty vocabulary extraction')

def complete_entry(entry,req):
    if not isinstance(entry,dict): return None
    try: return normalize_vocab(entry,req)
    except ValueError: return None

def main():
    print('03 — vocabulary selection and global definition batches',flush=True)
    docs=load_clean(); outpath=ROOT/'vocabulary.json'; bankpath=ROOT/'vocabulary_bank.json'; reqpath=ROOT/'vocabulary_requests.json'
    old_bank=REPO/'data'/'vocabulary.json'
    bank=read(bankpath,read(old_bank,{}))
    saved=read(reqpath,{})
    requests_by_id={d['id']:saved[d['id']] for d in docs if d['id'] in saved and saved[d['id']].get('article_key')==key_for(d)}
    def persist_requests(): save(reqpath,requests_by_id)
    todo=[d for d in docs if d['id'] not in requests_by_id]
    for i,(d,result,error) in enumerate(parallel(todo,extract),1):
        if error: REPORT['vocabulary_errors']+=1; print('Vocabulary extraction error',d['id'],type(error).__name__,flush=True)
        else: requests_by_id[d['id']]={'article_key':key_for(d),'requests':result}; persist_requests()
        print(f'Vocabulary extraction {i}/{len(todo)}',flush=True); report()
    requests={v['key']:v for d in docs for v in requests_by_id.get(d['id'],{}).get('requests',[])}
    missing=[v for k,v in requests.items() if complete_entry(bank.get(k),v) is None]
    def persist():
        output=[]
        for d in docs:
            rec=requests_by_id.get(d['id']); vals=[]; pending=[]
            for req in (rec or {}).get('requests',[]):
                val=complete_entry(bank.get(req['key']),req)
                if val is None: pending.append(req)
                else:
                    technical=(req['pos']=='phrase' or (' ' in req['lemma'] and not val['synonyms'] and not val['antonyms']))
                    vals.append({**req,**val,'kind':'technical_term' if technical else 'vocabulary'})
            output.append({'id':d['id'],'article_key':key_for(d),'vocabulary':vals,'vocabulary_pending':pending,'status':'pending' if rec is None or pending else 'complete'})
        save(outpath,output); save(bankpath,bank); persist_requests()
        REPORT.update(input_count=len(docs),selected_words=len(requests),cached_entries=len(bank),article_vocabulary_entries=sum(len(r['vocabulary']) for r in output),pending_words=sum(len(r['vocabulary_pending']) for r in output)); report()
        return output
    persist()
    # Small batches prevent oversized JSON responses. Save after every batch.
    batches=chunks(missing,8)
    for i,(batch,result,error) in enumerate(parallel(batches,vocabulary_batch),1):
        if error: REPORT['vocabulary_errors']+=1; print('Definition batch error',type(error).__name__,flush=True)
        else:
            for k,v in result.items(): bank[k]=v
        print(f'Definitions {i}/{len(batches)}',flush=True); persist()
    output=persist()
    REPORT['status']='complete' if all(r['status']=='complete' for r in output) else 'partial'; report()
    # The collector can skip fully processed URLs on later days. Unfinished
    # facts/vocabulary are intentionally not marked complete.
    q={r['id']:r for r in read(ROOT/'quick_facts.json',[])}; static={r['id']:r for r in read(ROOT/'static_facts.json',[])}
    history=read(ROOT/'processed_urls.json',{})
    for d,r in zip(docs,output):
        f=q.get(d['id'],{}); g=static.get(d['id'],{})
        if r['status']=='complete' and f.get('article_key')==key_for(d) and f.get('status')=='complete' and g.get('article_key')==key_for(d) and not g.get('review_required',True):
            for url in d.get('source_urls',[]): history[canonical_url(url)]=DAY
    today=dt.date.fromisoformat(DAY); keep={}
    for url,stamp in history.items():
        try:
            if 0<=(today-dt.date.fromisoformat(stamp)).days<=7: keep[url]=stamp
        except (ValueError,TypeError): pass
    save(ROOT/'processed_urls.json',keep)
    print('Vocabulary entries:',REPORT['article_vocabulary_entries'],'pending:',REPORT['pending_words'],flush=True)

if __name__=='__main__': main()
