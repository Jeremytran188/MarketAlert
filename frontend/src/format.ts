import type { Condition } from './api'

export const conditions: Record<Condition, string> = {
  CLOSE_ABOVE: 'Close above',
  CLOSE_BELOW: 'Close below',
  CROSSING_UP: 'Crossing up',
  CROSSING_DOWN: 'Crossing down',
}
export const venue = (provider: string) => ({ binance: 'Binance', bybit: 'Bybit' }[provider] || provider)
export const marketKind = (kind: string) => ({
  spot: 'Spot', usdm_perpetual: 'USDⓈ-M Perpetual', usdt_perpetual: 'USDT Perpetual',
}[kind] || kind)

export function formatPrice(value?: string | null) {
  if (!value) return '—'
  const [integer, decimal] = value.split('.')
  return integer.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (decimal === undefined ? '' : '.' + decimal)
}

export const validPrice = (value: string) => /^\d{1,38}(\.\d{1,18})?$/.test(value) && /[1-9]/.test(value)

export function formatTime(value: string | null | undefined, timezone: string) {
  if (!value) return '—'
  return new Intl.DateTimeFormat('en-AU', {
    timeZone: timezone, day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
    second: '2-digit', timeZoneName: 'short',
  }).format(new Date(value))
}
