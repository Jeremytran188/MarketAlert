import { useEffect, useRef, type ReactNode } from 'react'
import { AlertCircle, CandlestickChart, X } from 'lucide-react'

export function Brand() {
  return <div className="brand"><span className="brand-mark"><CandlestickChart size={21} strokeWidth={2.2} /></span><span>Market<span className="brand-accent">Alert</span></span></div>
}

export function Badge({ status }: { status: string }) {
  const labels: Record<string, string> = {
    IDLE: 'Standby', ACTIVE: 'Active', LIVE: 'Live', PAUSED: 'Paused', DEGRADED: 'Degraded', OFFLINE: 'Offline',
    TRIGGERED: 'Triggered', INITIALIZING: 'Initializing', SENT: 'Delivered', FAILED: 'Failed', PENDING: 'Queued',
    SENDING: 'Sending', RETRY: 'Retry scheduled', CANCELLED: 'Cancelled', DISABLED: 'Disabled', SUSPENDED: 'Suspended',
  }
  return <span className={'badge ' + status.toLowerCase()}><i />{labels[status] || status}</span>
}

export function Notice({ children, error = false }: { children: ReactNode; error?: boolean }) {
  return <div role={error ? 'alert' : 'status'} className={'notice' + (error ? ' danger' : '')}><AlertCircle size={17} />{children}</div>
}

export function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])
  return <dialog ref={ref} aria-labelledby="modal-title" onCancel={event => { event.preventDefault(); close() }}>
    <div className="modal-head"><h2 id="modal-title">{title}</h2><button type="button" className="icon-button" aria-label="Close dialog" onClick={close}><X size={20} /></button></div>
    {children}
  </dialog>
}

export function Empty({ icon, title, detail, action }: { icon: ReactNode; title: string; detail: string; action?: ReactNode }) {
  return <div className="empty"><div className="empty-icon">{icon}</div><h3>{title}</h3><p>{detail}</p>{action}</div>
}

export function Pager({ page, next, onPage }: { page: number; next: boolean; onPage: (page: number) => void }) {
  if (page === 0 && !next) return null
  return <div className="pager"><button onClick={() => onPage(page - 1)} disabled={page === 0}>Previous</button><span>Page {page + 1}</span><button onClick={() => onPage(page + 1)} disabled={!next}>Next</button></div>
}
