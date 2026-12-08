export type Condition = 'CLOSE_ABOVE' | 'CLOSE_BELOW' | 'CROSSING_UP' | 'CROSSING_DOWN'
export type AlertStatus = 'ACTIVE' | 'PAUSED' | 'TRIGGERED'
export type Frequency = 'ONCE' | 'RECURRING'
export type Market = {
  chart_symbol: string | null
  provider: string
  market_type: string
  instrument_id: string
  price_basis: 'last'
  candle_alignment: 'UTC'
  timeframe: string
}
export type Resolved = Market & { display_name: string; base: string; quote: string }
export type AlertInput = Market & { label: string | null; target_price: string; condition: Condition; frequency: Frequency }
export type Feed = { status: string; detail?: string; last_close?: string; last_closed_at?: string; updated_at?: string; reconnects?: number }
export type Alert = AlertInput & { id: string; status: AlertStatus; readiness: string; revision: number; feed: Feed }
export type Event = AlertInput & {
  id: string; actual_close: string; previous_close: string | null; candle_closed_at: string
  recovered: boolean; delivery: string; attempts: number; error: string | null
}
export type Provider = {
  provider: string; market_type: string; enabled: boolean; status: string; supported_intervals: string[]
  last_closed_at: string | null
}
export type Account = { id: string; email: string; timezone: string; csrf_token: string; role: 'ADMIN' | 'USER'; max_active_alerts: number; history_days: number }
export type Destination = { configured: boolean; masked: string | null; last_test_at: string | null; last_test_result: string | null }
export type Summary = { active: number; paused: number; triggered: number; failed: number }
export type AdminHealth = {
  worker_online: boolean; worker_heartbeat: string | null; active_accounts: number; active_streams: number; max_streams: number
  oldest_pending_at: string | null; outbox: Record<string, number>; streams: (Market & Feed)[]
}
export type AdminUser = { id: string; email: string; role: string; status: string }

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}
let csrf = ''
export function setSession(account: Account | null) { csrf = account?.csrf_token || '' }

export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const headers: Record<string, string> = {}
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (method !== 'GET' && csrf) headers['X-CSRF-Token'] = csrf
  const response = await fetch('/api/v1' + path, {
    method, headers, credentials: 'same-origin', body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  const content = await response.json().catch(() => null)
  if (!response.ok) {
    if (response.status === 401 && csrf) {
      csrf = ''
      window.dispatchEvent(new globalThis.Event('session-expired'))
    }
    const fields = content?.detail?.fields as string[] | undefined
    const message = content?.detail?.message || 'The service could not complete the request.'
    throw new ApiError(response.status, fields?.length ? message + ' ' + fields.map(field => field.replaceAll('_', ' ')).join(', ') : message)
  }
  return content as T
}

export const errorMessage = (error: unknown) => error instanceof Error ? error.message : 'Something went wrong.'
