import { useState, type FormEvent } from 'react'
import { ArrowRight, CheckCircle2, Search } from 'lucide-react'
import { api, errorMessage, type Alert, type AlertInput, type Condition, type Frequency, type Provider, type Resolved } from './api'
import { conditions, formatPrice, marketKind, validPrice, venue } from './format'
import { Modal, Notice } from './ui'

type SymbolItem = { instrument_id: string; base: string; quote: string }
const intervals = ['1m', '3m', '5m', '15m', '30m', '1h', '4h', '1d']

export function AlertEditor({ alert, providers, close, saved }: {
  alert?: Alert; providers: Provider[]; close: () => void; saved: () => void
}) {
  const enabled = providers.filter(provider => provider.enabled)
  const [mode, setMode] = useState<'alias' | 'manual'>(alert && !alert.chart_symbol ? 'manual' : 'alias')
  const [chart, setChart] = useState(alert?.chart_symbol || '')
  const [source, setSource] = useState(alert ? alert.provider + ':' + alert.market_type : '')
  const [instrument, setInstrument] = useState(alert?.instrument_id || '')
  const [timeframe, setTimeframe] = useState(alert?.timeframe || '15m')
  const [target, setTarget] = useState(alert?.target_price || '')
  const [condition, setCondition] = useState<Condition | ''>(alert?.condition || '')
  const [frequency, setFrequency] = useState<Frequency>(alert?.frequency || 'ONCE')
  const [label, setLabel] = useState(alert?.label || '')
  const [resolved, setResolved] = useState<Resolved | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [search, setSearch] = useState('')
  const [results, setResults] = useState<{ items: SymbolItem[]; total: number } | null>(null)
  const [resultPage, setResultPage] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const capabilities = enabled.find(p => p.provider + ':' + p.market_type === source)

  function clearResolution() {
    setResolved(null)
    setConfirmed(false)
    setError('')
  }
  async function resolve() {
    setBusy(true)
    clearResolution()
    try {
      const [provider, market_type] = source.split(':')
      const body = mode === 'alias' ? { chart_symbol: chart.trim(), timeframe } :
        { provider, market_type, instrument_id: instrument.trim(), timeframe }
      setResolved(await api<Resolved>('/markets/resolve', 'POST', body))
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }
  async function find(page: number) {
    setBusy(true); setError('')
    try {
      const [provider, market_type] = source.split(':')
      const query = new URLSearchParams({ provider, market_type, q: search, offset: String(page * 8), page_size: '8' })
      setResults(await api<{ items: SymbolItem[]; total: number }>('/markets?' + query))
      setResultPage(page)
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }
  async function save(event: FormEvent) {
    event.preventDefault()
    if (!resolved || !confirmed || !condition || !validPrice(target)) return
    setBusy(true); setError('')
    try {
      const { chart_symbol, provider, market_type, instrument_id, timeframe, price_basis, candle_alignment } = resolved
      const body: AlertInput = { chart_symbol, provider, market_type, instrument_id, timeframe, price_basis, candle_alignment,
        target_price: target, label: label.trim() || null, condition, frequency }
      await api(alert ? '/alerts/' + alert.id : '/alerts', alert ? 'PATCH' : 'POST', body)
      saved()
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  return <Modal title={alert ? 'Edit alert' : 'New alert'} close={() => { if (!busy) close() }}>
    <form onSubmit={save} className="form modal-body">
      {error && <Notice error>{error}</Notice>}
      {!enabled.length && <Notice>No markets are enabled on this deployment. An administrator can enable validated feeds.</Notice>}
      <fieldset disabled={busy}>
      <legend>Market source</legend>
      <div className="segmented">
        <button type="button" aria-pressed={mode === 'alias'} onClick={() => { setMode('alias'); clearResolution() }}>Chart identifier</button>
        <button type="button" aria-pressed={mode === 'manual'} onClick={() => { setMode('manual'); clearResolution() }}>Select market</button>
      </div>
      {mode === 'alias' ? <label>Exchange-qualified symbol<input value={chart} onChange={e => { setChart(e.target.value); clearResolution() }} placeholder="BINANCE:BTCUSDT" maxLength={80} required /></label>
        : <>
          <label>Provider and market<select value={source} onChange={e => {
            setSource(e.target.value); setInstrument(''); setResults(null); clearResolution()
          }} required><option value="">Choose a market</option>
            {enabled.map(p => <option key={p.provider + p.market_type} value={p.provider + ':' + p.market_type}>{venue(p.provider)} · {marketKind(p.market_type)}</option>)}</select></label>
          <label>Find an instrument<div className="with-button"><input value={search} onChange={e => { setSearch(e.target.value); setResults(null) }} placeholder="Search symbols" maxLength={48} />
            <button type="button" disabled={!source} onClick={() => void find(0)}><Search size={16} /> Search</button></div></label>
          {results && <div className="search-results" aria-label="Matching instruments">
            {results.items.map(item => <button type="button" key={item.instrument_id} onClick={() => {
              setInstrument(item.instrument_id); setResults(null); clearResolution()
            }}>{item.instrument_id}<small>{item.base}/{item.quote}</small></button>)}
            {results.items.length === 0 && <p>No matching instruments.</p>}
            {results.total > 8 && <div className="pager"><button type="button" disabled={resultPage === 0} onClick={() => void find(resultPage - 1)}>Previous</button><button type="button" disabled={(resultPage + 1) * 8 >= results.total} onClick={() => void find(resultPage + 1)}>Next</button></div>}
          </div>}
          <label>Native instrument<input value={instrument} onChange={e => { setInstrument(e.target.value); clearResolution() }} placeholder="BTCUSDT" maxLength={48} required /></label>
        </>}
      <div className="with-button bottom-align">
        <label>Timeframe<select value={timeframe} onChange={e => { setTimeframe(e.target.value); clearResolution() }}>{(capabilities?.supported_intervals || intervals).map(value => <option key={value}>{value}</option>)}</select></label>
        <button type="button" disabled={!enabled.length || (mode === 'alias' ? !chart.trim() : !source || !instrument.trim())} onClick={() => void resolve()}>Resolve market <ArrowRight size={16} /></button>
      </div>
      {resolved && <div className="market-preview"><CheckCircle2 size={19} /><div><strong>{resolved.display_name}</strong><p>Last trade · UTC candle alignment · {resolved.timeframe}</p>
        <label className="check"><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />Confirm this candle source</label></div></div>}
      </fieldset>
      <fieldset disabled={busy}>
      <legend>Trigger rule</legend>
      <div className="form-grid"><label>Condition<select value={condition} onChange={e => setCondition(e.target.value as Condition)} required>
        <option value="">Choose a condition</option>{Object.entries(conditions).map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select></label>
      <label>Target price<input inputMode="decimal" value={target} onChange={e => setTarget(e.target.value)} maxLength={57} placeholder="95000" required /></label></div>
      {target && !validPrice(target) && <small className="field-error">Enter a positive decimal price without commas.</small>}
      <div className="form-grid"><label>Frequency<select value={frequency} onChange={e => setFrequency(e.target.value as Frequency)}>
        <option value="ONCE">Once</option><option value="RECURRING">Recurring</option></select></label>
      <label>Label <small>(optional)</small><input value={label} maxLength={100} onChange={e => setLabel(e.target.value)} placeholder="Market structure level" /></label></div>
      </fieldset>
      {resolved && condition && validPrice(target) && <p className="rule-preview">Notify {frequency === 'ONCE' ? 'once' : 'on each match'} when a {resolved.display_name} {resolved.timeframe} candle {conditions[condition].toLowerCase().replace('crossing up', 'crosses above').replace('crossing down', 'crosses below').replace('close ', 'closes ')} {formatPrice(target)} {resolved.quote} at the confirmed close.</p>}
      <div className="modal-actions"><button type="button" disabled={busy} onClick={close}>Cancel</button><button className="primary" disabled={busy || !resolved || !confirmed || !condition || !validPrice(target)}>{busy ? 'Working…' : 'Save alert'}</button></div>
    </form>
  </Modal>
}
