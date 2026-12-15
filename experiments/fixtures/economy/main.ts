import { readFileSync } from 'node:fs'
import { simulate } from './economy.ts'
const input = JSON.parse(readFileSync(0, 'utf8'))
console.log(JSON.stringify(input.map(({state,days}) => simulate(state, days))))
