import { useEffect, useState, type FormEvent } from 'react'
import { api, errorMessage, type Account, type AdminHealth, type AdminUser } from './api'
import { formatTime, marketKind, venue } from './format'
import { Badge, Notice, Pager } from './ui'

export function AdminView({ account }: { account: Account }) {
  const [health, setHealth] = useState<AdminHealth | null>(null)
  const [users, setUsers] = useState<AdminUser[]>([])
  const [invite, setInvite] = useState<{ invite: string; expires_at: string } | null>(null)
  const [hours, setHours] = useState(24)
  const [page, setPage] = useState(0)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const [busy, setBusy] = useState(false)
  const [version, refresh] = useState(0)
  useEffect(() => {
    let active = true
    async function tick() {
      try {
        const [data, list] = await Promise.all([api<AdminHealth>('/admin/health'), api<AdminUser[]>('/admin/users?offset=' + page * 100)])
        if (active) { setHealth(data); setUsers(list) }
      } catch (e) { if (active) setError(errorMessage(e)) }
    }
    void tick()
    const interval = window.setInterval(() => { if (!document.hidden) void tick() }, 5000)
    return () => { active = false; window.clearInterval(interval) }
  }, [page, version])

  async function generate(event: FormEvent) {
    event.preventDefault(); setError(''); setBusy(true); setCopied(false)
    try { setInvite(await api('/admin/invites', 'POST', { hours })) }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }
  async function changeStatus(user: AdminUser) {
    const activate = user.status === 'SUSPENDED'
    if (!window.confirm(activate ? 'Reactivate this account?' : 'Suspend this account and pause its alerts?')) return
    setBusy(true); setError('')
    try { await api('/admin/users/' + user.id, 'PATCH', { status: activate ? 'ACTIVE' : 'SUSPENDED' }); refresh(v => v + 1) }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  return <>
    {error && <Notice error>{error}</Notice>}
    <div className="settings-grid">
      <section className="panel settings-panel"><div className="panel-heading"><div><h2>Worker health</h2><p>Last heartbeat {formatTime(health?.worker_heartbeat, account.timezone)}</p></div>{health && <Badge status={health.worker_online ? 'LIVE' : 'OFFLINE'} />}</div>
        <div className="settings-facts"><span>Active accounts <strong>{health?.active_accounts ?? '—'}</strong></span>
        <span>Active streams <strong>{health ? health.active_streams + ' / ' + health.max_streams : '—'}</strong></span>
        <span>Oldest pending <strong>{formatTime(health?.oldest_pending_at, account.timezone)}</strong></span></div>
        <div className="button-row">{Object.entries(health?.outbox || {}).map(([key, count]) => <span key={key}><Badge status={key} /> {count}</span>)}</div>
      </section>
      <section className="panel settings-panel"><h2>Invite a user</h2><p className="subtext">Share the one-use invite code directly with the intended recipient.</p>
        <form className="form" onSubmit={generate}><div className="with-button bottom-align"><label>Expires in hours<input type="number" min={1} max={168} value={hours} onChange={e => setHours(Number(e.target.value))} required /></label>
        <button className="primary" disabled={busy}>Generate invite</button></div></form>
        {invite && <div className="form invite"><label>Invite code<input readOnly value={invite.invite} /></label><button onClick={() => {
          void navigator.clipboard.writeText(invite.invite).then(() => setCopied(true)).catch(() => setError('Select and copy the invite code.'))
        }}>{copied ? 'Copied' : 'Copy'}</button><small>Expires {formatTime(invite.expires_at, account.timezone)}</small></div>}
      </section>
    </div>
    <section className="panel"><div className="section-head"><div><h2>Active streams</h2><p>Shared provider feed health and recovery.</p></div></div>
      <div className="table-wrap"><table><thead><tr><th>Instrument</th><th>Market</th><th>Timeframe</th><th>Status</th><th>Last close</th><th>Reconnects</th></tr></thead>
        <tbody>{(health?.streams || []).map(stream => <tr key={stream.provider + stream.market_type + stream.instrument_id + stream.timeframe}>
          <td>{stream.instrument_id}</td><td>{venue(stream.provider)} · {marketKind(stream.market_type)}</td><td>{stream.timeframe}</td>
          <td><Badge status={stream.status} />{stream.detail && <small>{stream.detail}</small>}</td><td>{formatTime(stream.last_closed_at, account.timezone)}</td><td>{stream.reconnects}</td>
        </tr>)}</tbody></table></div>
      {health && !health.streams.length && <p className="table-note">There are no active streams.</p>}
    </section>
    <section className="panel"><div className="section-head"><div><h2>Accounts</h2><p>Manage access to this installation.</p></div></div>
      <div className="table-wrap"><table><thead><tr><th>Email</th><th>Role</th><th>Status</th><th>Action</th></tr></thead>
        <tbody>{users.map(user => <tr key={user.id}><td>{user.email}</td><td>{user.role === 'ADMIN' ? 'Administrator' : 'User'}</td><td><Badge status={user.status} /></td>
          <td>{user.role === 'USER' && <button disabled={busy} onClick={() => void changeStatus(user)}>{user.status === 'SUSPENDED' ? 'Reactivate' : 'Suspend'}</button>}</td></tr>)}</tbody></table></div>
      <Pager page={page} next={users.length === 100} onPage={setPage} />
    </section>
  </>
}
