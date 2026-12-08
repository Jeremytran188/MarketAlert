import { useState, type FormEvent } from 'react'
import { ArrowRight, ShieldCheck } from 'lucide-react'
import { api, errorMessage, type Account } from './api'
import { Brand, Notice } from './ui'

type Mode = 'login' | 'register' | 'request' | 'reset'
const titles: Record<Mode, string> = { login: 'Sign in', register: 'Create your account', request: 'Request a reset', reset: 'Reset your password' }

export function AuthView({ loggedIn }: { loggedIn: (account: Account) => void }) {
  const [mode, setMode] = useState<Mode>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)

  function change(next: Mode) {
    setMode(next); setError(''); setNotice(''); setPassword(''); setCode('')
  }
  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true); setError(''); setNotice('')
    try {
      if (mode === 'login' || mode === 'register') {
        loggedIn(await api<Account>('/auth/' + mode, 'POST', mode === 'login' ? { email, password } : { email, password, invite: code.trim() }))
      } else if (mode === 'request') {
        const response = await api<{ message: string }>('/auth/reset/request', 'POST', { email })
        setNotice(response.message)
      } else {
        await api('/auth/reset/confirm', 'POST', { token: code.trim(), password })
        change('login'); setNotice('Your password was updated. Sign in with your new password.')
      }
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }
  return <main className="auth-shell"><div className="auth-card">
    <Brand />
    <h1>{titles[mode]}</h1>
    <p>{mode === 'login' ? 'Manage your candle-close alerts and Discord delivery.' : mode === 'register' ?
      'Use an invitation from your MarketAlert administrator.' : 'Password recovery is handled by your MarketAlert operator.'}</p>
    {error && <Notice error>{error}</Notice>}{notice && <Notice>{notice}</Notice>}
    <form className="form" onSubmit={submit}>
      {mode !== 'reset' && <label>Email<input autoComplete="email" type="email" value={email} onChange={e => setEmail(e.target.value)} required maxLength={254} /></label>}
      {(mode === 'register' || mode === 'reset') && <label>{mode === 'register' ? 'Invite code' : 'Reset code'}<input value={code} autoComplete="off" onChange={e => setCode(e.target.value)} maxLength={128} required /></label>}
      {mode !== 'request' && <label>Password<input type="password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
        value={password} onChange={e => setPassword(e.target.value)} maxLength={128} minLength={mode === 'login' ? 1 : 12} required /></label>}
      <button className="primary" disabled={busy}>{busy ? 'Working…' : titles[mode]}<ArrowRight size={17} /></button>
    </form>
    <div className="auth-links">{mode === 'login' ? <>
      <button onClick={() => change('register')}>Use an invite</button><button onClick={() => change('request')}>Forgot password?</button>
    </> : <><button onClick={() => change('login')}>Back to sign in</button>{mode === 'request' && <button onClick={() => change('reset')}>I have a reset code</button>}</>}</div>
    <small className="auth-note"><ShieldCheck size={15} /> Invite-only access</small>
  </div></main>
}
