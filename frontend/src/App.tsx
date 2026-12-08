import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { Activity, Bell, BellRing, ChevronRight, CircleAlert, Clock3, History, LayoutDashboard, LogOut, Pause, Plus, Search, Settings, Shield, Zap } from 'lucide-react'
import { api, ApiError, errorMessage, setSession, type Account, type Alert, type AlertStatus, type Destination, type Event, type Provider, type Summary } from './api'
import { AdminView } from './AdminView'
import { AlertEditor } from './AlertEditor'
import { AuthView } from './AuthView'
import { conditions, formatPrice, formatTime, marketKind, venue } from './format'
import { SettingsView } from './SettingsView'
import { Badge, Brand, Empty, Notice, Pager } from './ui'

type Page = 'alerts' | 'history' | 'settings' | 'admin'
const nav: { key: Page; label: string; icon: typeof Bell }[] = [
  { key: 'alerts', label: 'Alerts', icon: LayoutDashboard }, { key: 'history', label: 'History', icon: History },
  { key: 'settings', label: 'Settings', icon: Settings }, { key: 'admin', label: 'Administration', icon: Shield },
]
const blank: Summary = { active: 0, paused: 0, triggered: 0, failed: 0 }
const pageSize = 25

function currentPage(): Page {
  const name = window.location.hash.slice(1)
  return nav.find(item => item.key === name)?.key || 'alerts'
}

export function App() {
  const [account, setAccount] = useState<Account | null | undefined>(undefined)
  const [startError, setStartError] = useState('')
  const [page, setPage] = useState<Page>(currentPage)
  const updateAccount = useCallback((data: Account | null) => { setSession(data); setAccount(data) }, [])
  const checkSession = useCallback(async () => {
    setStartError('')
    try { updateAccount(await api<Account>('/me')) }
    catch (e) {
      if (e instanceof ApiError && e.status === 401) updateAccount(null)
      else setStartError(errorMessage(e))
    }
  }, [updateAccount])
  useEffect(() => {
    const route = () => setPage(currentPage())
    const expire = () => updateAccount(null)
    window.addEventListener('hashchange', route)
    window.addEventListener('session-expired', expire)
    void checkSession()
    return () => { window.removeEventListener('hashchange', route); window.removeEventListener('session-expired', expire) }
  }, [checkSession, updateAccount])

  if (account === undefined) return <main className="auth-shell"><div className="auth-card"><Brand />{startError ?
    <><Notice error>{startError}</Notice><button onClick={() => void checkSession()}>Try again</button></> : <p role="status">Checking your session…</p>}</div></main>
  if (!account) return <AuthView loggedIn={updateAccount} />
  return <Dashboard key={account.id} account={account} page={page === 'admin' && account.role !== 'ADMIN' ? 'alerts' : page} updated={updateAccount} />
}

function Stat({ title, value, icon, tone, text }: { title: string; value: number; icon: ReactNode; tone: string; text: string }) {
  return <div className="stat"><div><span>{title}</span><strong>{value}</strong><small>{text}</small></div><span className={'stat-icon ' + tone}>{icon}</span></div>
}

function Dashboard({ account, page, updated }: { account: Account; page: Page; updated: (data: Account | null) => void }) {
  const [summary, setSummary] = useState(blank)
  const [providers, setProviders] = useState<Provider[]>([])
  const [destination, setDestination] = useState<Destination | null>(null)
  const [alerts, setAlerts] = useState<Alert[]>([])
  const [events, setEvents] = useState<{ items: Event[]; has_more: boolean }>({ items: [], has_more: false })
  const [alertPage, setAlertPage] = useState(0)
  const [eventPage, setEventPage] = useState(0)
  const [status, setStatus] = useState('')
  const [symbolInput, setSymbolInput] = useState('')
  const [symbol, setSymbol] = useState('')
  const [provider, setProvider] = useState('')
  const [timeframe, setTimeframe] = useState('')
  const [kind, setKind] = useState('')
  const [editor, setEditor] = useState<Alert | 'new' | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [loading, setLoading] = useState(true)
  const [revision, setRevision] = useState(0)
  const reload = useCallback(() => setRevision(n => n + 1), [])
  const zone = account.timezone

  useEffect(() => { setMessage(''); setError('') }, [page])

  useEffect(() => {
    const timeout = window.setTimeout(() => { setSymbol(symbolInput); setAlertPage(0) }, 250)
    return () => window.clearTimeout(timeout)
  }, [symbolInput])

  useEffect(() => {
    let live = true
    let pending = false
    async function load() {
      if (pending) return
      pending = true
      const query = new URLSearchParams({ offset: String(alertPage * pageSize), page_size: String(pageSize + 1) })
      for (const [key, value] of Object.entries({ status, symbol, provider, timeframe, market_type: kind })) {
        if (value) query.set(key, value)
      }
      try {
        const [sources, discord, totals] = await Promise.all([api<Provider[]>('/providers'), api<Destination>('/settings/discord'), api<Summary>('/summary')])
        const rows = page === 'alerts' ? await api<Alert[]>('/alerts?' + query) : null
        const history = page === 'history' ? await api<{ items: Event[]; has_more: boolean }>('/events?offset=' + eventPage * pageSize) : null
        if (!live) return
        setProviders(sources); setDestination(discord); setSummary(totals)
        if (rows) setAlerts(rows)
        if (history) setEvents(history)
      } catch (e) { if (live) setError(errorMessage(e)) }
      finally { if (live) setLoading(false); pending = false }
    }
    const visible = () => { if (!document.hidden) void load() }
    void load()
    document.addEventListener('visibilitychange', visible)
    const timer = window.setInterval(visible, 5000)
    return () => { live = false; window.clearInterval(timer); document.removeEventListener('visibilitychange', visible) }
  }, [page, alertPage, eventPage, status, symbol, provider, timeframe, kind, revision])

  async function run(id: string, path: string, method: string, feedback: string) {
    setBusy(id); setError(''); setMessage('')
    try {
      const response = await api<{ status?: AlertStatus; revision?: number }>(path, method)
      if (path.startsWith('/alerts/')) {
        const oldAlert = alerts.find(alert => alert.id === id)
        const resultingStatus = response.status
        setAlerts(rows => rows.flatMap(alert => {
          if (alert.id !== id) return [alert]
          if (!resultingStatus || (status && resultingStatus !== status)) return []
          return [{ ...alert, status: resultingStatus, revision: response.revision || alert.revision,
            readiness: resultingStatus === 'ACTIVE' && alert.feed.status === 'LIVE' ? 'INITIALIZING' : alert.readiness }]
        }))
        if (oldAlert && oldAlert.status !== resultingStatus) {
          setSummary(counts => {
            const updatedCounts = { ...counts }
            updatedCounts[oldAlert.status.toLowerCase() as 'active' | 'paused' | 'triggered'] -= 1
            if (resultingStatus) updatedCounts[resultingStatus.toLowerCase() as 'active' | 'paused' | 'triggered'] += 1
            return updatedCounts
          })
        }
      }
      setMessage(feedback); reload()
    }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy('') }
  }
  const enabled = providers.filter(item => item.enabled)
  const latest = enabled.map(item => item.last_closed_at).filter((time): time is string => time !== null).sort().at(-1)
  const titles = { alerts: 'Alerts', history: 'Trigger history', settings: 'Settings', admin: 'Administration' }
  const descriptions = { alerts: 'Monitor price levels on confirmed candle closes.', history: 'Review confirmed triggers and Discord delivery.', settings: 'Manage Discord delivery, your timezone and your account.', admin: 'Manage invites, access and service health.' }

  return <div className="app-shell">
    <aside className="sidebar"><Brand /><nav aria-label="Main navigation">
      {nav.filter(item => item.key !== 'admin' || account.role === 'ADMIN').map(({ key, label, icon: Icon }) =>
        <a key={key} href={'#' + key} aria-current={page === key ? 'page' : undefined}><Icon size={19} /><span>{label}</span>{page === key && <ChevronRight className="nav-arrow" size={15} />}</a>)}
    </nav><div className="sidebar-bottom"><div className="account"><span className="avatar">{account.email.slice(0, 2).toUpperCase()}</span><div><strong>{account.email}</strong><small>{account.role === 'ADMIN' ? 'Administrator' : 'Account'}</small></div></div>
      <button className="sign-out" disabled={busy === 'logout'} onClick={async () => {
        setBusy('logout')
        try { await api('/auth/logout', 'POST'); updated(null) }
        catch (e) { setError(errorMessage(e)) }
        finally { setBusy('') }
      }}><LogOut size={17} /> Sign out</button></div>
    </aside>
    <main className="workspace">
      <header className="topbar"><span><Activity size={16} /> Market monitoring</span><a className="discord-link" href="#settings"><SendIndicator configured={destination?.configured} /></a></header>
      <div className="content">
      <div className="page-head"><div><h1>{titles[page]}</h1><p>{descriptions[page]}</p></div>
        {page === 'alerts' && <button className="primary" onClick={() => { setMessage(''); setEditor('new') }}><Plus size={18} /> New alert</button>}
      </div>
      {error && <Notice error>{error}</Notice>}{message && <Notice>{message}</Notice>}
      {page === 'alerts' && <>
        <div className="stats">
          <Stat title="Active alerts" value={summary.active} icon={<Bell size={20} />} tone="green" text={account.max_active_alerts + ' active alert limit'} />
          <Stat title="Paused" value={summary.paused} icon={<Pause size={20} />} tone="amber" text="Monitoring paused" />
          <Stat title="Triggered" value={summary.triggered} icon={<Zap size={20} />} tone="violet" text="Completed one-shot alerts" />
          <Stat title="Failed deliveries" value={summary.failed} icon={<CircleAlert size={20} />} tone="red" text="Review in History" />
        </div>
        <section className="feed-strip" aria-label="Market feed status"><strong><Activity size={18} /> Market feeds</strong>
          <div className="feed-list">{enabled.length ? enabled.map(item => <span key={item.provider + item.market_type} title={formatTime(item.last_closed_at, zone)}>
            {venue(item.provider)} {marketKind(item.market_type)} <Badge status={item.status} /></span>) : <span>No feeds enabled</span>}</div>
          {latest && <small title="Most recent confirmed close across active feeds"><Clock3 size={14} /> {formatTime(latest, zone)}</small>}
        </section>
        <section className="panel">
          <div className="section-head"><div><h2>Alert rules</h2><p>View and manage the levels you’re monitoring.</p></div></div>
          <div className="filters"><label className="search"><Search size={17} /><input aria-label="Search symbols" placeholder="Search symbols…" value={symbolInput} onChange={e => setSymbolInput(e.target.value)} maxLength={80} /></label>
            <select aria-label="Alert status" value={status} onChange={e => { setStatus(e.target.value); setAlertPage(0) }}><option value="">All statuses</option><option value="ACTIVE">Active</option><option value="PAUSED">Paused</option><option value="TRIGGERED">Triggered</option></select>
            <select aria-label="Provider" value={provider} onChange={e => { setProvider(e.target.value); setAlertPage(0) }}><option value="">All providers</option><option value="binance">Binance</option><option value="bybit">Bybit</option></select>
            <select aria-label="Market type" value={kind} onChange={e => { setKind(e.target.value); setAlertPage(0) }}><option value="">All markets</option>
              {['spot', 'usdm_perpetual', 'usdt_perpetual'].map(value => <option value={value} key={value}>{marketKind(value)}</option>)}</select>
            <select aria-label="Timeframe" value={timeframe} onChange={e => { setTimeframe(e.target.value); setAlertPage(0) }}><option value="">All timeframes</option>
              {['1m', '3m', '5m', '15m', '30m', '1h', '4h', '1d'].map(value => <option key={value}>{value}</option>)}</select>
          </div>
          {alerts.length > 0 ? <div className="table-wrap"><table className="responsive-table"><thead><tr><th>Instrument</th><th>Rule</th><th>Target</th><th>Last close</th><th>Frequency</th><th>Status</th><th>Actions</th></tr></thead><tbody>
            {alerts.slice(0, pageSize).map(alert => <tr key={alert.id}>
              <td data-label="Instrument"><strong>{alert.chart_symbol || alert.instrument_id}</strong><small>{venue(alert.provider)} · {marketKind(alert.market_type)}</small><small>{alert.instrument_id} · Last trade · UTC</small></td>
              <td data-label="Rule">{conditions[alert.condition]} <small>{alert.timeframe}{alert.label && ' · ' + alert.label}</small></td>
              <td data-label="Target" className="numeric">{formatPrice(alert.target_price)}</td>
              <td data-label="Last close" className="numeric">{formatPrice(alert.feed.last_close)}{alert.feed.last_closed_at && <small>{formatTime(alert.feed.last_closed_at, zone)}</small>}</td>
              <td data-label="Frequency">{alert.frequency === 'ONCE' ? 'Once' : 'Recurring'}</td>
              <td data-label="Status"><Badge status={alert.status} />{alert.status === 'ACTIVE' && <small title={alert.feed.detail}><Badge status={alert.readiness} /></small>}{alert.status === 'ACTIVE' && alert.feed.detail && <small>{alert.feed.detail}</small>}</td>
              <td className="cell-actions"><div className="row-actions"><button disabled={!!busy} onClick={() => setEditor(alert)}>Edit</button>
                {alert.status === 'ACTIVE' && <button disabled={!!busy} onClick={() => void run(alert.id, '/alerts/' + alert.id + '/pause', 'POST', 'Alert paused.')}>Pause</button>}
                {alert.status === 'PAUSED' && <button disabled={!!busy} onClick={() => void run(alert.id, '/alerts/' + alert.id + '/resume', 'POST', 'Alert resumed.')}>Resume</button>}
                {alert.status === 'TRIGGERED' && <button disabled={!!busy} onClick={() => void run(alert.id, '/alerts/' + alert.id + '/rearm', 'POST', 'Alert rearmed.')}>Rearm</button>}
                <button className="danger-text" disabled={!!busy} onClick={() => { if (window.confirm('Delete this alert? Its trigger history will be kept.')) void run(alert.id, '/alerts/' + alert.id, 'DELETE', 'Alert deleted.') }}>Delete</button></div></td>
            </tr>)}
          </tbody></table></div> : loading ? <p className="table-note">Loading alerts…</p> :
            <Empty icon={<BellRing size={24} />} title={status || symbol || provider || kind || timeframe ? 'No matching alerts' : 'No alerts yet'}
              detail={status || symbol || provider || kind || timeframe ? 'Adjust your filters to see other alerts.' : 'Create an alert to monitor a price level on a confirmed candle close.'}
              action={!status && !symbol && !provider && !kind && !timeframe && <button className="primary" onClick={() => setEditor('new')}><Plus size={17} /> New alert</button>} />}
          <Pager page={alertPage} next={alerts.length > pageSize} onPage={setAlertPage} />
        </section>
      </>}
      {page === 'history' && <section className="panel"><div className="section-head"><div><h2>Alert events</h2><p>Completed delivery history is kept for {account.history_days} days.</p></div></div>
        {events.items.length ? <div className="table-wrap"><table className="responsive-table"><thead><tr><th>Candle close</th><th>Market</th><th>Condition</th><th>Target</th><th>Actual close</th><th>Discord delivery</th></tr></thead><tbody>
        {events.items.map(event => <tr key={event.id}><td data-label="Candle close">{formatTime(event.candle_closed_at, zone)}{event.recovered && <small>Recovered candle</small>}</td>
          <td data-label="Market"><strong>{event.chart_symbol || event.instrument_id}</strong><small>{venue(event.provider)} · {marketKind(event.market_type)} · {event.timeframe}</small></td>
          <td data-label="Condition">{conditions[event.condition]}{event.label && <small>{event.label}</small>}</td><td data-label="Target" className="numeric">{formatPrice(event.target_price)}</td><td data-label="Actual close" className="numeric">{formatPrice(event.actual_close)}</td>
          <td data-label="Discord delivery"><Badge status={event.delivery} />{event.error && <small>{event.error}</small>}
            {['FAILED', 'CANCELLED'].includes(event.delivery) && <button className="retry" disabled={!!busy} onClick={() => void run(event.id, '/events/' + event.id + '/retry', 'POST', 'Delivery queued for retry.')}>Retry delivery</button>}</td></tr>)}</tbody></table></div>
          : <Empty icon={<History size={24} />} title="No events on this page" detail="Confirmed triggers will appear here with their delivery status." />}
        <Pager page={eventPage} next={events.has_more} onPage={setEventPage} />
      </section>}
      {page === 'settings' && <SettingsView account={account} destination={destination} reload={reload} updated={updated} />}
      {page === 'admin' && <AdminView account={account} />}
      </div>
    </main>
    {editor && <AlertEditor alert={editor === 'new' ? undefined : editor} providers={providers} close={() => setEditor(null)}
      saved={() => { setMessage(editor === 'new' ? 'Alert created.' : 'Alert updated and rearmed.'); setEditor(null); reload() }} />}
  </div>
}

function SendIndicator({ configured }: { configured?: boolean }) {
  return <><i className={configured ? 'connected-dot' : 'neutral-dot'} /> Discord {configured ? 'configured' : 'not configured'} <ChevronRight size={15} /></>
}
