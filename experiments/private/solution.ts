import type {State} from './types.ts'
export function simulate(s:State, days:number) {
  s.tariff ??= 0
  s.treasury ??= 0
  s.allies ??= []
  s.embargo ??= []
  for (const t of s.towns) t.kingdom ??= 0
  for (let n=0;n<days;n++) {
    const season = 3-Math.floor(s.day/30)%4
    for (const t of s.towns) {
      s.seed = (Math.imul(s.seed,1664525)+1013904223)>>>0
      const q = s.seed%31 ? Math.floor(t.farms*season*t.population/10) : 0
      t.grain += q
      s.produced += q
      const meal = Math.min(t.population,t.grain)
      s.eaten += meal
      t.grain -= meal
      if (meal<t.population) t.population -= Math.ceil((t.population-meal)/3)
      else if (s.day%10===9 && t.grain>=2*t.population && t.population && t.population<500) t.population++
      if (t.grain>5000) { s.waste+=t.grain-5000; t.grain=5000 }
      t.price = Math.min(50,1+Math.floor(8*t.population/(1+t.grain)))
    }
    for (const m of s.merchants) {
      const a=s.towns[m.at]
      if (!a.grain || m.cash<a.price) continue
      let destination=-1, best=0, fee=0
      for(let d=1;d<=2;d++){
        const j=(m.at+d)%s.towns.length, b=s.towns[j]
        if (b.cash<b.price || b.grain>=5000) continue
        let tax=0
        if(a.kingdom!==b.kingdom){
          const pair=([x,y]:number[])=>x===a.kingdom && y===b.kingdom
          if(s.embargo.some(pair)) continue
          tax=Math.floor(b.price*(s.allies.some(pair)?Math.floor(s.tariff/2):s.tariff)/100)
        }
        const net=b.price-a.price-tax
        if(net>best){best=net;destination=j;fee=tax}
      }
      if(destination>=0){
        const b=s.towns[destination]
        a.grain--; b.grain++; a.cash+=a.price; b.cash-=b.price
        s.treasury+=fee; m.cash+=best; m.at=destination; s.trades++
      }
    }
    s.day++
  }
  return s
}
