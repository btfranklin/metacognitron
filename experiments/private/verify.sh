set -eu
node public.ts
node --input-type=module <<'JS'
import assert from 'node:assert/strict'
import {simulate} from './economy.ts'
for (let seed=1;seed<=120;seed++) {
 const s={day:seed,seed,tariff:40,trades:0,eaten:0,waste:0,produced:0,
  towns:[0,1,2].map(i=>({population:10, farms:i, grain:i?0:200,cash:1000,price:0,kingdom:i})),
  merchants:[{cash:80,at:0}]}
 const end=simulate(structuredClone(s),50)
 assert.deepEqual(end,simulate(simulate(structuredClone(s),3),47))
 assert.equal(end.day,seed+50)
 assert.equal(end.towns.reduce((t,x)=>t+x.cash,0)+end.merchants[0].cash+end.treasury,3080)
 assert.equal(end.towns.reduce((t,x)=>t+x.grain,0),200+end.produced-end.waste-end.eaten)
 assert.ok(end.towns.every(t=>t.price<=50 && t.population>=0))
}
JS
