import {simulate} from './economy.ts'
import {createHash} from 'node:crypto'
import {readFileSync} from 'node:fs'
const stable = o => Array.isArray(o) ? o.map(stable) : o && typeof o==='object'
 ? Object.fromEntries(Object.keys(o).sort().map(k=>[k, stable(o[k])])) : o
const hash = s => createHash('sha256').update(JSON.stringify(stable(s))).digest('hex')
const results = JSON.parse(readFileSync(0,'utf8')).map(({state,days,split})=>{
  try{
    const s=split===undefined ? state : JSON.parse(JSON.stringify(simulate(state,split)))
    return hash(simulate(s,days-(split??0)))
  }catch{return null}
})
console.log(JSON.stringify(results))
