import argparse, json, random
from collections import defaultdict
from pathlib import Path
import pandas as pd

def show(df, labels):
    print('CSV header:', list(df.columns)); print('First 3 rows:');
    for r in df.head(3).to_dict('records'): print(r)
    print('Labels JSON structure:', type(labels).__name__, 'len=', len(labels))
    print('First label keys:', list(labels[0].keys()) if labels else [])
    print('Category values:', sorted({str(r.get('category')) for r in labels if r.get('category') is not None}))
    print('Veracity values:', sorted({str(r.get('veracity')) for r in labels if r.get('veracity') is not None}))

def szs(df):
    children=defaultdict(list)
    for r in df.to_dict('records'):
        p=str(r.get('parent_id') or '')
        if p: children[p].append(str(r['post_id']))
    out={}
    for src in df.loc[df['interaction_type'].eq('source'),'post_id'].drop_duplicates().tolist():
        src=str(src); st=[src]; seen=set();
        while st:
            x=st.pop();
            if x in seen: continue
            seen.add(x); st.extend(children.get(x, []))
        out[src]=len(seen)
    return out

def pick(event, roots, sizes, label_map, rng):
    source=[t for t in roots if sizes.get(t,1)==1]; largest=sorted(roots,key=lambda t:(-sizes.get(t,1),t))[:2]
    chosen=[]; 
    for t in source[:2]+[t for t in largest if t not in source[:2]]:
        if t not in chosen: chosen.append(t)
    rem=[t for t in roots if t not in chosen]; rng.shuffle(rem); chosen+=rem[:10-len(chosen)]
    cats=sorted(set(label_map.get(event,{}).values()))
    if len(cats)>1:
        for cat in cats:
            if not any(label_map.get(event,{}).get(t)==cat for t in chosen):
                opts=[t for t in roots if label_map.get(event,{}).get(t)==cat and t not in chosen]
                if opts:
                    pick=opts[rng.randrange(len(opts))]; idx=next((i for i,t in enumerate(chosen) if label_map.get(event,{}).get(t)!=cat), len(chosen)-1); chosen[idx]=pick
    short='';
    if len(source)<2: short+='source-only=%d<2; '%len(source)
    if len(largest)<2: short+='largest=%d<2; '%len(largest)
    if len(cats)==1: short+=f'only-label={cats[0]}; '
    elif len(cats)>1:
        for cat in cats:
            if not any(label_map.get(event,{}).get(t)==cat for t in chosen): short+=f'missing-{cat}; '
    return chosen[:10], short.strip('; ')

def main():
    p=argparse.ArgumentParser(); p.add_argument('--interactions', default='data/processed/interactions.csv'); p.add_argument('--labels', default='data/processed/veracity_labels.json'); p.add_argument('--out', default='data/processed/sample_threads.json'); args=p.parse_args()
    df=pd.read_csv(args.interactions, dtype=str); labels=json.load(open(args.labels, encoding='utf-8'))
    show(df, labels)
    label_map=defaultdict(dict)
    for r in labels:
        e=str(r.get('event')); pid=str(r.get('post_id')); cat=r.get('category')
        if e and pid and cat is not None: label_map[e][pid]=str(cat)
    rng=random.Random(42); out={'seed':42,'threads_per_event':10,'events':{},'shortfalls':{}}
    roots=defaultdict(list)
    for e,pid in df.loc[df['interaction_type'].eq('source'),['event','post_id']].drop_duplicates().itertuples(index=False,name=None): roots[e].append(str(pid))
    for e in sorted(roots):
        chosen, short = pick(e, roots[e], szs(df[df['event'].eq(e)]), label_map, rng)
        if len(chosen)<10: fill=[t for t in roots[e] if t not in chosen]; rng.shuffle(fill); chosen+=fill[:10-len(chosen)]
        out['events'][e]=chosen[:10];
        if short: out['shortfalls'][e]=short
    Path(args.out).parent.mkdir(parents=True, exist_ok=True); open(args.out,'w',encoding='utf-8').write(json.dumps(out, indent=2))
    print('\nVALIDATION');
    checks=[('Exactly 9 events', len(out['events'])==9)]
    for e,tids in out['events'].items():
      ok=len(tids)==len(set(tids))==10 or e in out['shortfalls']; checks.append((f'{e} unique length', ok))
      for tid in tids: checks.append((f'{e}:{tid} exists', tid in set(df['post_id'].astype(str).tolist()))); checks.append((f'{e}:{tid} label', tid in label_map.get(e,{})))
      cats={label_map.get(e,{}).get(t) for t in tids}
      all_cats=set(label_map.get(e,{}).values())
      if not all_cats: checks.append((f'{e} both labels', True))
      elif len(all_cats)==1: checks.append((f'{e} both labels', True))
      else: checks.append((f'{e} both labels', len(cats & all_cats)>1))
    for name, ok in checks: print(f'{name}: {'PASS' if ok else 'FAIL'}')
    print('\nSummary table:'); print(f"{'event':<35} {'threads':>7} {'source-only':>12} {'largest':>9} {'label counts':>20} {'total posts':>12}")
    for e,tids in out['events'].items():
      sizes = szs(df[df['event'].eq(e)]); source=sum(1 for t in tids if sizes.get(t,0)==1); largest=max((sizes.get(t,0) for t in tids), default=0); counts={k:sum(1 for t in tids if label_map.get(e,{}).get(t)==k) for k in sorted(set(label_map.get(e,{}).values()))}; total=sum(sizes.get(t,0) for t in tids); print(f"{e:<35} {len(tids):>7} {source:>12} {largest:>9} {str(counts):>20} {total:>12}")
    print('Total posts in sample:', sum(szs(df[df['event'].eq(e)]).get(t,0) for e,tids in out['events'].items() for t in tids))

if __name__=='__main__': main()
