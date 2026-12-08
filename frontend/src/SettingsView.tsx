import { useState, type FormEvent } from 'react'
import { Clock3, KeyRound, Send, Trash2 } from 'lucide-react'
import { api, errorMessage, type Account, type Destination } from './api'
import { formatTime } from './format'
import { Badge, Modal, Notice } from './ui'

export function SettingsView({ account, destination, reload, updated }: {
  account: Account; destination: Destination | null; reload: () => void; updated: (account: Account | null) => void
}) {
  const [url, setUrl] = useState('')
  const [timezone, setTimezone] = useState(account.timezone)
  const [current, setCurrent] = useState('')
  const [replacement, setReplacement] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [deletePassword, setDeletePassword] = useState('')
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [notice, setNotice] = useState('')
  const [failure, setFailure] = useState(false)
  const [busy, setBusy] = useState(false)
  async function run(work: () => Promise<string>) {
    setBusy(true); setNotice(''); setFailure(false)
    try { setNotice(await work()); reload() }
    catch (e) { setFailure(true); setNotice(errorMessage(e)) }
    finally { setBusy(false) }
  }
  function saveDiscord(event: FormEvent) {
    event.preventDefault()
    void run(async () => {
      await api('/settings/discord', 'PUT', { webhook_url: url.trim() }); setUrl('')
      return 'Discord webhook saved.'
    })
  }
  return <>
    {notice && <Notice error={failure}>{notice}</Notice>}
    <div className="settings-grid">
    <section className="panel settings-panel">
      <div className="panel-heading"><span className="section-icon"><Send size={18} /></span><div><h2>Discord delivery</h2><p>Send alerts to a Discord channel you manage.</p></div>{destination?.configured && <Badge status="ACTIVE" />}</div>
      <form className="form" onSubmit={saveDiscord}>
        {destination?.configured && <div className="masked">{destination.masked}</div>}
        <label>{destination?.configured ? 'Replacement webhook URL' : 'Incoming webhook URL'}
          <input type="password" inputMode="url" autoComplete="new-password" value={url} onChange={e => setUrl(e.target.value)} maxLength={300} placeholder="https://discord.com/api/webhooks/…" required />
        </label>
        <small>In Discord, open Edit Channel → Integrations → Webhooks, then copy your incoming webhook URL.</small>
        {destination?.configured && <small>Replacing or removing a webhook cancels queued deliveries to that webhook. You can retry them from History.</small>}
        <div className="button-row">
          <button className="primary" disabled={busy || !url.trim()}>{destination?.configured ? 'Replace webhook' : 'Save webhook'}</button>
          <button type="button" disabled={busy || !destination?.configured} onClick={() => void run(async () => {
            const response = await api<{ status: string; message: string }>('/notifications/test', 'POST')
            if (response.status !== 'SENT') { reload(); throw new Error(response.message) }
            return response.message
          })}><Send size={15} /> Send test</button>
          {destination?.configured && <button type="button" className="danger-text" disabled={busy} onClick={() => void run(async () => {
            if (!window.confirm('Remove your Discord webhook and cancel queued deliveries?')) return ''
            await api('/settings/discord', 'DELETE')
            return 'Discord webhook removed.'
          })}>Remove</button>}
        </div>
        {destination?.last_test_at && <p className="subtext">{destination.last_test_result} · {formatTime(destination.last_test_at, account.timezone)}</p>}
      </form>
    </section>
    <section className="panel settings-panel">
      <div className="panel-heading"><span className="section-icon"><Clock3 size={18} /></span><div><h2>Preferences</h2><p>Choose the timezone used to display candle times.</p></div></div>
      <form className="form" onSubmit={e => {
        e.preventDefault()
        void run(async () => { updated(await api<Account>('/me', 'PATCH', { timezone })); return 'Timezone saved.' })
      }}>
        <label>Timezone<input list="timezone-options" value={timezone} onChange={e => setTimezone(e.target.value)} maxLength={80} required /></label>
        <datalist id="timezone-options">{['Australia/Brisbane', 'Australia/Sydney', 'UTC', 'America/New_York', 'Europe/London', 'Asia/Singapore'].map(value => <option value={value} key={value} />)}</datalist>
        <button className="self-start" disabled={busy || timezone === account.timezone}>Save timezone</button>
        <div className="settings-facts"><span>Active alert quota <strong>{account.max_active_alerts}</strong></span><span>Completed history <strong>{account.history_days} days</strong></span></div>
      </form>
    </section>
    <section className="panel settings-panel">
      <div className="panel-heading"><span className="section-icon"><KeyRound size={18} /></span><div><h2>Change password</h2><p>Other signed-in sessions will be revoked.</p></div></div>
      <form className="form" onSubmit={e => {
        e.preventDefault()
        void run(async () => { await api('/auth/change-password', 'POST', { current_password: current, new_password: replacement });
          setCurrent(''); setReplacement(''); setConfirmation(''); return 'Password changed.' })
      }}>
        <label>Current password<input type="password" value={current} autoComplete="current-password" onChange={e => setCurrent(e.target.value)} maxLength={128} required /></label>
        <label>New password<input type="password" value={replacement} autoComplete="new-password" onChange={e => setReplacement(e.target.value)} minLength={12} maxLength={128} required /></label>
        <label>Confirm new password<input type="password" value={confirmation} autoComplete="new-password" onChange={e => setConfirmation(e.target.value)} minLength={12} maxLength={128} required /></label>
        <button className="self-start" disabled={busy || !current || replacement.length < 12 || replacement !== confirmation}>Change password</button>
      </form>
    </section>
    <section className="panel settings-panel">
      <div className="panel-heading"><span className="section-icon"><Trash2 size={18} /></span><div><h2>Account data</h2><p>Manage your account and private alert data.</p></div></div>
      <p className="subtext">Removing your account stops monitoring and deletes alerts, history, sessions and the saved webhook from the active database. Existing encrypted backups expire on the operator’s retention schedule.</p>
      <button className="danger-text" onClick={() => { setConfirmDelete(true); setNotice('') }}>Delete account</button>
    </section>
    </div>
    {confirmDelete && <Modal title="Delete account" close={() => { if (!busy) { setConfirmDelete(false); setDeletePassword('') } }}>
      <form className="form modal-body" onSubmit={e => { e.preventDefault(); void run(async () => {
        await api('/me', 'DELETE', { password: deletePassword }); updated(null); return ''
      }) }}>
        {failure && notice && <Notice error>{notice}</Notice>}
        <p>This permanently removes your account, saved alerts and Discord configuration.</p>
        <label>Current password<input type="password" autoComplete="current-password" value={deletePassword} onChange={e => setDeletePassword(e.target.value)} maxLength={128} required /></label>
        <div className="modal-actions"><button type="button" onClick={() => { setConfirmDelete(false); setDeletePassword('') }} disabled={busy}>Cancel</button>
          <button className="danger-button" disabled={busy}>Delete account</button></div>
      </form>
    </Modal>}
  </>
}
