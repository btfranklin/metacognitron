import type {State} from './types.ts'
// Incomplete legacy implementation. Check all assumptions against the rules.
export function simulate(s:State, days:number) {
  for (let n=0; n<days; n++) {
    for (const town of s.towns) {
      const harvest = town.farms * 3
      s.produced += harvest
      town.grain += harvest
      town.grain -= town.population
      s.eaten += town.population
      town.price += town.grain < 0 ? 10 : 1
    }
    s.day++
  }
  return s
}
