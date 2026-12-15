import assert from 'node:assert/strict'
import {simulate} from './economy.ts'
const state = {day:0,seed:1,trades:0,eaten:0,waste:0,produced:0,
  towns:[0,1,2].map(i=>({population:10, farms:i, grain:10,cash:100,price:0})),
  merchants:[{cash:80,at:1}]}
const trial = (days:number) => simulate(structuredClone(state),days)
assert.deepEqual(trial(10), simulate(JSON.parse(JSON.stringify(trial(4))),6))
const t = trial(1)
assert.equal(t.day,1)
assert.equal(t.eaten,30)
assert.equal(t.towns.reduce((v,a)=>v+a.grain,0),30+t.produced-t.eaten-t.waste)
assert.equal(t.towns.reduce((v,a)=>v+a.cash,0)+t.merchants[0].cash,380)
console.log("public checks passed")
