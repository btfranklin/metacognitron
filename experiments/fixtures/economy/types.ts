export type Town = {
  population:number, farms:number, grain:number, cash:number, price:number, kingdom?:number
}
export type Merchant = {at:number, cash:number}
export type State = {
  towns:Town[], merchants:Merchant[], seed:number, day:number, produced:number,
  eaten:number, waste:number, trades:number, treasury?:number, tariff?:number,
  allies?:number[][], embargo?:number[][]
}
