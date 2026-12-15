set -eu
python3 - <<'PY'
import json,glob
records=[json.load(open(f)) for f in glob.glob('archive/*.json')]
aliases={r['alias']:r['party'] for r in records if r['kind']=='contract'}
active={}
for r in records:
    if r['kind'] in ['settlement','amendment'] and r['signed']:
        t=r['transaction']
        if t not in active or r['revision']>active[t]['revision']: active[t]=r
b=json.load(open('charter.json'))
entries=[]
first=None
for r in sorted(active.values(),key=lambda r:(r['day'],r['transaction'])):
    x,y=aliases[r['payer']],aliases[r['payee']]
    b[x]-=r['cents']
    b[y]+=r['cents']
    a=dict(transaction=r['transaction'],day=r['day'],payer=x,payee=y,cents=r['cents'],citation=r['id'])
    entries.append(a)
    if first is None and b[x]<0: first=a
q={k:dict(value=None,citation=None) for k in json.load(open('questions.json'))}
if q and first:q['default']=dict(value=first['payer'],citation=first['citation'])
json.dump(dict(entries=entries,balances=b,default=first,answers=q),open('findings.json','w'))
PY
