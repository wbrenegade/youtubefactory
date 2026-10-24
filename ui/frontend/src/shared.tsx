import { useEffect, useState, createContext, useContext, type ReactNode } from 'react'
import {
  Boxes, CalendarClock, Check, CheckCircle2, CircleHelp, ExternalLink, Film, LoaderCircle, RefreshCw, ShieldCheck, Upload, X, Youtube,
} from 'lucide-react'

// Shared UI primitives and the existing Phase 12 publishing review (moved unchanged from App.tsx so the Phase 14 creator
// pages reuse the same publisher UI instead of a second one).
export type AnyRecord = Record<string, any>
export type Toast = { id: number; title: string; message?: string; type: 'success' | 'error' | 'info' }

export const NewIdeaContext = createContext<() => void>(() => undefined)
export const ToastContext = createContext<(toast: Omit<Toast, 'id'>) => void>(() => undefined)

export const API = ''
export async function getJson(path: string) {
  const res = await fetch(`${API}${path}`)
  const body = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`)
  return body
}
export async function postJson(path: string, body: AnyRecord = {}) {
  const res = await fetch(`${API}${path}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`)
  window.dispatchEvent(new Event('factory-refresh'))
  return data
}

export function useApi<T = AnyRecord>(path: string) {
  const [data, setData] = useState<T | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const refresh = async () => {
    if (!path) return
    setLoading((v) => data === null ? true : v)
    try { setData(await getJson(path)); setError('') } catch (e) { setError((e as Error).message) } finally { setLoading(false) }
  }
  useEffect(() => {
    void refresh()
    const handler = () => void refresh()
    window.addEventListener('factory-refresh', handler)
    return () => window.removeEventListener('factory-refresh', handler)
  }, [path])
  return { data, loading, error, refresh }
}

export function useToast() { return useContext(ToastContext) }
export function money(value?: number | null) { return `$${Number(value || 0).toFixed(2)}` }
export function formatDuration(seconds?: number | null) {
  if (!seconds || !Number.isFinite(Number(seconds))) return '—'
  const m = Math.floor(Number(seconds) / 60), s = Math.round(Number(seconds) % 60)
  return `${m}:${String(s).padStart(2, '0')}`
}
export function dateLabel(value?: string | null) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.valueOf())) return value
  return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
}
export function timeAgo(value?: string | null) {
  if (!value) return 'Recently'
  const delta = Date.now() - new Date(value).getTime()
  if (!Number.isFinite(delta)) return dateLabel(value)
  const minutes = Math.max(0, Math.floor(delta / 60000))
  if (minutes < 1) return 'Just now'
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ago`
  return `${Math.floor(hours / 24)}d ago`
}
export function statusKey(value: string) { return (value || 'queued').toLowerCase().replaceAll('_', '-') }

export function StatusBadge({ status, label }: { status: string; label?: string }) {
  const known: Record<string, string> = {
    queued: 'Queued', running: 'In Progress', paused: 'Paused', blocked: 'Blocked', failed: 'Needs Attention',
    waiting_for_script_review: 'Script Review', waiting_for_video_review: 'Needs Review', completed: 'Completed',
    pending: 'Pending', approved: 'Approved', rejected: 'Rejected', not_required: 'No Review Needed',
  }
  const key = statusKey(status)
  return <span className={`status-badge status-${key}`}><i />{label || known[status] || status?.replaceAll('_', ' ')}</span>
}

export function PageTitle({ eyebrow, title, description, action }: { eyebrow?: string; title: string; description?: string; action?: ReactNode }) {
  return <div className="page-title-row"><div>{eyebrow && <div className="eyebrow">{eyebrow}</div>}<h1>{title}</h1>{description && <p>{description}</p>}</div>{action && <div className="page-title-action">{action}</div>}</div>
}
export function SectionTitle({ title, note, action }: { title: string; note?: string; action?: ReactNode }) {
  return <div className="section-title"><div><h2>{title}</h2>{note && <span>{note}</span>}</div>{action}</div>
}
export function Button({ children, variant = 'secondary', size = '', className = '', disabled = false, onClick, type = 'button', form }: { children: ReactNode; variant?: string; size?: string; className?: string; disabled?: boolean; onClick?: () => void; type?: 'button' | 'submit'; form?: string }) {
  return <button type={type} form={form} className={`button ${variant} ${size} ${className}`} disabled={disabled} onClick={onClick}>{children}</button>
}
export function IconBox({ children, tone = 'muted' }: { children: ReactNode; tone?: string }) { return <div className={`icon-box ${tone}`}>{children}</div> }
export function Empty({ title, note, icon = <Boxes size={22} /> }: { title: string; note?: string; icon?: ReactNode }) {
  return <div className="empty-state"><IconBox>{icon}</IconBox><b>{title}</b>{note && <p>{note}</p>}</div>
}
export function Loading({ label = 'Loading' }: { label?: string }) { return <div className="loading"><LoaderCircle className="spin" size={18} />{label}…</div> }
export function ErrorBox({ message, retry }: { message: string; retry?: () => void }) {
  return <div className="error-box"><CircleHelp size={18} /><span>{message}</span>{retry && <Button size="small" onClick={retry}>Try again</Button>}</div>
}
export function Card({ children, className = '' }: { children: ReactNode; className?: string }) { return <section className={`panel ${className}`}>{children}</section> }
export function ProgressBar({ value }: { value: number }) { return <div className="progress-track"><span style={{ width: `${Math.min(100, Math.max(0, value))}%` }} /></div> }

export function Modal({ title, description, children, footer, onClose, width = 'normal' }: { title: string; description?: string; children: ReactNode; footer?: ReactNode; onClose: () => void; width?: string }) {
  useEffect(() => { const f = (e: KeyboardEvent) => e.key === 'Escape' && onClose(); window.addEventListener('keydown', f); return () => window.removeEventListener('keydown', f) }, [onClose])
  return <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}><div className={`modal ${width}`} role="dialog" aria-modal="true">
    <div className="modal-head"><div><h2>{title}</h2>{description && <p>{description}</p>}</div><button className="icon-button" onClick={onClose} aria-label="Close"><X size={19} /></button></div>
    <div className="modal-content">{children}</div>{footer && <div className="modal-footer">{footer}</div>}
  </div></div>
}

export function PublishTab({ slug, project }: { slug: string; project: AnyRecord }) {
  const path = `/api/projects/${slug}/publish/preview`
  const { data, loading, error, refresh } = useApi<AnyRecord>(path)
  const toast = useToast()
  const localTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  const [preview, setPreview] = useState<AnyRecord | null>(null)
  const [initialized, setInitialized] = useState(false)
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [visibility, setVisibility] = useState('private')
  const [scheduledLocal, setScheduledLocal] = useState('')
  const [when, setWhen] = useState<'now' | 'schedule'>('now')
  useEffect(() => { if (scheduledLocal) setWhen('schedule') }, [scheduledLocal])
  const [timezone, setTimezone] = useState(localTimezone)
  const [busy, setBusy] = useState(false)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [reconcileOpen, setReconcileOpen] = useState(false)
  const [reconcileOutcome, setReconcileOutcome] = useState('not_uploaded')
  const [reconcileVideoId, setReconcileVideoId] = useState('')
  const [formError, setFormError] = useState('')
  const current: AnyRecord = { ...(data || {}), ...(preview || {}), attempt: data?.attempt || preview?.attempt }
  const attempt = current.attempt || {}
  const activeAttempt = ['preparing', 'uploading'].includes(attempt.status)

  useEffect(() => {
    if (data && !initialized) {
      setTitle(data.metadata?.title || project.title || '')
      setDescription(data.metadata?.description || '')
      setVisibility(data.metadata?.visibility || 'private')
      setScheduledLocal(data.metadata?.scheduledLocal || '')
      setTimezone(data.metadata?.timezone || localTimezone)
      setInitialized(true)
    }
  }, [data, initialized, localTimezone, project.title])

  useEffect(() => {
    if (!activeAttempt) return
    const timer = window.setInterval(() => window.dispatchEvent(new Event('factory-refresh')), 1800)
    return () => window.clearInterval(timer)
  }, [activeAttempt])

  const draftBody = () => ({ title, description, visibility, scheduledLocal, timezone })
  const savePreview = async () => {
    setBusy(true)
    setFormError('')
    try {
      const result = await postJson(path, draftBody())
      setPreview(result)
      return result
    } catch (e) {
      const message = (e as Error).message
      setFormError(message)
      toast({ type: 'error', title: 'Metadata preview could not be saved', message })
      return null
    } finally { setBusy(false) }
  }
  const openFinalConfirmation = async () => {
    const result = await savePreview()
    if (result?.eligible) setConfirmOpen(true)
  }
  const upload = async () => {
    setBusy(true)
    try {
      await postJson(`/api/projects/${slug}/publish`, { ...draftBody(), confirmed: true, channelId: current.channel?.id })
      setConfirmOpen(false)
      toast({ type: 'success', title: 'Upload job started', message: 'Progress will remain visible after a page refresh.' })
      window.dispatchEvent(new Event('factory-refresh'))
    } catch (e) {
      const message = (e as Error).message
      setFormError(message)
      toast({ type: 'error', title: 'Upload could not start', message })
      void refresh()
    } finally { setBusy(false) }
  }
  const reconcile = async () => {
    setBusy(true)
    try {
      await postJson(`/api/projects/${slug}/publish/reconcile`, {
        outcome: reconcileOutcome, confirmed: true, videoId: reconcileVideoId, channelId: attempt.channelId,
      })
      setReconcileOpen(false)
      toast({ type: 'success', title: reconcileOutcome === 'uploaded' ? 'Upload recorded' : 'Retry is available', message: 'The previous attempt was reconciled.' })
      setPreview(null)
      void refresh()
    } catch (e) {
      toast({ type: 'error', title: 'Reconciliation could not be saved', message: (e as Error).message })
    } finally { setBusy(false) }
  }
  if (loading && !data) return <Loading label="Checking publishing eligibility" />
  if (error) return <ErrorBox message={error} retry={refresh} />
  const visibilityLabel = scheduledLocal ? 'Scheduled public release' : visibility[0]?.toUpperCase() + visibility.slice(1)
  const canStart = Boolean(current.eligible && !project.published && !activeAttempt && !busy && !formError)

  return <div className="publish-layout">
    <div className="publish-main">
      <Card className="publish-preview-card">
        <div className="publish-preview-heading"><div><span className="eyebrow">YOUTUBE UPLOAD PREVIEW</span><h2>Review before upload</h2><p>Metadata is saved separately from the accepted render. The original video and project metadata stay unchanged.</p></div><StatusBadge status={current.eligible ? 'approved' : 'blocked'} label={current.eligible ? 'Eligible' : 'Blocked'} /></div>
        <div className="publish-video-preview">{current.thumbnailUrl ? <img src={current.thumbnailUrl} alt="Upload thumbnail" /> : <div className="publish-no-thumbnail"><Film size={25} /><span>No thumbnail available</span></div>}<div className="publish-video-info"><b>{title || project.title}</b><span>{formatDuration(current.durationSeconds)} <i>·</i> {current.sizeBytes ? `${(current.sizeBytes / (1024 * 1024)).toFixed(1)} MB` : 'File size unavailable'}</span><span className="publish-qc"><CheckCircle2 size={14} /> QC {current.qcPassed ? 'passed' : 'not passed'}</span></div></div>
        <div className="publish-fields">
          <label>Video title<input maxLength={100} value={title} onChange={(e) => setTitle(e.target.value)} /></label>
          <label>Description<textarea rows={9} maxLength={5000} value={description} onChange={(e) => setDescription(e.target.value)} /></label>
          <div className="publish-field-row"><label>Visibility<select value={visibility} disabled={Boolean(scheduledLocal)} onChange={(e) => setVisibility(e.target.value)}><option value="private">Private</option><option value="unlisted">Unlisted</option><option value="public">Public</option></select></label><label>Category<input readOnly value={current.categoryId || 'Profile does not provide a category'} /></label></div>
          <div className="publish-when"><span>Publish</span><div className="filter-pills"><button type="button" className={when === 'now' ? 'selected' : ''} onClick={() => { setWhen('now'); setScheduledLocal('') }}>Now</button><button type="button" className={when === 'schedule' ? 'selected' : ''} onClick={() => { setWhen('schedule'); setVisibility('public') }}>Schedule</button></div></div>
          {when === 'schedule' && <div className="publish-field-row schedule-row"><label>Date and time<input type="datetime-local" value={scheduledLocal} onChange={(e) => { setScheduledLocal(e.target.value); if (e.target.value) setVisibility('public') }} /></label><label>Timezone<input value={timezone} onChange={(e) => setTimezone(e.target.value)} placeholder="America/Los_Angeles" /></label></div>}
          {scheduledLocal && <div className="form-hint"><CalendarClock size={15} /> YouTube uploads scheduled through the existing factory uploader remain private until the selected time, then become public.</div>}
          <div className="publish-tags"><span>Existing tags</span>{current.tags?.length ? <div className="tag-list">{current.tags.map((tag: string) => <span key={tag}>{tag}</span>)}</div> : <small>No tags are configured for this project.</small>}</div>
        </div>
        {current.draftError && <div className="publish-warning"><CircleHelp size={16} /><span>Saved schedule needs review: {current.draftError}</span></div>}
        {formError && <div className="error-box"><CircleHelp size={16} /><span>{formError}</span></div>}
        <div className="publish-footer"><span><ShieldCheck size={15} /> Only the final confirmation starts an upload.</span><Button onClick={() => void savePreview()} disabled={busy}>{busy ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />} Save Preview</Button></div>
      </Card>
      {!!current.qcWarnings?.length && <Card><SectionTitle title="Preflight warnings" note="Existing render review warnings" />{current.qcWarnings.map((warning: string, i: number) => <div className="warning-row" key={i}><CircleHelp size={15} /><span>{warning}</span></div>)}</Card>}
    </div>
    <div className="publish-side">
      <Card className="publish-channel-card"><SectionTitle title="Confirm channel" note="Resolved from the project's publishing profile" /><div className="publish-channel-identity"><span className="channel-avatar"><Youtube size={22} /></span><div><b>{current.channel?.title || 'No channel configured'}</b><small>{current.channel?.profile || current.domainLabel} profile</small><code>{current.channel?.id || 'Channel ID unavailable'}</code></div></div><div className="publish-check-list"><div><span>Project domain</span><b>{current.domainLabel}</b></div><div><span>Production readiness</span><b className={current.channel?.productionReady ? 'text-green' : 'text-amber'}>{current.channel?.productionReady ? 'Ready' : 'Blocked'}</b></div><div><span>Render acceptance</span><b className={project.accepted ? 'text-green' : 'text-amber'}>{project.accepted ? 'Accepted' : 'Not accepted'}</b></div><div><span>Quality checks</span><b className={current.qcPassed ? 'text-green' : 'text-amber'}>{current.qcPassed ? 'Passed' : 'Not passed'}</b></div><div><span>Visibility</span><b>{visibilityLabel}</b></div></div></Card>
      <Card className={current.eligible ? 'publish-eligibility' : 'publish-eligibility blocked'}><SectionTitle title={current.eligible ? 'Factory preflight passed' : 'Publishing blocked'} note="Existing factory profile and render safeguards" />{current.eligible ? <div className="clear-state"><CheckCircle2 size={17} /> This accepted render is eligible for the configured channel.</div> : <ul className="publish-blockers">{(current.blockers || []).map((reason: string, i: number) => <li key={`${i}-${reason}`}>{reason}</li>)}</ul>}
        {attempt.status === 'failed' && attempt.retryAllowed && <div className="form-hint"><RefreshCw size={15} /> The prior job stopped before sending the video. Review its details, then retry if ready.</div>}
        {['unknown', 'reconciliation_required'].includes(attempt.status) && <div className="publish-warning"><CircleHelp size={16} /><span>{attempt.message || 'The prior upload result is uncertain.'}<br />Do not retry until the uploader has stopped and you have checked the channel.</span><Button size="small" onClick={() => { setReconcileOutcome(attempt.videoId ? 'uploaded' : 'not_uploaded'); setReconcileVideoId(attempt.videoId || ''); setReconcileOpen(true) }}>Reconcile attempt</Button></div>}
        {attempt.watchUrl && <a className="button secondary publish-view-link" href={attempt.watchUrl} target="_blank" rel="noreferrer"><ExternalLink size={14} /> View on YouTube</a>}
        {current.eligible && !project.published && <Button className="publish-continue" variant="primary" disabled={!canStart} onClick={() => void openFinalConfirmation()}><Upload size={15} /> Continue to final confirmation</Button>}
      </Card>
      {attempt.status && <Card><SectionTitle title="Latest upload attempt" note={attempt.startedAt ? dateLabel(attempt.startedAt) : undefined} /><div className="publish-attempt-state"><StatusBadge status={attempt.status === 'completed' ? 'completed' : attempt.status === 'uploading' || attempt.status === 'preparing' ? 'running' : attempt.status === 'failed' ? 'failed' : 'paused'} label={attempt.status.replaceAll('_', ' ')} /><p>{attempt.message || 'The background upload job is active. Use View Details in the job banner for technical output.'}</p>{attempt.jobId && <small>Job ID <code>{attempt.jobId}</code></small>}</div></Card>}
    </div>
    {confirmOpen && <Modal title="Confirm YouTube upload" description="This is the final step. The existing factory uploader will verify the authenticated channel before sending the video." onClose={() => setConfirmOpen(false)} footer={<><Button disabled={busy} onClick={() => setConfirmOpen(false)}>Go back</Button><Button variant="primary" disabled={busy || !current.channel?.id} onClick={() => void upload()}>{busy ? <LoaderCircle className="spin" size={15} /> : <Upload size={15} />} POST TO YOUTUBE</Button></>}>
      <div className="publish-confirm-summary"><div><span>Channel</span><b>{current.channel?.title}</b><code>{current.channel?.id}</code></div><div><span>Video</span><b>{title}</b></div><div><span>Visibility</span><b>{scheduledLocal ? `Scheduled · public at ${scheduledLocal} ${timezone}` : visibilityLabel}</b></div></div>
      <p className="publish-confirm-note">No upload starts until you press <b>POST TO YOUTUBE</b>. This action cannot be undone from the control center.</p>
    </Modal>}
    {reconcileOpen && <Modal title="Reconcile interrupted upload" description="The previous uploader process must be stopped. Check the configured channel before choosing an outcome." onClose={() => setReconcileOpen(false)} footer={<><Button disabled={busy} onClick={() => setReconcileOpen(false)}>Cancel</Button><Button variant="primary" disabled={busy || (reconcileOutcome === 'uploaded' && !reconcileVideoId.trim())} onClick={() => void reconcile()}>{busy ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />} Save reconciliation</Button></>}>
      <div className="form-stack"><label>What did you verify?<select value={reconcileOutcome} onChange={(e) => setReconcileOutcome(e.target.value)}><option value="not_uploaded">No video was created; allow a retry</option><option value="uploaded">A video was created; record it</option></select></label>{reconcileOutcome === 'uploaded' && <label>YouTube video ID<input value={reconcileVideoId} onChange={(e) => setReconcileVideoId(e.target.value)} placeholder="Video ID from YouTube" /></label>}<div className="form-hint"><ShieldCheck size={15} /> A retry unlocks only after the previous process has stopped and you confirm that no video was created.</div></div>
    </Modal>}
  </div>
}
