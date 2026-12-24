import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent as ReactKeyboardEvent, type ReactNode, type RefObject, type SyntheticEvent } from 'react'
import { Link, NavLink, Route, Routes, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { Activity, Archive, ArchiveRestore, BarChart3, Bell, CalendarClock, Camera, Check, CheckSquare, ChevronRight, Clapperboard, Copy, CreditCard, Download, Film, Folder, FolderPlus, ImagePlus, Layers, Lightbulb, LifeBuoy, LoaderCircle, LogOut, Menu, Mic, MoreHorizontal, Play, RefreshCw, RotateCcw, Settings, ShieldCheck, Shuffle, Smile, Sparkles, Trash2, UserRound, Wand2, X, Youtube } from 'lucide-react'
import { api, requestId, type AnyRecord, ApiError } from './api'
import { Brand, PlanCards, useConfig } from './root'

function useData<T = AnyRecord>(path: string, pollMs = 0) {
  const [data, setData] = useState<T | null>(null), [error, setError] = useState('')
  const load = useCallback(async () => { if (!path) return; try { setData(await api<T>(path)); setError('') } catch (e) { setError((e as Error).message) } }, [path])
  useEffect(() => { void load(); if (!pollMs) return; const t = window.setInterval(load, pollMs); return () => window.clearInterval(t) }, [load, pollMs])
  return { data, error, reload: load }
}

/** false in download-only mode: no YouTube sign-in; customers download the video and upload it in YouTube Studio. */
const useYouTubeConnect = () => useConfig()?.flags?.youtube_connect !== false

const DOMAINS: [string, string][] = [['general_education', 'General education'], ['automotive', 'Automotive'], ['technology', 'Technology'], ['science', 'Science'],
  ['history', 'History'], ['home_repair', 'Home repair'], ['personal_finance', 'Personal finance'], ['gaming', 'Gaming'], ['entertainment', 'Entertainment'], ['real_events', 'Real events and true crime']]
const DOMAIN_LABEL: Record<string, string> = Object.fromEntries(DOMAINS)

// ---------------------------------------------------------------- small shared pieces
function PageHead({ title, sub, children }: { title: ReactNode; sub?: ReactNode; children?: ReactNode }) {
  return <div className="page-head"><div><h1>{title}</h1>{sub && <p>{sub}</p>}</div>{children && <div className="page-head-actions">{children}</div>}</div>
}

function Empty({ icon, title, children }: { icon: ReactNode; title: string; children?: ReactNode }) {
  return <div className="empty"><span className="empty-icon">{icon}</span><b>{title}</b>{children}</div>
}

function Loading({ error }: { error?: string }) {
  return error ? <div className="error-box" role="alert">{error}</div> : <div className="saas-loading"><LoaderCircle className="spin" size={18} /> Loading…</div>
}

/** One place that turns a video's state into words and a tone. */
function videoStatus(v: AnyRecord): [string, string] {
  if (v.status === 'ready') return v.accepted ? ['Approved', 'ok'] : ['Ready to review', 'warn']
  const m: Record<string, [string, string]> = { generating: ['Being made', 'live'], in_production: ['Being made', 'live'], approved: ['Approved', 'ok'], publishing: ['Uploading', 'info'],
    published: ['Posted', 'ok'], publish_unknown: ['Upload uncertain', 'bad'], needs_attention: ['Needs attention', 'warn'], failed: ['Failed', 'bad'] }
  return m[v.status] || [v.status, '']
}
function StatusPill({ video }: { video: AnyRecord }) { const [l, t] = videoStatus(video); return <span className={`pill ${t}`}>{l}</span> }
const needsReview = (v: AnyRecord) => v.status === 'ready' && !v.accepted
const fmtDuration = (s?: number | null) => (s ? `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')}` : '')

type Selection = { on: boolean; picked: Set<string>; start: () => void; stop: () => void; toggle: (id: string) => void; setAll: (ids: string[]) => void; has: (id: string) => boolean }

/** Select mode for one list of videos: checkboxes appear, then archive or delete the picked ones together. */
function useSelection(visible: string[]): Selection {
  const [on, setOn] = useState(false), [picked, setPicked] = useState<Set<string>>(new Set())
  const key = visible.join(',')
  useEffect(() => { setPicked((p) => { const keep = new Set([...p].filter((id) => visible.includes(id))); return keep.size === p.size ? p : keep }) }, [key])
  return {
    on, picked,
    start: () => { setOn(true); setPicked(new Set()) },
    stop: () => { setOn(false); setPicked(new Set()) },
    toggle: (id) => setPicked((p) => { const n = new Set(p); if (n.has(id)) n.delete(id); else n.add(id); return n }),
    setAll: (ids) => setPicked(new Set(ids)),
    has: (id) => picked.has(id),
  }
}

function SelectButton({ sel, disabled }: { sel: Selection; disabled?: boolean }) {
  return sel.on ? <button type="button" className="button small ghost" onClick={sel.stop}>Done</button>
    : <button type="button" className="button small ghost" disabled={disabled} onClick={sel.start}><CheckSquare size={14} /> Select</button>
}

function PickBox({ checked, onToggle, label }: { checked: boolean; onToggle: () => void; label: string }) {
  return <input type="checkbox" className="pick-box" checked={checked} aria-label={`Select ${label}`} onClick={(e) => e.stopPropagation()} onChange={onToggle} />
}

/** The bar shown while selecting: how many are picked, select all, and the Archive / Delete buttons. */
function BulkBar({ sel, items, onDone }: { sel: Selection; items: AnyRecord[]; onDone: () => void }) {
  const [busy, setBusy] = useState(''), [msg, setMsg] = useState('')
  if (!sel.on) return null
  const chosen = items.filter((v) => sel.has(v.id))
  const n = chosen.length
  const allArchived = n > 0 && chosen.every((v) => v.archived)
  const go = async (action: 'archive' | 'unarchive' | 'delete') => {
    if (action === 'delete') {
      const queued = chosen.some((v) => ['generating', 'in_production'].includes(v.status))
      if (!window.confirm(`Delete ${n} video${n === 1 ? '' : 's'} and their files for good? This can’t be undone.${queued ? ' Videos still waiting in the queue are canceled and their credits come back.' : ''} Posted videos stay on YouTube.`)) return
    }
    setBusy(action); setMsg('')
    try {
      const r = await api<AnyRecord>('/api/videos/bulk', { body: { ids: chosen.map((v) => v.id), action } })
      const failed: AnyRecord[] = r.failed || []
      const verb = action === 'delete' ? 'Deleted' : action === 'archive' ? 'Archived' : 'Unarchived'
      if (failed.length) {
        const names = failed.map((f) => items.find((v) => v.id === f.id)?.title || 'A video')
        setMsg(`${verb} ${r.done.length}. Not changed: ${names.join(', ')} (${failed[0].message})`)
        sel.setAll(failed.map((f) => f.id))
      } else { sel.stop() }
      onDone()
    } catch (e) { setMsg((e as Error).message) } finally { setBusy('') }
  }
  return <div className="bulk-bar" role="toolbar" aria-label="Selected videos">
    <span className="bulk-count">{n ? `${n} selected` : 'Tick the videos you want'}</span>
    {items.length > 0 && (n < items.length ? <button type="button" className="text-link" onClick={() => sel.setAll(items.map((v) => v.id))}>Select all</button>
      : <button type="button" className="text-link" onClick={() => sel.setAll([])}>Clear</button>)}
    <span className="bulk-actions">
      <button type="button" className="button small" disabled={!n || !!busy} onClick={() => void go(allArchived ? 'unarchive' : 'archive')}>{busy === 'archive' || busy === 'unarchive' ? <LoaderCircle size={14} className="spin" /> : allArchived ? <ArchiveRestore size={14} /> : <Archive size={14} />} {allArchived ? 'Unarchive' : 'Archive'}</button>
      <button type="button" className="button small danger-quiet" disabled={!n || !!busy} onClick={() => void go('delete')}>{busy === 'delete' ? <LoaderCircle size={14} className="spin" /> : <Trash2 size={14} />} Delete</button>
    </span>
    {msg && <p className="bulk-msg" role="status">{msg}</p>}</div>
}

/** Archive, move to a folder, or delete one video. Used on video tiles, Studio rows, queued jobs and the video page. */
function VideoActions({ video, onChange, onDeleted, align = 'right' }: { video: AnyRecord; onChange: () => void; onDeleted?: () => void; align?: 'left' | 'right' }) {
  const [open, setOpen] = useState(false), [busy, setBusy] = useState(false), [err, setErr] = useState(''), [name, setName] = useState(''), [folders, setFolders] = useState<string[]>([])
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    setErr(''); setName('')
    api<string[]>('/api/video-folders').then(setFolders).catch(() => setFolders([]))
    const away = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false) }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); setOpen(false) } }
    document.addEventListener('mousedown', away); window.addEventListener('keydown', esc, true)
    return () => { document.removeEventListener('mousedown', away); window.removeEventListener('keydown', esc, true) }
  }, [open])
  const run = async (fn: () => Promise<unknown>, after?: () => void) => {
    setBusy(true); setErr('')
    try { await fn(); setOpen(false); (after || onChange)() } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const patch = (body: AnyRecord) => run(() => api(`/api/videos/${video.id}`, { method: 'PATCH', body }))
  const del = () => {
    const s = video.status
    const q = s === 'generating' || s === 'in_production' ? `Delete “${video.title}”? If it is still waiting in the queue it is canceled and its credit comes back.`
      : s === 'needs_attention' || s === 'failed' ? `Delete “${video.title}”? Its credit was already returned.`
      : s === 'published' ? `Delete “${video.title}” from FaceFree? It stays on YouTube; only the copy here and its files are removed.`
      : `Delete “${video.title}” and its files for good? This can’t be undone.`
    if (!window.confirm(q)) return
    void run(() => api(`/api/videos/${video.id}`, { method: 'DELETE' }), () => { onChange(); onDeleted?.() })
  }
  const newFolder = (e: FormEvent) => { e.preventDefault(); if (name.trim()) void patch({ folder: name.trim() }) }
  return <div className="video-actions" ref={ref} onClick={(e) => e.stopPropagation()}>
    <button type="button" className="icon-button va-trigger" aria-haspopup="menu" aria-expanded={open} aria-label={`More actions for ${video.title}`} title="Archive, folder, delete" onClick={(e) => { e.preventDefault(); setOpen(!open) }}><MoreHorizontal size={18} /></button>
    {open && <div className={`va-menu ${align}`} role="menu" aria-label="Video actions">
      <div className="va-label">Move to folder</div>
      {folders.map((f) => <button type="button" role="menuitemradio" aria-checked={video.folder === f} key={f} disabled={busy} onClick={() => void patch({ folder: f })}><Folder size={15} /><span>{f}</span>{video.folder === f && <Check size={15} className="va-check" />}</button>)}
      {video.folder && <button type="button" role="menuitem" disabled={busy} onClick={() => void patch({ folder: null })}><X size={15} /><span>Remove from “{video.folder}”</span></button>}
      <form className="va-new" onSubmit={newFolder}><FolderPlus size={15} /><input value={name} maxLength={60} placeholder="New folder" aria-label="New folder name" onChange={(e) => setName(e.target.value)} /><button type="submit" className="button small" disabled={busy || !name.trim()}>Add</button></form>
      <div className="va-sep" />
      {video.archived ? <button type="button" role="menuitem" disabled={busy} onClick={() => void patch({ archived: false })}><ArchiveRestore size={15} /><span>Unarchive</span></button>
        : <button type="button" role="menuitem" disabled={busy} onClick={() => void patch({ archived: true })}><Archive size={15} /><span>Archive</span></button>}
      <button type="button" role="menuitem" className="va-danger" disabled={busy} onClick={del}><Trash2 size={15} /><span>Delete</span></button>
      {err && <p className="va-err" role="alert">{err}</p>}
    </div>}</div>
}

// ---------------------------------------------------------------- shell
export function CustomerApp() {
  const navigate = useNavigate(), location = useLocation()
  const me = useData<AnyRecord>('/api/auth/me')
  const ws = useData<AnyRecord>(me.data ? '/api/workspace' : '', 20000)
  const videos = useData<AnyRecord[]>(me.data ? '/api/videos' : '', 20000)
  const yt = useYouTubeConnect()
  const cartoonsOn = useConfig()?.flags?.cartoons === true
  const analyticsOn = useConfig()?.flags?.analytics === true
  const [open, setOpen] = useState(false), [verifyMsg, setVerifyMsg] = useState('')
  useEffect(() => { if (me.error && /log in|401/i.test(me.error)) navigate(`/login?next=${encodeURIComponent(window.location.pathname)}`) }, [me.error])
  useEffect(() => { setOpen(false) }, [location.pathname])
  if (!me.data) return <div className="saas-loading">{me.error && !/log in|401/i.test(me.error) ? me.error : <><LoaderCircle className="spin" size={18} /> Loading your studio…</>}</div>
  const logout = async () => { await api('/api/auth/logout', { method: 'POST' }).catch(() => undefined); navigate('/login') }
  const toReview = (videos.data || []).filter((v) => needsReview(v) && !v.archived).length
  const usage = ws.data?.usage
  const link = (to: string, label: string, Icon: any, extra?: ReactNode) => <NavLink key={to} end={to === '/app'} to={to} className={({ isActive }) => `nav-link ${isActive ? 'active' : ''}`}><Icon size={18} /><span>{label}</span>{extra}</NavLink>
  const initial = (me.data.workspace.name || me.data.email || '?').trim().charAt(0).toUpperCase()
  return <div className={`shell ${open ? 'open' : ''}`}>
    <header className="topbar"><button className="icon-button" aria-label="Open menu" onClick={() => setOpen(true)}><Menu size={20} /></button><Brand to="/app" />
      <Link className="button primary small" to="/app"><Sparkles size={15} /> New video</Link></header>
    <div className="scrim" onClick={() => setOpen(false)} />
    <aside className="side" aria-label="App navigation"><Brand to="/app" />
      <Link className="button primary block new-video" to="/app"><Sparkles size={16} /> New video</Link>
      <nav className="nav-group">{link('/app', 'Studio', Wand2)}{link('/app/videos', 'Videos', Film, toReview ? <span className="nav-count" title={`${toReview} to review`}>{toReview}</span> : null)}
        {link('/app/topics', 'Topics', Lightbulb)}{link('/app/characters', 'Characters', Smile, usage && !usage.features?.ai_characters ? <span className="tag">Pro</span> : null)}
        {cartoonsOn && link('/app/cartoons', 'Cartoons', Clapperboard, usage && !(usage.addons || []).some((a: AnyRecord) => a.key === 'cartoons' && a.active) ? <span className="tag">Add-on</span> : null)}</nav>
      {yt && <nav className="nav-group"><span className="nav-label">YouTube</span>{link('/app/channels', 'Channels', Youtube)}{link('/app/series', 'Series', Layers, usage && !usage.features?.automation_enabled ? <span className="tag">Creator</span> : null)}{link('/app/automation', 'Schedules', CalendarClock)}{analyticsOn && link('/app/analytics', 'Analytics', BarChart3)}</nav>}
      <div className="side-foot">
        {usage && <div className="credit-meter"><div className="cm-top"><span>{usage.planName} plan</span><span><b>{usage.videoCreditsRemaining}</b> of {usage.videoCreditsTotal} left{usage.bonusVideos ? ` +${usage.bonusVideos}` : ''}</span></div>
          <div className="meter" role="meter" aria-label="Videos left this month" aria-valuemin={0} aria-valuemax={usage.videoCreditsTotal} aria-valuenow={usage.videoCreditsRemaining}><i style={{ width: `${usage.videoCreditsTotal ? (usage.videoCreditsRemaining / usage.videoCreditsTotal) * 100 : 0}%` }} /></div>
          <Link to="/app/settings/billing">{usage.videoCreditsRemaining || usage.bonusVideos ? 'See plans' : 'Get more videos'}</Link></div>}
        <nav className="nav-group">{link('/app/settings', 'Settings', Settings)}{me.data.isAdmin && <NavLink to="/app/admin" className={({ isActive }) => `nav-link admin ${isActive ? 'active' : ''}`}><ShieldCheck size={18} /><span>Admin</span></NavLink>}</nav>
        <div className="account"><span className="avatar" aria-hidden="true">{initial}</span><div><b>{me.data.workspace.name}</b><small>{me.data.email}</small></div>
          <button className="icon-button" aria-label="Log out" title="Log out" onClick={() => void logout()}><LogOut size={17} /></button></div></div></aside>
    <main className="main">
      {me.data.workspace.status === 'deletion_pending' && <div className="warn-box">This workspace is scheduled for deletion. <Link className="text-link" to="/app/settings/account">Cancel it in Settings</Link></div>}
      {!me.data.emailVerified && <div className="info-box">Please verify your email address: check your inbox for our link. <button className="text-link" onClick={() => void api('/api/auth/verify-email/resend', { method: 'POST' }).then(() => setVerifyMsg('A new link is on its way.')).catch((e) => setVerifyMsg((e as Error).message))}>Send a new link</button>{verifyMsg && <> {verifyMsg}</>}</div>}
      {(me.data.workspace.status === 'suspended' || me.data.workspace.generationDisabled || me.data.workspace.publishingDisabled) && <div className="warn-box">Some features are paused for this workspace. Your data is safe. <Link className="text-link" to="/app/settings/support">Contact support</Link></div>}
      <Routes>
        <Route index element={me.data.onboarded ? <HomePage usage={usage} onChange={() => { void ws.reload(); void videos.reload() }} /> : <Onboarding onDone={me.reload} />} />
        <Route path="topics" element={<TopicsPage />} /><Route path="videos" element={<VideosPage />} /><Route path="videos/:id" element={<VideoPage onChange={() => void videos.reload()} />} /><Route path="characters" element={<CharactersPage />} />
        {cartoonsOn && <Route path="cartoons" element={<CartoonsPage />} />}
        <Route path="series" element={<SeriesPage />} /><Route path="automation" element={<AutomationPage />} /><Route path="analytics" element={<AnalyticsPage />} /><Route path="channels" element={<ChannelsPage />} />
        <Route path="settings/*" element={<SettingsPage me={me.data} />} />{me.data.isAdmin && <Route path="admin" element={<AdminPage />} />}
      </Routes></main></div>
}

// ---------------------------------------------------------------- onboarding
function Onboarding({ onDone }: { onDone: () => void }) {
  const [step, setStep] = useState(0), yt = useYouTubeConnect()
  const steps = yt ? ['Welcome', 'Plan', 'Connect YouTube', 'Channel profile', 'First video'] : ['Welcome', 'Plan', 'First video']
  const cur = steps[step]
  const finish = async () => { await api('/api/onboarding/complete', { method: 'POST' }); onDone() }
  return <div className="onboard"><ol className="onboard-steps" aria-label="Setup steps">{steps.map((s, i) => <li key={s} className={i === step ? 'cur' : i < step ? 'done' : ''} aria-current={i === step ? 'step' : undefined}><span>{i < step ? <Check size={12} /> : i + 1}</span>{s}</li>)}</ol>
    {cur === 'First video' ? <Composer title="Make your first video" sub="Type the question your video should answer. You can leave while it is being made; we’ll email you when it’s ready." onStarted={() => void finish()} />
      : <div className="panel onboard-body">
        {cur === 'Welcome' && <><h1>Welcome to FaceFree</h1><p className="hint" style={{ fontSize: 16 }}>{yt ? 'In a couple of minutes you’ll have a plan, a connected channel and your first video on the way.' : 'In a minute you’ll have your first video on the way. When it’s ready you download it and upload it to your channel in YouTube Studio.'} You can skip any step.</p></>}
        {cur === 'Plan' && <><h2>Choose or confirm your plan</h2><BillingPanel compact /></>}
        {cur === 'Connect YouTube' && <><h2>Connect YouTube</h2><p className="hint">Optional. Without it you download each video and upload it yourself. You can also do this later from Channels.</p><div><ConnectButton /></div></>}
        {cur === 'Channel profile' && <><h2>Pick your channel’s topic type</h2><p className="hint">This sets the research rules and tone for videos made for that channel.</p><ChannelList /></>}
      </div>}
    <div className="wizard-nav">{step > 0 ? <button className="button ghost" onClick={() => setStep(step - 1)}>Back</button> : <span />}<div className="wizard-nav-right">
      {step < steps.length - 1 ? <><button className="button ghost" onClick={() => setStep(step + 1)}>Skip</button><button className="button primary" onClick={() => setStep(step + 1)}>Continue</button></>
        : <button className="button" onClick={() => void finish()}>Skip to my studio</button>}</div></div></div>
}

// ---------------------------------------------------------------- home: the studio
function HomePage({ onChange, usage }: { onChange: () => void; usage?: AnyRecord }) {
  const jobs = useData<AnyRecord[]>('/api/jobs', 3000)
  const videos = useData<AnyRecord[]>('/api/videos', 15000)
  const active = (jobs.data || []).filter((j) => !['READY', 'FAILED', 'CANCELED', 'NEEDS_ATTENTION'].includes(j.state) && j.kind === 'generate')
  const stopped = (jobs.data || []).filter((j) => ['FAILED', 'NEEDS_ATTENTION'].includes(j.state) && j.kind === 'generate').slice(0, 3)  // a stopped video already got its credit back; a retry uses one only if it finishes
  const shown = [...active, ...stopped]
  const live = (videos.data || []).filter((v) => !v.archived)
  const review = live.filter(needsReview)
  const recent = live.filter((v) => !needsReview(v)).slice(0, 5)
  const byId: Record<string, AnyRecord> = Object.fromEntries((videos.data || []).map((v) => [v.id, v]))
  const changed = () => { void jobs.reload(); void videos.reload(); onChange() }
  const reviewShown = review.slice(0, 4)
  const workVideos = shown.map((j) => byId[j.videoId]).filter(Boolean) as AnyRecord[]
  const selReview = useSelection(reviewShown.map((v) => v.id)), selWork = useSelection(workVideos.map((v) => v.id)), selRecent = useSelection(recent.map((v) => v.id))
  return <div className="page-stack"><GrowthPrompts usage={usage} readyCount={(videos.data || []).length} /><Composer onStarted={changed} />
    <div className="grid-side"><div className="page-stack">
      {review.length > 0 && <div className="panel"><div className="panel-head"><h2>Ready for you to review</h2><span className="panel-head-actions"><SelectButton sel={selReview} /><Link className="text-link" to="/app/videos">All videos</Link></span></div>
        <BulkBar sel={selReview} items={reviewShown} onDone={changed} />
        <div className="list">{reviewShown.map((v) => <VideoRow key={v.id} v={v} onChange={changed} sel={selReview} />)}</div></div>}
      <div className="panel"><div className="panel-head"><h2>In the works</h2>{workVideos.length > 0 && <SelectButton sel={selWork} />}</div>
        <BulkBar sel={selWork} items={workVideos} onDone={changed} />
        {shown.length ? shown.map((j) => <JobProgress key={j.id} job={j} video={byId[j.videoId]} onChange={changed} sel={selWork} />)
          : <Empty icon={<Film size={22} />} title="Nothing is being made">{jobs.data ? <p>Type a topic above and press Make video. It usually takes under an hour.</p> : null}</Empty>}</div>
      {recent.length > 0 && <div className="panel"><div className="panel-head"><h2>Recent videos</h2><span className="panel-head-actions"><SelectButton sel={selRecent} /><Link className="text-link" to="/app/videos">All videos</Link></span></div>
        <BulkBar sel={selRecent} items={recent} onDone={changed} /><div className="list">{recent.map((v) => <VideoRow key={v.id} v={v} onChange={changed} sel={selRecent} />)}</div></div>}
    </div><Notifications /></div></div>
}

function VideoRow({ v, onChange, sel }: { v: AnyRecord; onChange: () => void; sel?: Selection }) {
  const picking = !!sel?.on
  return <div className={`list-row ${picking && sel!.has(v.id) ? 'picked' : ''}`}>{picking && <PickBox checked={sel!.has(v.id)} onToggle={() => sel!.toggle(v.id)} label={v.title} />}
    <Link className="lr-link" to={`/app/videos/${v.id}`} onClick={(e) => { if (picking) { e.preventDefault(); sel!.toggle(v.id) } }}><span className="lr-thumb">{v.thumbnailUrl ? <img src={v.thumbnailUrl} alt="" loading="lazy" /> : <Film size={18} />}</span>
    <span className="lr-main"><span className="lr-title">{v.title}</span><span className="lr-sub">{new Date(v.createdAt).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}{v.durationSeconds ? `, ${Math.max(1, Math.round(v.durationSeconds / 60))} min` : ''}{v.folder ? ` · ${v.folder}` : ''}</span></span><StatusPill video={v} /></Link>
    {!picking && <VideoActions video={v} onChange={onChange} />}</div>
}

/** The one place to start a video: type a new topic or pick a saved one, then Make video. */
function Composer({ onStarted, title = 'What should your next video explain?', sub }: { onStarted?: () => void; title?: string; sub?: string }) {
  const yt = useYouTubeConnect()
  const [params] = useSearchParams()
  const topics = useData<AnyRecord[]>('/api/topics'), channels = useData<AnyRecord[]>(yt ? '/api/channels' : ''), ws = useData<AnyRecord>('/api/workspace')
  const chars = useData<AnyRecord>('/api/characters'), clips = useData<AnyRecord>('/api/clips')
  const [text, setText] = useState(''), [topicId, setTopicId] = useState(params.get('topic') || ''), [domain, setDomain] = useState('general_education'), [channelId, setChannelId] = useState('')
  const [characterId, setCharacterId] = useState(''), [clipModel, setClipModel] = useState(''), [notes, setNotes] = useState(''), [style, setStyle] = useState('')
  const [voice, setVoice] = useState(''), [pace, setPace] = useState(''), [music, setMusic] = useState('')
  const [fmt, setFmt] = useState(''), [footage, setFootage] = useState<File[]>([]), [upProgress, setUpProgress] = useState<Record<string, number>>({})
  const [clipSource, setClipSource] = useState(''), [myClips, setMyClips] = useState<ClipFile[]>([])
  const [busy, setBusy] = useState(false), [msg, setMsg] = useState(''), [err, setErr] = useState('')
  const ready = (topics.data || []).filter((t) => t.status === 'ready')
  const wantsFootage = topicId ? ready.find((x) => x.id === topicId)?.detectedFormat === 'commentary' : (fmt === 'commentary' || (!fmt && GAMEPLAY_RE.test(text)))
  const connected = (channels.data || []).filter((c) => c.status === 'connected')
  const readyChars = chars.data?.allowed ? (chars.data.characters || []).filter((c: AnyRecord) => c.status === 'ready') : []
  const usage = ws.data?.usage
  useEffect(() => { const t = ready.find((x) => x.id === topicId); if (t && !text) setText(t.title) }, [topics.data])
  const pick = (t: AnyRecord) => { if (topicId === t.id) { setTopicId(''); setText('') } else { setTopicId(t.id); setText(t.title); setErr(''); setMsg('') } }
  const edit = (v: string) => { setText(v); if (topicId && v !== ready.find((x) => x.id === topicId)?.title) setTopicId('') }
  const canGo = text.trim().length >= 8 && !busy && !!usage?.access?.canGenerate
  const go = async () => {
    if (!canGo) return
    setBusy(true); setMsg(''); setErr('')
    try {
      let id = topicId
      if (!id) { const t = await api('/api/topics', { body: { title: text.trim(), domain, notes, characterId: characterId || null, clipModel: clipModel || null, style: style || null, voice: voice || null, pace: pace || null, format: fmt || null, music: music || null, clipSource: (!wantsFootage && myClips.length && clipSource) || null } }); id = t.id; setTopicId(id) }
      else if (!wantsFootage && myClips.length && clipSource) await api(`/api/topics/${id}/clip-source`, { method: 'PUT', body: { clipSource } })
      if (wantsFootage) for (const file of footage) {
        setMsg(`Uploading ${file.name}…`)
        await uploadFootage(id, file, (share) => setUpProgress((p) => ({ ...p, [file.name]: share })))
      }
      if (!wantsFootage && clipSource) for (const c of myClips) {
        setMsg(`Uploading ${c.file.name}…`)
        await uploadFootage(id, c.file, (share) => setUpProgress((p) => ({ ...p, [c.file.name]: share })), c.label)
      }
      await api('/api/generate', { body: { topicId: id, channelId: channelId || null, requestId: requestId() } })
      setMsg('Your video is being made. You can leave this page; we’ll email you when it’s ready.'); setText(''); setTopicId(''); setNotes(''); setFootage([]); setMyClips([]); setClipSource(''); setUpProgress({})
      onStarted?.(); void topics.reload(); void ws.reload()
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const onKey = (e: ReactKeyboardEvent<HTMLTextAreaElement>) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void go() } }
  return <section className="composer" aria-labelledby="composer-title"><h1 id="composer-title">{title}</h1>{sub && <p className="composer-sub">{sub}</p>}
    <div className="composer-input"><label htmlFor="composer-text" className="sr-only" style={{ position: 'absolute', width: 1, height: 1, overflow: 'hidden', clip: 'rect(0 0 0 0)' }}>Video topic</label>
      <textarea id="composer-text" rows={2} maxLength={240} value={text} placeholder="Why does my car shake at 60 mph?" onChange={(e) => edit(e.target.value)} onKeyDown={onKey} /></div>
    {ready.length > 0 && <div className="saved-topics"><span className="hint">Or pick a saved topic</span><div className="chips">{ready.slice(0, 8).map((t) => <button type="button" key={t.id} className={`chip ${topicId === t.id ? 'on' : ''}`} aria-pressed={topicId === t.id} onClick={() => pick(t)}>{topicId === t.id && <Check size={14} />}<span>{t.title}</span></button>)}</div></div>}
    <div className="composer-row">
      {!topicId && <label className="field">Topic type<select value={domain} onChange={(e) => setDomain(e.target.value)}>{DOMAINS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>}
      {yt && <label className="field">Post to<select value={channelId} onChange={(e) => setChannelId(e.target.value)}><option value="">No channel: I’ll download it</option>{connected.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}</select></label>}
    </div>
    {wantsFootage && <FootagePicker files={footage} onFiles={setFootage} progress={upProgress} />}
    {!wantsFootage && <ClipPicker source={clipSource} onSource={setClipSource} clips={myClips} onClips={setMyClips} progress={upProgress} />}
    {!topicId && (readyChars.length > 0 || clips.data?.allowed || true) && <details className="more-options"><summary><ChevronRight size={16} /> More options</summary><div className="form-stack">
      <FormatPicker value={fmt} onChange={setFmt} />
      {readyChars.length > 0 && <label>Character <span className="optional">Optional</span><select value={characterId} onChange={(e) => setCharacterId(e.target.value)}><option value="">No character</option>{readyChars.map((c: AnyRecord) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>}
      {clips.data?.allowed && <label>AI video clips<select value={clipModel} onChange={(e) => setClipModel(e.target.value)}>{(clips.data.models || []).map((m: AnyRecord) => <option key={m.key} value={m.key === clips.data?.defaultModel ? '' : m.key}>{m.label}{m.unitsPerClip > 1 ? ` (uses ${m.unitsPerClip} clips from your allowance each)` : ''}</option>)}<option value="none">No clips (still images only)</option></select>
        <span className="hint">{clips.data.allowance.remaining} of {clips.data.allowance.limit} clips left this month. Up to {clips.data.maxClipsPerVideo} AI images per video are animated into {clips.data.models?.[0]?.seconds ?? 5}-second clips.</span></label>}
      <VoicePicker voice={voice} pace={pace} onVoice={setVoice} onPace={setPace} />
      <MusicPicker value={music} onChange={setMusic} />
      <StylePicker value={style} onChange={setStyle} />
      <label>Notes for the writer <span className="optional">Optional</span><textarea rows={2} value={notes} placeholder="Angle, audience, things to cover or avoid" onChange={(e) => setNotes(e.target.value)} /></label></div></details>}
    {usage && !usage.access?.canGenerate && <div className="warn-box">{usage.access?.reason || 'You can’t make a new video right now.'} <Link className="text-link" to="/app/settings">See plans</Link></div>}
    {err && <div className="error-box" role="alert">{err}</div>}{msg && <div className="ok-box" role="status">{msg}</div>}
    <div className="composer-go"><span className="credits">{usage ? <><b>{usage.videoCreditsRemaining}</b> of {usage.videoCreditsTotal} videos left this month</> : ''}</span>
      <button className="button primary large" disabled={!canGo} onClick={() => void go()}>{busy ? <LoaderCircle className="spin" size={18} /> : <Sparkles size={18} />} Make video</button></div></section>
}

const FRIENDLY_STEPS = ['Research', 'Script', 'Narration', 'Visuals', 'Render', 'Quality check']
function JobProgress({ job, video, onChange, sel }: { job: AnyRecord; video?: AnyRecord; onChange: () => void; sel?: Selection }) {
  const picking = !!sel?.on && !!video
  const cancel = async () => { await api(`/api/jobs/${job.id}/cancel`, { method: 'POST' }).catch(() => undefined); onChange() }
  const [retryMsg, setRetryMsg] = useState('')
  const retry = async () => { setRetryMsg(''); try { await api(`/api/jobs/${job.id}/retry`, { method: 'POST' }) } catch (e) { setRetryMsg((e as Error).message) } onChange() }
  const drop = async () => { if (!window.confirm('Drop this video? Its credit was already returned. The work done so far is discarded.')) return; setRetryMsg(''); try { await api(`/api/jobs/${job.id}/drop`, { method: 'POST' }) } catch (e) { setRetryMsg((e as Error).message) } onChange() }
  const isStopped = ['FAILED', 'NEEDS_ATTENTION'].includes(job.state)
  const queued = job.state === 'QUEUED'
  const head = <div className="job-top">{picking && <PickBox checked={sel!.has(video!.id)} onToggle={() => sel!.toggle(video!.id)} label={job.title || job.label} />}<div className="job-top-main"><div className="job-title">{job.title || job.label}</div>{job.title && !isStopped && <div className="job-sub">{queued ? 'Waiting for a free slot' : job.label}{video?.folder ? ` · ${video.folder}` : ''}{video?.archived ? ' · Archived' : ''}</div>}</div>
    <div className="job-top-right"><span className={`pill ${isStopped ? 'warn' : queued ? 'info' : 'live'}`}>{isStopped ? 'Stopped' : queued ? 'Queued' : 'Making'}</span>{video && !picking && <VideoActions video={video} onChange={onChange} />}</div></div>
  const pickedCls = picking && sel!.has(video!.id) ? ' picked' : ''
  if (isStopped) return <div className={`job stopped${pickedCls}`}>{head}{job.message && <p className="hint">{job.message}</p>}
    <div className="job-actions"><button className="button small primary" onClick={() => void retry()}><RefreshCw size={14} /> Try again</button>
      {job.kind === 'generate' && <button className="button small danger-quiet" onClick={() => void drop()}><X size={14} /> Drop it</button>}</div>{retryMsg && <p className="hint">{retryMsg}</p>}</div>
  return <div className={`job${pickedCls}`}>{head}<div className="timeline" role="list">{(job.steps || []).map((s: AnyRecord, i: number) => <div role="listitem" key={s.key} className={`tl-seg ${s.state === 'done' ? 'done' : s.state === 'active' ? 'active' : ''}`} aria-label={`${FRIENDLY_STEPS[i] || s.label}: ${s.state}`}><i /><span>{FRIENDLY_STEPS[i] || s.label}</span></div>)}</div>
    {job.message && <p className="hint">{job.message}</p>}{!job.cancelRequested ? <div className="job-actions"><button className="button small ghost" onClick={() => void cancel()}><X size={14} /> Cancel</button></div> : <p className="hint">Canceling…</p>}</div>
}

function Notifications() {
  const n = useData<AnyRecord[]>('/api/notifications', 15000)
  const [clearing, setClearing] = useState(false)
  const clear = async () => { setClearing(true); try { await api('/api/notifications/clear', { body: {} }); await n.reload() } catch { /* the box simply stays as it was */ } finally { setClearing(false) } }
  return <div className="panel"><div className="panel-head"><h2><Bell size={17} /> Updates</h2>{!!n.data?.length && <button type="button" className="text-link" disabled={clearing} onClick={() => void clear()}>{clearing ? 'Clearing…' : 'Clear'}</button>}</div>{(n.data || []).slice(0, 8).map((x) => <div key={x.id} className={`notif ${x.read ? 'read' : ''}`}><b>{x.title}</b><small>{x.body}</small></div>)}
    {n.data && !n.data.length && <p className="hint">Nothing new. You’ll see finished videos and anything that needs you here.</p>}</div>
}

// ---------------------------------------------------------------- video type (core/formats.py) + the customer's own footage (saas/footage.py)
const FORMAT_HINT: Record<string, string> = {
  '': 'FaceFree reads your title: “Top 10…” makes a countdown, “everything we know” a news video, “a story about…” a story, and “gameplay” a commentary video over your footage.',
  explainer: 'A researched explainer that answers the question.',
  list: 'A researched countdown, #10 down to #1. Put the number in the title (“Top 5…”); 10 if you don’t.',
  news: 'Everything we know: what’s officially confirmed, kept apart from leaks and rumours (always labelled).',
  story: 'An original short story, told by a storyteller voice, illustrated with AI pictures. Nothing is researched.',
  commentary: 'Upload your own recording (gameplay, a match, a run). FaceFree picks the best moments, talks over them and keeps the game sound.',
}

function FormatPicker({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const f = useData<AnyRecord>('/api/formats')
  const list: AnyRecord[] = f.data?.formats || []
  return <label>Video type<select value={value} onChange={(e) => onChange(e.target.value)}><option value="">Auto (from the title)</option>
    {list.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</select><span className="hint">{FORMAT_HINT[value] || ''}</span></label>
}

const GAMEPLAY_RE = /\b(gameplay|playthrough|walkthrough|let'?s play|commentary|highlights|montage|my footage|my clips?)\b/i

function fmtBytes(n: number) { return n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(n / 1e6))} MB` }

function videoMeta(file: File): Promise<{ seconds: number; width?: number; height?: number }> {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file), v = document.createElement('video')
    const done = (r: { seconds: number; width?: number; height?: number }) => { URL.revokeObjectURL(url); resolve(r) }
    v.preload = 'metadata'
    v.onloadedmetadata = () => done({ seconds: Number.isFinite(v.duration) ? v.duration : 0, width: v.videoWidth || undefined, height: v.videoHeight || undefined })
    v.onerror = () => done({ seconds: 0 })
    v.src = url
  })
}

/** Chunked upload: each piece goes straight to private storage, so big recordings never have to fit in one request. */
async function uploadFootage(topicId: string, file: File, onProgress: (share: number) => void, label?: string): Promise<AnyRecord> {
  const start = await api('/api/uploads/footage', { body: { topicId, name: file.name, sizeBytes: file.size, consent: true, label: label?.trim() || null } })
  for (let n = 1; n <= start.parts; n++) {
    const piece = file.slice((n - 1) * start.partSize, n * start.partSize)
    let tries = 0
    for (;;) {
      try { await api(`/api/uploads/footage/${start.id}/parts/${n}`, { method: 'PUT', raw: piece, headers: { 'Content-Type': 'application/octet-stream' } }); break }
      catch (e) { if (++tries >= 3 || (e instanceof ApiError && e.status < 500 && e.status !== 429)) throw e; await new Promise((r) => setTimeout(r, 1500 * tries)) }
    }
    onProgress(n / start.parts)
  }
  return api(`/api/uploads/footage/${start.id}/complete`, { body: await videoMeta(file) })
}

// ---------------------------------------------------------------- the customer's own clips in a normal video (user_clips.py, 2026-12-17)
type ClipFile = { file: File; label: string }
const CLIP_SOURCE_HINT: Record<string, string> = {
  '': 'FaceFree finds stock footage and pictures for every scene.',
  both: 'Your clips play where they fit, and FaceFree fills the rest of the video with its own picks.',
  mine: 'Only your clips are used. Parts of the video without one of your clips are shown as text cards.',
}

function ClipPicker({ source, onSource, clips, onClips, progress }: { source: string; onSource: (v: string) => void; clips: ClipFile[]; onClips: (c: ClipFile[]) => void; progress: Record<string, number> }) {
  const f = useData<AnyRecord>('/api/formats')
  const info = f.data?.footage
  const [err, setErr] = useState(''), [consent, setConsent] = useState(false)
  if (!info) return null
  const add = (list: FileList | null) => {
    setErr('')
    const picked = Array.from(list || [])
    const big = picked.find((x) => x.size > info.maxBytes)
    if (big) { setErr(`${big.name} is ${fmtBytes(big.size)}. Each clip can be up to ${fmtBytes(info.maxBytes)}.`); return }
    onClips([...clips, ...picked.map((file) => ({ file, label: '' }))].slice(0, info.maxPerTopic))
  }
  const relabel = (c: ClipFile, label: string) => onClips(clips.map((x) => x === c ? { ...x, label } : x))
  return <fieldset className="footage-picker"><legend>Video clips</legend>
    <label className="field"><span className="sr-only" style={{ position: 'absolute', width: 1, height: 1, overflow: 'hidden', clip: 'rect(0 0 0 0)' }}>Who picks the clips</span>
      <select value={source} disabled={!info.allowed} onChange={(e) => onSource(e.target.value)}>
        <option value="">FaceFree picks them</option>
        <option value="both">My clips, and FaceFree fills the rest</option>
        <option value="mine">Only my clips</option></select></label>
    <span className="hint">{info.allowed ? CLIP_SOURCE_HINT[source] : <>{info.reason} <Link className="text-link" to="/app/settings">See plans</Link></>}</span>
    {info.allowed && source && <>
      <p className="hint">Add up to {info.maxPerTopic} clips (MP4, MOV, WebM or MKV, up to {fmtBytes(info.maxBytes)} each). Say what each one shows, like “#3” or “Fallon and Morgan Freeman”, and FaceFree puts it with the matching part of the video. Clips with no description go in the order you add them. Each clip keeps its own sound, quietly under the narrator.</p>
      {clips.map((c) => <div key={c.file.name + c.file.size} className="footage-row"><Film size={16} /><span className="lr-title">{c.file.name}</span>
        <input type="text" className="clip-label" maxLength={info.maxLabel || 120} value={c.label} placeholder="What it shows (optional)" aria-label={`What ${c.file.name} shows`} onChange={(e) => relabel(c, e.target.value)} />
        <span className="hint">{fmtBytes(c.file.size)}</span>
        {progress[c.file.name] !== undefined ? <progress max={1} value={progress[c.file.name]} aria-label={`Uploading ${c.file.name}`} /> : <button type="button" className="icon-button" aria-label={`Remove ${c.file.name}`} onClick={() => onClips(clips.filter((y) => y !== c))}><X size={14} /></button>}</div>)}
      {clips.length < info.maxPerTopic && <label className="file-button"><input type="file" accept="video/mp4,video/quicktime,video/webm,video/x-matroska,.mkv" multiple disabled={!consent} onChange={(e) => { add(e.target.files); e.target.value = '' }} /><Film size={16} /> Add clips</label>}
      <label className="check-line"><input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} /> <span>{info.consentText}</span></label>
      {!clips.length && <span className="hint">No clips yet: without any, FaceFree picks every clip.</span>}
      {err && <div className="error-box" role="alert">{err}</div>}</>}</fieldset>
}

function FootagePicker({ files, onFiles, progress }: { files: File[]; onFiles: (f: File[]) => void; progress: Record<string, number> }) {
  const f = useData<AnyRecord>('/api/formats')
  const info = f.data?.footage
  const [err, setErr] = useState(''), [consent, setConsent] = useState(false)
  if (!info) return null
  if (!info.allowed) return <div className="warn-box">{info.reason} Without footage this is made as an “everything we know” video. <Link className="text-link" to="/app/settings">See plans</Link></div>
  const add = (list: FileList | null) => {
    setErr('')
    const picked = Array.from(list || [])
    const big = picked.find((x) => x.size > info.maxBytes)
    if (big) { setErr(`${big.name} is ${fmtBytes(big.size)}. Each video can be up to ${fmtBytes(info.maxBytes)}.`); return }
    onFiles([...files, ...picked].slice(0, info.maxPerTopic))
  }
  return <fieldset className="footage-picker"><legend>Your footage</legend>
    <p className="hint">Upload up to {info.maxPerTopic} recordings (MP4, MOV, WebM or MKV, up to {fmtBytes(info.maxBytes)} and {Math.round(info.maxSeconds / 60)} minutes each). FaceFree picks the best moments and narrates over them. Only upload footage you recorded yourself: clips copied from other creators or streams can get your channel a copyright strike.</p>
    {files.map((x) => <div key={x.name + x.size} className="footage-row"><Film size={16} /><span className="lr-title">{x.name}</span><span className="hint">{fmtBytes(x.size)}</span>
      {progress[x.name] !== undefined ? <progress max={1} value={progress[x.name]} aria-label={`Uploading ${x.name}`} /> : <button type="button" className="icon-button" aria-label={`Remove ${x.name}`} onClick={() => onFiles(files.filter((y) => y !== x))}><X size={14} /></button>}</div>)}
    {files.length < info.maxPerTopic && <label className="file-button"><input type="file" accept="video/mp4,video/quicktime,video/webm,video/x-matroska,.mkv" multiple disabled={!consent} onChange={(e) => { add(e.target.files); e.target.value = '' }} /><Film size={16} /> Add footage</label>}
    <label className="check-line"><input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} /> <span>{info.consentText}</span></label>
    {!files.length && <span className="hint">No footage yet: without it, this is made as an “everything we know” video.</span>}
    {err && <div className="error-box" role="alert">{err}</div>}</fieldset>
}

// ---------------------------------------------------------------- video look (themes/*.json)
function StylePicker({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const styles = useData<AnyRecord>('/api/styles')
  const list: AnyRecord[] = styles.data?.styles || []
  const swatch = (c: AnyRecord) => <span className="style-swatch" aria-hidden="true" style={{ background: `linear-gradient(160deg, ${c.background}, ${c.background2 || c.background})` }}><i style={{ background: c.accent }} /><i style={{ background: c.accent2 }} /><i style={{ background: c.text }} /></span>
  return <fieldset className="style-picker"><legend>Look <span className="optional">Optional</span></legend>
    <div className="style-grid" role="radiogroup" aria-label="Video look">
      <button type="button" role="radio" aria-checked={!value} className={`style-option ${!value ? 'on' : ''}`} onClick={() => onChange('')}>
        <span className="style-swatch auto" aria-hidden="true"><Shuffle size={16} /></span><span className="style-name">Switch it up</span></button>
      {list.map((x) => <button type="button" role="radio" key={x.id} aria-checked={value === x.id} title={x.description} className={`style-option ${value === x.id ? 'on' : ''}`} onClick={() => onChange(x.id)}>
        {swatch(x.colors)}<span className="style-name">{x.name}</span></button>)}
    </div>
    <span className="hint">{value ? (list.find((x) => x.id === value)?.description || '') : 'Each video gets a different colour scheme and editing style from your last few.'}</span></fieldset>
}

// ---------------------------------------------------------------- narrator voice (saas/voices.py)
function voiceName(v: AnyRecord | undefined, id: string): string {
  if (!v) return ''
  const all = [...(v.own || []), ...(v.premium || []), ...(v.narrators || [])]
  return all.find((x: AnyRecord) => x.id === id)?.name || ''
}

/** Plays a short sample of a built-in or premium narrator (ui/frontend/public/assets/voices, made once). Clones have no sample. */
function VoiceSample({ id }: { id: string }) {
  const ref = useRef<HTMLAudioElement | null>(null)
  const [playing, setPlaying] = useState(false)
  useEffect(() => () => { ref.current?.pause() }, [])
  if (!/^(kokoro|eleven):/.test(id)) return null
  const toggle = () => {
    if (playing && ref.current) { ref.current.pause(); setPlaying(false); return }
    ref.current?.pause()
    const a = new Audio(`/assets/voices/${id.replace(':', '_')}.mp3`)
    ref.current = a; a.onended = () => setPlaying(false); a.onerror = () => setPlaying(false)
    void a.play().then(() => setPlaying(true)).catch(() => setPlaying(false))
  }
  return <button type="button" className="button small" onClick={toggle} aria-label={playing ? 'Stop the sample' : 'Hear this voice'}>{playing ? <X size={15} /> : <Play size={15} />} {playing ? 'Stop' : 'Listen'}</button>
}

/** ElevenLabs narrators (paid plans): listed for everyone, selectable only when the plan includes them. */
function PremiumOptions({ d }: { d: AnyRecord }) {
  const list: AnyRecord[] = d.premium || [], ok = !!d.canPremium?.allowed
  if (!list.length) return null
  return <optgroup label={ok ? 'Premium narrators' : 'Premium narrators (paid plans)'}>{list.map((x) => <option key={x.id} value={x.id} disabled={!ok}>{x.name}: {x.description}</option>)}</optgroup>
}

function VoicePicker({ voice, pace, onVoice, onPace }: { voice: string; pace: string; onVoice: (v: string) => void; onPace: (v: string) => void }) {
  const v = useData<AnyRecord>('/api/voices')
  if (!v.data) return null
  const own: AnyRecord[] = v.data.own || [], narrators: AnyRecord[] = v.data.narrators || [], paces: AnyRecord[] = v.data.paces || []
  const def = v.data.default || {}
  const defName = voiceName(v.data, def.voice), defPace = paces.find((p) => p.id === def.pace)?.name || ''
  return <fieldset className="voice-picker"><legend>Voice <span className="optional">Optional</span></legend>
    <div className="voice-row"><select aria-label="Narrator" value={voice} onChange={(e) => onVoice(e.target.value)}>
      <option value="">Your default{defName ? ` (${defName})` : ''}</option>
      {own.length > 0 && <optgroup label="Your voices">{own.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</optgroup>}
      <PremiumOptions d={v.data} />
      <optgroup label="Standard narrators">{narrators.map((x) => <option key={x.id} value={x.id}>{x.name}: {x.description}</option>)}</optgroup></select>
      <VoiceSample key={voice || def.voice} id={voice || def.voice || ''} />
      <div className="segmented" role="radiogroup" aria-label="Pace">
        <button type="button" role="radio" aria-checked={!pace} className={!pace ? 'on' : ''} onClick={() => onPace('')}>Default{defPace ? ` (${defPace})` : ''}</button>
        {paces.map((p) => <button type="button" role="radio" key={p.id} aria-checked={pace === p.id} className={pace === p.id ? 'on' : ''} onClick={() => onPace(p.id)}>{p.name}</button>)}</div></div>
    <span className="hint">{own.length ? '' : v.data.canClone?.allowed ? <>Want videos in your own voice? <Link className="text-link" to="/app/settings/voice">Add your voice</Link>.</> : 'Change the default narrator and pace in Settings, Voice.'}</span></fieldset>
}

// ---------------------------------------------------------------- background music (scripts/youtube_factory/music.py)
/** Plays the short sample of a music bed (ui/frontend/public/assets/music, made by python -m scripts.youtube_factory.music). */
function MusicSample({ id }: { id: string }) {
  const ref = useRef<HTMLAudioElement | null>(null)
  const [playing, setPlaying] = useState(false)
  useEffect(() => () => { ref.current?.pause() }, [])
  if (!id || id === 'auto' || id === 'none') return null
  const toggle = () => {
    if (playing && ref.current) { ref.current.pause(); setPlaying(false); return }
    ref.current?.pause()
    const a = new Audio(`/assets/music/${id}.mp3`)
    ref.current = a; a.onended = () => setPlaying(false); a.onerror = () => setPlaying(false)
    void a.play().then(() => setPlaying(true)).catch(() => setPlaying(false))
  }
  return <button type="button" className="button small" onClick={toggle} aria-label={playing ? 'Stop the sample' : 'Hear this music'}>{playing ? <X size={15} /> : <Play size={15} />} {playing ? 'Stop' : 'Listen'}</button>
}

const MUSIC_AUTO_HINT = 'Auto picks music to suit the video: upbeat for top lists, a driving pulse for news, mysterious for stories, none over your own footage.'

function musicName(d: AnyRecord | undefined, id: string): string {
  if (!id || id === 'auto') return 'Auto'
  if (id === 'none') return 'No music'
  return (d?.moods || []).find((m: AnyRecord) => m.id === id)?.name || id
}

function MusicOptions({ d }: { d: AnyRecord | undefined }) {
  return <><option value="auto">Auto (suits the video type)</option><option value="none">No music</option>
    {(d?.moods || []).map((m: AnyRecord) => <option key={m.id} value={m.id}>{m.name}: {m.description}</option>)}</>
}

function MusicPicker({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const m = useData<AnyRecord>('/api/music')
  if (!m.data) return null
  const def = m.data.default || 'auto'
  const shown = value || def
  return <fieldset className="voice-picker"><legend>Background music <span className="optional">Optional</span></legend>
    <div className="voice-row"><select aria-label="Background music" value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">Your default ({musicName(m.data, def)})</option><MusicOptions d={m.data} /></select>
      <MusicSample key={shown} id={shown} /></div>
    <span className="hint">{shown === 'auto' ? MUSIC_AUTO_HINT : shown === 'none' ? 'Just the narrator.' : 'Plays quietly under the narrator and dips while they talk. Made by FaceFree, so it is free to use on YouTube.'}</span></fieldset>
}

function MusicSettings() {
  const m = useData<AnyRecord>('/api/music')
  const [msg, setMsg] = useState('')
  if (!m.data) return null
  const def = m.data.default || 'auto'
  const save = async (music: string) => { setMsg(''); try { await api('/api/music/default', { method: 'PUT', body: { music } }); await m.reload(); setMsg('Saved. New videos use this music.') } catch (e) { setMsg((e as Error).message) } }
  return <div className="panel form-stack"><h2>Background music</h2><p className="hint">Quiet music under the narrator that dips while they talk. FaceFree makes it itself, so there are no copyright claims on YouTube.</p>
    <label>Default music<select value={def} onChange={(e) => void save(e.target.value)}><MusicOptions d={m.data} /></select></label>
    <div><MusicSample key={def} id={def} /></div>
    {def === 'auto' && <p className="hint">{MUSIC_AUTO_HINT}</p>}
    {msg && <p className="hint" role="status">{msg}</p>}</div>
}

const READ_ALOUD = 'Hi, this is my voice for FaceFree. I’m reading this so my videos can sound like me. Today I want to explain how something works, step by step, in plain words: what it is, why it matters, and what most people get wrong about it.'

function VoiceRecorder({ onSaved, consentText }: { onSaved: () => void; consentText: string }) {
  const [name, setName] = useState('My voice'), [consent, setConsent] = useState(false), [busy, setBusy] = useState(false), [msg, setMsg] = useState('')
  const [rec, setRec] = useState<MediaRecorder | null>(null), [blob, setBlob] = useState<Blob | null>(null), [secs, setSecs] = useState(0), [url, setUrl] = useState('')
  const timer = useRef<number | null>(null)
  useEffect(() => { if (!blob) { setUrl(''); return } const u = URL.createObjectURL(blob); setUrl(u); return () => URL.revokeObjectURL(u) }, [blob])
  useEffect(() => () => { if (timer.current) window.clearInterval(timer.current) }, [])
  const start = async () => {
    setMsg(''); setBlob(null)
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } })
      const r = new MediaRecorder(stream), parts: Blob[] = []
      r.ondataavailable = (e) => { if (e.data.size) parts.push(e.data) }
      r.onstop = () => { stream.getTracks().forEach((t) => t.stop()); if (timer.current) window.clearInterval(timer.current); setRec(null); setBlob(new Blob(parts, { type: r.mimeType || 'audio/webm' })) }
      r.start(); setRec(r); setSecs(0)
      timer.current = window.setInterval(() => setSecs((s) => { if (s + 1 >= 60 && r.state === 'recording') r.stop(); return s + 1 }), 1000)
    } catch { setMsg('FaceFree couldn’t use your microphone. Allow it in your browser, or upload a recording instead.') }
  }
  const stop = () => { if (rec && rec.state === 'recording') rec.stop() }
  const pickFile = (f: File | undefined) => { if (f) { setBlob(f); setMsg('') } }
  const save = async () => {
    if (!blob) return
    setBusy(true); setMsg('')
    try {
      await api(`/api/uploads/voice?name=${encodeURIComponent(name)}&consent=${consent ? 'true' : 'false'}`, { raw: blob, headers: { 'Content-Type': (blob.type || 'application/octet-stream').split(';')[0] } })
      setBlob(null); setConsent(false); setMsg('Saved. Pick it under Voice when you make a video, or make it your default above.'); onSaved()
    } catch (e) { setMsg((e as Error).message) } finally { setBusy(false) }
  }
  return <div className="form-stack voice-recorder">
    <p className="hint">Record 20 to 30 seconds somewhere quiet, about a hand’s width from the microphone. You can read this:</p>
    <blockquote className="read-aloud">{READ_ALOUD}</blockquote>
    <div className="row-actions">
      {!rec ? <button type="button" className="button" disabled={busy} onClick={() => void start()}><span className="rec-dot" aria-hidden="true" /> Record</button>
        : <button type="button" className="button primary" onClick={stop}><X size={15} /> Stop ({secs}s)</button>}
      <label className="button ghost file-button">Upload a recording<input type="file" accept="audio/*,.mp3,.wav,.m4a,.webm" disabled={busy} onChange={(e) => pickFile(e.target.files?.[0])} /></label></div>
    {blob && <><audio controls src={url} />
      <label>Name<input value={name} maxLength={60} onChange={(e) => setName(e.target.value)} /></label>
      <label className="check-line"><input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} /> <span>{consentText}</span></label>
      <div><button type="button" className="button primary" disabled={!consent || busy} onClick={() => void save()}>{busy ? <LoaderCircle className="spin" size={16} /> : <Check size={16} />} Save voice</button></div></>}
    {msg && <p className="hint" role="status">{msg}</p>}</div>
}

function VoiceSettings() {
  const v = useData<AnyRecord>('/api/voices')
  const [msg, setMsg] = useState('')
  if (!v.data) return <div className="settings-body"><Loading error={v.error} /></div>
  const d = v.data, own: AnyRecord[] = d.own || []
  const setDefault = async (voice: string | null, pace: string | null) => { setMsg(''); try { await api('/api/voices/default', { method: 'PUT', body: { voice, pace } }); await v.reload(); setMsg('Saved. New videos use this voice.') } catch (e) { setMsg((e as Error).message) } }
  const del = async (id: string, name: string) => { if (!window.confirm(`Delete “${name}”? Its recording is deleted and the videos you make next use your default narrator.`)) return; try { await api(`/api/voices/${encodeURIComponent(id)}`, { method: 'DELETE' }); await v.reload() } catch (e) { setMsg((e as Error).message) } }
  return <div className="settings-body">
    <div className="panel form-stack"><h2>Default voice</h2><p className="hint">Used for every new video unless you pick another voice when you make it.</p>
      <label>Narrator<select value={d.default.voice} onChange={(e) => void setDefault(e.target.value, d.default.pace)}>
        {own.length > 0 && <optgroup label="Your voices">{own.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</optgroup>}
        <PremiumOptions d={d} />
        <optgroup label="Standard narrators">{(d.narrators || []).map((x: AnyRecord) => <option key={x.id} value={x.id}>{x.name}: {x.description}</option>)}</optgroup></select></label>
      <div><VoiceSample key={d.default.voice} id={d.default.voice} /></div>
      {!d.canPremium?.allowed && <p className="hint">Premium voices sound like real narrators. {d.canPremium?.reason}</p>}
      <div className="form-stack tight"><span className="field-label">Pace</span><div className="segmented" role="radiogroup" aria-label="Pace">{(d.paces || []).map((p: AnyRecord) => <button type="button" role="radio" key={p.id} aria-checked={d.default.pace === p.id} className={d.default.pace === p.id ? 'on' : ''} onClick={() => void setDefault(d.default.voice, p.id)}>{p.name}</button>)}</div>
        <span className="hint">Natural is a little quicker than older FaceFree videos, with shorter pauses.</span></div>
      {msg && <p className="hint" role="status">{msg}</p>}</div>
    <MusicSettings />
    <div className="panel form-stack"><h2>Your own voice</h2>
      {!d.canClone?.allowed ? <div className="upsell"><span className="empty-icon"><Mic size={22} /></span><div><h2>Narrate videos in your own voice</h2><p>{d.canClone?.reason}</p></div><Link to="/app/settings" className="button primary">See plans</Link></div>
        : <><p className="hint">FaceFree copies your voice from a short recording, so your videos sound like you. Your recording stays private and you can delete it at any time. Videos in your voice are labelled as altered or synthetic content when posted to YouTube.</p>
          {own.length > 0 && <div className="list">{own.map((x) => <div key={x.id} className="list-row"><span className="lr-main"><span className="lr-title">{x.name}</span><span className="lr-sub">{Math.round(x.seconds)}-second sample{d.default.voice === x.id ? ' · default' : ''}</span></span>
            {d.default.voice !== x.id && <button className="button small" onClick={() => void setDefault(x.id, d.default.pace)}>Make default</button>}
            <button className="icon-button" aria-label={`Delete ${x.name}`} title="Delete" onClick={() => void del(x.id, x.name)}><Trash2 size={16} /></button></div>)}</div>}
          {own.length < d.max ? <VoiceRecorder consentText={d.consentText} onSaved={() => void v.reload()} /> : <p className="hint">You have {d.max} voices. Delete one to add another.</p>}</>}</div></div>
}

// ---------------------------------------------------------------- topics
function NewTopic({ onCreated }: { onCreated?: () => void }) {
  const [title, setTitle] = useState(''), [domain, setDomain] = useState('general_education'), [notes, setNotes] = useState(''), [characterId, setCharacterId] = useState(''), [clipModel, setClipModel] = useState(''), [style, setStyle] = useState(''), [msg, setMsg] = useState(''), [busy, setBusy] = useState(false)
  const [voice, setVoice] = useState(''), [pace, setPace] = useState(''), [fmt, setFmt] = useState(''), [music, setMusic] = useState('')
  const chars = useData<AnyRecord>('/api/characters')
  const ready = chars.data?.allowed ? (chars.data.characters || []).filter((c: AnyRecord) => c.status === 'ready') : []
  const clips = useData<AnyRecord>('/api/clips')
  const submit = async (e: FormEvent) => { e.preventDefault(); if (busy) return; setBusy(true); try { await api('/api/topics', { body: { title, domain, notes, characterId: characterId || null, clipModel: clipModel || null, style: style || null, voice: voice || null, pace: pace || null, format: fmt || null, music: music || null } }); setTitle(''); setNotes(''); setStyle(''); setVoice(''); setPace(''); setFmt(''); setMusic(''); setMsg('Saved. It’s in your topic list.'); onCreated?.() } catch (e2) { setMsg((e2 as Error).message) } finally { setBusy(false) } }
  return <form className="form-stack" onSubmit={submit}><label>Topic or question<input value={title} minLength={8} maxLength={240} placeholder="Why does my car shake at 60 mph?" onChange={(e) => setTitle(e.target.value)} required /></label>
    <label>Topic type<select value={domain} onChange={(e) => setDomain(e.target.value)}>{DOMAINS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
    <FormatPicker value={fmt} onChange={setFmt} />
    {fmt === 'commentary' && <p className="hint">Add your footage when you make the video in the Studio.</p>}
    {ready.length > 0 && <label>Character <span className="optional">Optional</span><select value={characterId} onChange={(e) => setCharacterId(e.target.value)}><option value="">No character</option>{ready.map((c: AnyRecord) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>}
    {clips.data?.allowed && <label>AI video clips<select value={clipModel} onChange={(e) => setClipModel(e.target.value)}>{(clips.data.models || []).map((m: AnyRecord) => <option key={m.key} value={m.key === clips.data?.defaultModel ? '' : m.key}>{m.label}{m.unitsPerClip > 1 ? ` (uses ${m.unitsPerClip} clips from your allowance each)` : ''}</option>)}<option value="none">No clips (still images only)</option></select>
      <span className="hint">{clips.data.allowance.remaining} of {clips.data.allowance.limit} clips left this month. Up to {clips.data.maxClipsPerVideo} AI images per video are animated into {clips.data.models?.[0]?.seconds ?? 5}-second clips.</span></label>}
    <VoicePicker voice={voice} pace={pace} onVoice={setVoice} onPace={setPace} />
    <MusicPicker value={music} onChange={setMusic} />
    <StylePicker value={style} onChange={setStyle} />
    <label>Notes for the writer <span className="optional">Optional</span><textarea rows={3} value={notes} onChange={(e) => setNotes(e.target.value)} /></label><button className="button primary" disabled={busy}>Save topic</button>{msg && <p className="hint" role="status">{msg}</p>}</form>
}

const FORMAT_NAME: Record<string, string> = { list: 'top list', news: 'news', story: 'story', commentary: 'commentary' }
const TOPIC_STATUS: Record<string, [string, string]> = { ready: ['Not made yet', 'info'], in_production: ['Being made', 'live'], used: ['Made', 'ok'] }

function TopicsPage() {
  const topics = useData<AnyRecord[]>('/api/topics'), chars = useData<AnyRecord>('/api/characters')
  const names: Record<string, string> = Object.fromEntries((chars.data?.characters || []).map((c: AnyRecord) => [c.id, c.name]))
  const del = async (id: string) => { await api(`/api/topics/${id}`, { method: 'DELETE' }).catch((e) => alert((e as Error).message)); void topics.reload() }
  return <div className="page-stack"><PageHead title="Topics" sub="Save ideas for later. Pick one in the Studio, or press Make video next to it." />
    <div className="grid-side-l"><div className="panel"><h2>Save a topic</h2><NewTopic onCreated={topics.reload} /></div>
      <div className="panel"><div className="panel-head"><h2>Your topics</h2></div>
        {!topics.data ? <Loading error={topics.error} /> : !topics.data.length ? <Empty icon={<Lightbulb size={22} />} title="No topics yet"><p>Save questions your audience asks. Each one becomes a video.</p></Empty>
          : <div className="list">{topics.data.map((t) => { const [l, tone] = TOPIC_STATUS[t.status] || [t.status, '']
            const extras = [DOMAIN_LABEL[t.domain] || t.domain, t.detectedFormat && t.detectedFormat !== 'explainer' ? (FORMAT_NAME[t.detectedFormat] || t.detectedFormat) : '', t.characterId && names[t.characterId] ? `with ${names[t.characterId]}` : '', t.clipModel ? (t.clipModel === 'none' ? 'no clips' : `${t.clipModel} clips`) : '', t.style ? `${String(t.style).replace(/_/g, ' ')} look` : '', t.voice ? (String(t.voice).startsWith('clone:') ? 'your voice' : `${(String(t.voice).split(':')[1] || '').split('_')[1] || 'chosen'} voice`) : '', t.pace ? `${t.pace} pace` : '', t.music ? (t.music === 'none' ? 'no music' : t.music === 'auto' ? '' : `${t.music} music`) : ''].filter(Boolean).join(', ')
            return <div key={t.id} className="list-row"><span className="lr-main"><span className="lr-title" title={t.title}>{t.title}</span><span className="lr-sub">{extras}</span></span><span className={`pill ${tone}`}>{l}</span>
              {t.status === 'ready' && <><Link className="button small" to={`/app?topic=${t.id}`}><Sparkles size={14} /> Make video</Link><button className="icon-button" aria-label={`Delete ${t.title}`} title="Delete" onClick={() => void del(t.id)}><Trash2 size={16} /></button></>}</div> })}</div>}</div></div></div>
}

// ---------------------------------------------------------------- characters (Pro)
const STYLE_LABELS: Record<string, string> = { illustrated: 'Illustrated', cartoon: 'Cartoon', '3d': '3D animated', anime: 'Anime', realistic: 'Realistic' }

function CharactersPage() {
  const chars = useData<AnyRecord>('/api/characters', 4000)
  const [name, setName] = useState(''), [description, setDescription] = useState(''), [style, setStyle] = useState('illustrated'), [msg, setMsg] = useState(''), [busy, setBusy] = useState(false)
  const d = chars.data
  const head = <PageHead title="Characters" sub="Design a recurring host or mascot once. FaceFree draws it, then puts the same character into the AI scenes of every video you give it." />
  if (!d) return <div className="page-stack">{head}<Loading error={chars.error} /></div>
  const list: AnyRecord[] = d.characters || []
  const create = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setMsg('')
    try { await api('/api/characters', { body: { name, description, style } }); setName(''); setDescription(''); setMsg('Drawing your character. This takes about a minute.'); void chars.reload() }
    catch (e2) { setMsg((e2 as Error).message) } finally { setBusy(false) }
  }
  const act = async (path: string, method: string) => { try { await api(path, { method }) } catch (e) { alert((e as Error).message) } void chars.reload() }
  return <div className="page-stack">{head}
    {!d.allowed ? <div className="upsell"><span className="empty-icon"><Smile size={24} /></span><div><h2>Characters come with Pro</h2><p>{d.reason}</p></div><Link to="/app/settings" className="button primary">See plans</Link></div> : <div className="grid-side-l">
      <div className="panel"><h2>New character</h2>{list.length >= d.max ? <p className="hint">You have {d.max} characters, the most you can keep. Delete one to make another.</p> :
        <form className="form-stack" onSubmit={create}><label>Name<input value={name} minLength={2} maxLength={60} placeholder="Professor Pixel" onChange={(e) => setName(e.target.value)} required /></label>
          <label>Look and personality<textarea rows={4} value={description} minLength={10} maxLength={600} placeholder="A friendly robot teacher with a round teal body, big round glasses and a yellow bow tie" onChange={(e) => setDescription(e.target.value)} required /></label>
          <label>Style<select value={style} onChange={(e) => setStyle(e.target.value)}>{(d.styles || []).map((st: string) => <option key={st} value={st}>{STYLE_LABELS[st] || st}</option>)}</select></label>
          <span className="hint">Describe an original character, not a real person or an existing film or cartoon character. Drawing it uses one AI image from your plan’s AI budget.</span>
          <button className="button primary" disabled={busy}>{busy ? <LoaderCircle className="spin" size={15} /> : <Wand2 size={15} />} Draw character</button>{msg && <p className="hint" role="status">{msg}</p>}</form>}</div>
      <div className="panel"><h2>Your characters</h2>{!list.length ? <Empty icon={<Smile size={22} />} title="No characters yet"><p>Draw one on the left. To use it, pick it when you start a video.</p></Empty> :
        <><div className="character-grid">{list.map((c) => <div key={c.id} className="character-card">
          {c.imageUrl ? <img src={c.imageUrl} alt={c.name} /> : <div className="character-placeholder">{c.status === 'drawing' ? <><LoaderCircle className="spin" size={18} /> Drawing…</> : 'No image'}</div>}
          <b>{c.name}</b><small>{STYLE_LABELS[c.style] || c.style}</small>{c.message && <small>{c.message}</small>}
          <div className="character-actions">{c.status !== 'drawing' && <button className="button small" onClick={() => void act(`/api/characters/${c.id}/redraw`, 'POST')}><RefreshCw size={14} /> Redraw</button>}
            <button className="button small danger-quiet" onClick={() => { if (confirm(`Delete ${c.name}? Topics that use it go back to no character.`)) void act(`/api/characters/${c.id}`, 'DELETE') }}><Trash2 size={14} /> Delete</button></div></div>)}</div>
          <span className="hint">To use a character, open More options when you start a video.</span></>}</div></div>}</div>
}

// ---------------------------------------------------------------- Cartoon Studio add-on
const CARTOON_LOGO = '/assets/brand/cartoon-studio-512.webp'
const CartoonLogo = ({ size }: { size: number }) => <img className="addon-logo" src={CARTOON_LOGO} width={size} height={size} alt="FaceFree Cartoon Generator" />
const SPECIES_LABEL = (s?: string) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : 'Human')
const VOICE_LABEL = (v?: string) => (v || '').replace('kokoro:', '').replace(/^[ab][fm]_/, '').replace(/^./, (c) => c.toUpperCase())

async function buyAddon(key: string, setErr: (m: string) => void) {
  try { const r = await api(`/api/billing/addons/${key}/checkout`, { method: 'POST' }); window.location.href = r.url } catch (e) { setErr((e as Error).message) }
}

async function buyPack(key: string, setErr: (m: string) => void) {
  try { const r = await api(`/api/billing/packs/${key}/checkout`, { method: 'POST' }); window.location.href = r.url } catch (e) { setErr((e as Error).message) }
}

function dismissed(key: string): boolean { try { return localStorage.getItem(`ff_hide_${key}`) === '1' } catch { return false } }
function dismiss(key: string) { try { localStorage.setItem(`ff_hide_${key}`, '1') } catch { /* private mode */ } }

/** Studio prompts: upgrade after the free video, more videos when the month runs out, and the Cartoon Studio add-on. */
function GrowthPrompts({ usage, readyCount }: { usage?: AnyRecord; readyCount: number }) {
  const cfg = useConfig()
  const [err, setErr] = useState(''), [, redraw] = useState(0)
  if (!usage) return null
  const left = (usage.videoCreditsRemaining || 0) + (usage.bonusVideos || 0)
  const pack = (usage.packs || []).find((p: AnyRecord) => p.purchasable)
  const toons = (usage.addons || []).find((a: AnyRecord) => a.key === 'cartoons')
  const hide = (k: string) => { dismiss(k); redraw((n) => n + 1) }
  const out: ReactNode[] = []
  if (usage.plan === 'free_trial' && (readyCount > 0 || left === 0)) {
    out.push(<div key="up" className="panel upsell-card"><div><h2>{readyCount > 0 ? 'Your free video is ready. Keep going?' : 'You’ve used your free video'}</h2>
      <p className="hint">Plans start at {(cfg?.plans || []).find((p: AnyRecord) => p.key === 'starter')?.displayPrice || '$19/mo'} for 4 videos a month. Yearly billing gets you 2 months free.</p></div>
      <Link className="button primary" to="/app/settings/billing"><Sparkles size={15} /> See plans</Link></div>)
  } else if (usage.plan !== 'free_trial' && left === 0 && pack) {
    out.push(<div key="pack" className="panel upsell-card"><div><h2>Out of videos this month</h2><p className="hint">Get {pack.videos} more for {pack.displayPrice}. Extra videos never expire.</p></div>
      <button className="button primary" onClick={() => void buyPack(pack.key, setErr)}><Sparkles size={15} /> Buy {pack.videos} videos</button></div>)
  }
  if (cfg?.flags?.cartoons && toons && !toons.active && toons.planEligible && toons.purchasable && !dismissed('cartoon_upsell')) {
    out.push(<div key="toons" className="panel upsell-card"><CartoonLogo size={72} /><div><h2>New: Cartoon Studio</h2><p className="hint">Make animated cartoon episodes with your own cast and voices. {toons.displayPrice}, on top of your plan.</p></div>
      <div className="btn-row"><Link className="button primary" to="/app/cartoons">Take a look</Link><button className="button ghost small" onClick={() => hide('cartoon_upsell')}>Not now</button></div></div>)
  }
  return out.length ? <>{out}{err && <div className="error-box">{err}</div>}</> : null
}

function ReferralPanel() {
  const r = useData<AnyRecord>('/api/referral')
  const [copied, setCopied] = useState(false)
  if (!r.data) return <Loading error={r.error} />
  const d = r.data
  if (!d.bonusVideos) return null
  const copy = async () => { try { await navigator.clipboard.writeText(d.link); setCopied(true); setTimeout(() => setCopied(false), 2000) } catch { /* the field stays selectable */ } }
  return <div className="panel form-stack"><h2>Invite a friend, get {d.bonusVideos} free videos</h2>
    <p className="hint">When someone signs up with your link and subscribes, you both get {d.bonusVideos} extra videos.{d.maxRewards ? ` Up to ${d.maxRewards} friends.` : ''}</p>
    <div className="row"><input readOnly value={d.link} aria-label="Your invite link" onFocus={(e) => e.currentTarget.select()} /><button className="button" onClick={() => void copy()}><Copy size={15} /> {copied ? 'Copied' : 'Copy link'}</button></div>
    <p className="hint">{d.friendsSignedUp} signed up · {d.friendsRewarded} subscribed</p></div>
}

function CartoonsPage() {
  const data = useData<AnyRecord>('/api/cartoons')
  const [sel, setSel] = useState(''), [err, setErr] = useState('')
  const d = data.data
  const head = <PageHead title={<span className="addon-title"><CartoonLogo size={44} />Cartoons</span>} sub="Describe a show and its cast once. Each episode is written, voiced, animated and lands in Videos, ready to review and post." />
  if (!d) return <div className="page-stack">{head}<Loading error={data.error} /></div>
  const a = d.addon || {}, al = d.allowance || {}
  if (!d.allowed) return <div className="page-stack">{head}{err && <div className="error-box">{err}</div>}
    <div className="upsell"><CartoonLogo size={132} /><div><h2>Cartoon Studio add-on, {a.displayPrice}</h2>
      <p>{a.limits?.cartoon_episodes_per_month} animated episodes a month with your own characters, voices and music. Added to your current plan and billed separately; cancel any time in Manage billing.</p>
      {d.code !== 'ADDON' && <p className="hint">{d.reason}</p>}</div>
      {d.code === 'ADDON' && a.purchasable ? <button className="button primary" onClick={() => void buyAddon('cartoons', setErr)}><Sparkles size={15} /> Add Cartoon Studio</button>
        : <Link to="/app/settings" className="button primary">See plans</Link>}</div></div>
  const shows: AnyRecord[] = d.shows || []
  const current = shows.find((x) => x.id === sel)
  return <div className="page-stack">{head}
    <div className="facts"><div><span>Episodes this month</span><b>{al.used} used, {al.remaining} left</b></div><div><span>Shows</span><b>{shows.length}</b></div>
      <div><span>Add-on</span><b>{a.granted ? 'Included' : a.cancelAtPeriodEnd ? 'Ends this period' : 'Active'}</b></div></div>
    <div className="grid-side-l">
      <div className="panel">{current ? <EpisodeForm show={current} options={d.options} onBack={() => setSel('')} onChanged={() => void data.reload()} />
        : <NewShowForm options={d.options} onCreated={(id) => { setSel(id); void data.reload() }} />}</div>
      <div className="panel"><h2>Your shows</h2>{!shows.length ? <Empty icon={<Clapperboard size={22} />} title="No shows yet"><p>Create one on the left: a concept and up to four characters.</p></Empty> :
        <div className="character-grid">{shows.map((x) => <button key={x.id} className={`character-card ${x.id === sel ? 'active' : ''}`} onClick={() => setSel(x.id)} style={{ textAlign: 'left' }}>
          <b>{x.title}</b><small>{x.logline || x.concept}</small>
          <small>{(x.characters || []).map((c: AnyRecord) => `${c.name} (${SPECIES_LABEL(c.look?.species)})`).join(', ')}</small></button>)}</div>}</div></div></div>
}

function NewShowForm({ options, onCreated }: { options: AnyRecord; onCreated: (id: string) => void }) {
  const [title, setTitle] = useState(''), [concept, setConcept] = useState(''), [audience, setAudience] = useState('family'), [tone, setTone] = useState('comedic')
  const [cast, setCast] = useState<{ name: string; description: string }[]>([{ name: '', description: '' }, { name: '', description: '' }])
  const [busy, setBusy] = useState(false), [msg, setMsg] = useState('')
  const setChar = (i: number, k: 'name' | 'description', v: string) => setCast(cast.map((c, j) => (j === i ? { ...c, [k]: v } : c)))
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setMsg('')
    try {
      const r = await api('/api/cartoons/shows', { body: { title, concept, audience, tone: [tone], characters: cast.filter((c) => c.name.trim()) } })
      onCreated(r.id)
    } catch (e2) { setMsg((e2 as Error).message) } finally { setBusy(false) }
  }
  return <form className="form-stack" onSubmit={submit}><h2>New show</h2>
    <label>Show title<input value={title} maxLength={100} placeholder="Pip and Bolt" onChange={(e) => setTitle(e.target.value)} required /></label>
    <label>Concept<textarea rows={3} value={concept} minLength={10} maxLength={2000} placeholder="A nervous robot and a confident fox run a tiny bakery that gets very strange orders." onChange={(e) => setConcept(e.target.value)} required /></label>
    <label>Audience<select value={audience} onChange={(e) => setAudience(e.target.value)}>{Object.entries(options?.audiences || {}).map(([k, v]) => <option key={k} value={k}>{String(v)}</option>)}</select></label>
    <label>Tone<select value={tone} onChange={(e) => setTone(e.target.value)}>{(options?.tones || []).map((t: string) => <option key={t} value={t}>{t.charAt(0).toUpperCase() + t.slice(1)}</option>)}</select></label>
    <fieldset className="form-stack"><legend>Cast (1 to {options?.maxCast || 4})</legend>
      {cast.map((c, i) => <div key={i} className="form-stack"><input value={c.name} maxLength={24} placeholder={`Character ${i + 1} name`} onChange={(e) => setChar(i, 'name', e.target.value)} required={i === 0} />
        <input value={c.description} maxLength={600} placeholder="Who are they? e.g. a grumpy cat who loves jazz" onChange={(e) => setChar(i, 'description', e.target.value)} /></div>)}
      {cast.length < (options?.maxCast || 4) && <button type="button" className="button small" onClick={() => setCast([...cast, { name: '', description: '' }])}>Add a character</button>}</fieldset>
    <span className="hint">Characters can be people or cartoon animals (cat, dog, fox, bear, bunny, robot, alien and more): mention it in the description. Use original characters only.</span>
    <button className="button primary" disabled={busy}>{busy ? <LoaderCircle className="spin" size={15} /> : <Wand2 size={15} />} Create show</button>{msg && <p className="hint" role="status">{msg}</p>}</form>
}

function EpisodeForm({ show, options, onBack, onChanged }: { show: AnyRecord; options: AnyRecord; onBack: () => void; onChanged: () => void }) {
  const navigate = useNavigate()
  const detail = useData<AnyRecord>(`/api/cartoons/shows/${show.id}`, 15000)
  const [description, setDescription] = useState(''), [title, setTitle] = useState(''), [length, setLength] = useState('standard')
  const [busy, setBusy] = useState(false), [msg, setMsg] = useState(''), [rid] = useState(requestId())
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setMsg('')
    try { const j = await api('/api/cartoons/shows/' + show.id + '/episodes', { body: { description, title, length, requestId: rid } }); onChanged(); navigate(`/app/videos/${j.videoId}`) }
    catch (e2) { setMsg((e2 as Error).message) } finally { setBusy(false) }
  }
  const remove = async () => { if (!confirm(`Delete ${show.title}? Finished episodes stay in Videos.`)) return; try { await api(`/api/cartoons/shows/${show.id}`, { method: 'DELETE' }); onChanged(); onBack() } catch (e) { setMsg((e as Error).message) } }
  const eps: AnyRecord[] = detail.data?.episodes || []
  return <div className="form-stack"><button className="text-link" onClick={onBack}>← All shows</button><h2>{show.title}</h2>{show.logline && <p className="hint">{show.logline}</p>}
    <div className="facts">{(show.characters || []).map((c: AnyRecord) => <div key={c.name}><span>{SPECIES_LABEL(c.look?.species)} · voice {VOICE_LABEL(c.voice)}</span><b>{c.name}</b></div>)}</div>
    <form className="form-stack" onSubmit={submit}><h2>New episode</h2>
      <label>What happens?<textarea rows={4} value={description} minLength={4} maxLength={2000} placeholder="A customer orders a cake that has to float, and Pip tries helium." onChange={(e) => setDescription(e.target.value)} required /></label>
      <label>Title (optional)<input value={title} maxLength={100} onChange={(e) => setTitle(e.target.value)} /></label>
      <label>Length<select value={length} onChange={(e) => setLength(e.target.value)}>{(options?.lengths || ['short', 'standard']).map((l: string) => <option key={l} value={l}>{l === 'short' ? 'Short (about 45 seconds)' : 'Standard (about 1.5 minutes)'}</option>)}</select></label>
      <span className="hint">Uses one episode from this month’s Cartoon Studio allowance. Rendering takes about 10 minutes; you’ll get a notification when it’s ready.</span>
      <button className="button primary" disabled={busy}>{busy ? <LoaderCircle className="spin" size={15} /> : <Clapperboard size={15} />} Make episode</button>{msg && <p className="hint" role="status">{msg}</p>}</form>
    {eps.length > 0 && <><h2>Episodes</h2><div className="form-stack">{eps.map((e) => <Link key={e.id} className="text-link" to={e.videoId ? `/app/videos/${e.videoId}` : '#'}>{e.title || e.description.slice(0, 60)}</Link>)}</div></>}
    <div><button className="button small danger-quiet" onClick={() => void remove()}><Trash2 size={14} /> Delete show</button></div></div>
}

// ---------------------------------------------------------------- videos
const VIDEO_FILTERS: [string, string, (v: AnyRecord) => boolean][] = [['all', 'All', (v) => !v.archived], ['review', 'To review', (v) => needsReview(v) && !v.archived],
  ['approved', 'Approved', (v) => !v.archived && ((v.status === 'ready' && v.accepted) || v.status === 'approved')], ['posted', 'Posted', (v) => !v.archived && v.status === 'published'],
  ['making', 'In progress', (v) => !v.archived && ['generating', 'in_production', 'publishing'].includes(v.status)], ['archived', 'Archived', (v) => !!v.archived]]

function VideosPage() {
  const videos = useData<AnyRecord[]>('/api/videos', 8000)
  const [open, setOpen] = useState<AnyRecord | null>(null), [filter, setFilter] = useState('all'), [folder, setFolder] = useState('')
  const all = videos.data || []
  const fn = VIDEO_FILTERS.find(([k]) => k === filter)![2]
  const folders = [...new Set(all.map((v) => v.folder).filter(Boolean) as string[])].sort((a, b) => a.localeCompare(b, undefined, { sensitivity: 'base' }))
  useEffect(() => { if (folder && folder !== '-' && videos.data && !folders.includes(folder)) setFolder('') }, [videos.data])
  const inFolder = (v: AnyRecord) => !folder || (folder === '-' ? !v.folder : v.folder === folder)
  const shown = all.filter((v) => fn(v) && inFolder(v))
  const sel = useSelection(shown.map((v) => v.id))
  return <div className="page-stack"><PageHead title="Videos" sub="Everything you’ve made. Open one to watch, approve, download or post it."><Link className="button primary" to="/app"><Sparkles size={16} /> New video</Link></PageHead>
    {!videos.data ? <Loading error={videos.error} /> : !all.length ? <div className="panel"><Empty icon={<Film size={22} />} title="No videos yet"><p>Your finished videos show up here.</p><Link className="button primary" to="/app">Make your first video</Link></Empty></div> : <>
      <div className="tabs" role="tablist">{VIDEO_FILTERS.map(([k, l, f]) => { const n = all.filter((v) => f(v) && inFolder(v)).length; return (k === 'all' || k === filter || n > 0) && <button key={k} role="tab" aria-selected={filter === k} className={filter === k ? 'on' : ''} onClick={() => setFilter(k)}>{k === 'archived' && <Archive size={14} />}{l} <em>{n}</em></button> })}</div>
      {folders.length > 0 && <div className="folder-chips" role="group" aria-label="Folders"><button type="button" className={`chip ${!folder ? 'on' : ''}`} aria-pressed={!folder} onClick={() => setFolder('')}>All folders</button>
        {folders.map((f) => <button type="button" key={f} className={`chip ${folder === f ? 'on' : ''}`} aria-pressed={folder === f} onClick={() => setFolder(f)}><Folder size={14} /><span>{f}</span></button>)}
        <button type="button" className={`chip ${folder === '-' ? 'on' : ''}`} aria-pressed={folder === '-'} onClick={() => setFolder('-')}>No folder</button></div>}
      <div className="select-row"><SelectButton sel={sel} disabled={!shown.length} /></div>
      <BulkBar sel={sel} items={shown} onDone={() => void videos.reload()} />
      <div className="video-tiles">{shown.map((v) => <div key={v.id} className={`video-tile ${sel.on && sel.has(v.id) ? 'picked' : ''}`}><button type="button" className="vt-open" onClick={() => (sel.on ? sel.toggle(v.id) : setOpen(v))} title={v.title} aria-pressed={sel.on ? sel.has(v.id) : undefined}>
        <div className="vt-thumb">{v.thumbnailUrl ? <img src={v.thumbnailUrl} alt="" loading="lazy" /> : <Film size={26} />}<StatusPill video={v} />
          {v.durationSeconds ? <span className="vt-dur">{fmtDuration(v.durationSeconds)}</span> : null}{v.videoUrl !== null && ['ready', 'published', 'approved'].includes(v.status) && <span className="vt-play"><Play size={16} /></span>}</div>
        <div className="vt-body"><b>{v.title}</b><small>{new Date(v.createdAt).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })}{v.folder ? <> · <Folder size={12} className="vt-folder-icon" /> {v.folder}</> : null}</small></div></button>
        {sel.on ? <span className="vt-pick"><PickBox checked={sel.has(v.id)} onToggle={() => sel.toggle(v.id)} label={v.title} /></span> : <VideoActions video={v} onChange={() => void videos.reload()} />}</div>)}</div>
      {!shown.length && <p className="hint">{filter === 'archived' ? 'Nothing archived. Use a video’s ⋯ menu to archive it.' : 'No videos in this group.'}</p>}</>}
    {open && <VideoModal video={open} onClose={() => setOpen(null)} />}</div>
}

function VideoModal({ video, onClose }: { video: AnyRecord; onClose: () => void }) {
  const v = useData<AnyRecord>(`/api/videos/${video.id}`)
  useEffect(() => { const k = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }; window.addEventListener('keydown', k); return () => window.removeEventListener('keydown', k) }, [onClose])
  const d = v.data
  return <div className="modal-backdrop" onClick={onClose}><div className="video-modal" role="dialog" aria-modal="true" aria-label={video.title} onClick={(e) => e.stopPropagation()}>
    <div className="vm-head"><b>{video.title}</b><button type="button" className="icon-button" aria-label="Close" onClick={onClose} autoFocus><X size={18} /></button></div>
    {d?.videoUrl ? <StableVideo url={d.videoUrl} poster={d.thumbnailUrl || undefined} autoPlay /> : <div className="player-empty"><p>{v.error || (d ? 'This video isn’t ready to watch yet.' : 'Loading…')}</p></div>}
    <div className="vm-foot"><StatusPill video={video} /><Link className="button primary" to={`/app/videos/${video.id}`}>{needsReview(video) ? 'Review and approve' : 'Open video'}</Link></div></div></div>
}

const CATEGORIES: [string, string][] = [['27', 'Education'], ['28', 'Science & Technology'], ['26', 'Howto & Style'], ['2', 'Autos & Vehicles'], ['22', 'People & Blogs'],
  ['24', 'Entertainment'], ['25', 'News & Politics'], ['19', 'Travel & Events'], ['15', 'Pets & Animals'], ['17', 'Sports'], ['1', 'Film & Animation'], ['10', 'Music'], ['20', 'Gaming'], ['23', 'Comedy'], ['29', 'Nonprofits & Activism']]
const ATTEMPT_LABEL: Record<string, string> = { QUEUED: 'Waiting to upload', VALIDATING: 'Checking', UPLOADING: 'Uploading', PROCESSING: 'YouTube is processing', SCHEDULED: 'Scheduled',
  PUBLISHED: 'Posted', FAILED: 'Not posted', AMBIGUOUS: 'Uncertain: needs checking', CANCELED: 'Canceled' }

function DownloadPanel({ id }: { id: string }) {
  const p = useData<AnyRecord>(`/api/videos/${id}/package`)
  const [copied, setCopied] = useState('')
  const copy = async (label: string, text: string) => { try { await navigator.clipboard.writeText(text); setCopied(label) } catch { setCopied('') } }
  if (!p.data) return p.error ? <div className="error-box">{p.error}</div> : null
  const d = p.data
  const copyBtn = (label: string, text: string, word = 'Copy') => <button className="button small" disabled={!text} onClick={() => void copy(label, text)}>{copied === label ? <Check size={14} /> : <Copy size={14} />} {copied === label ? 'Copied' : word}</button>
  return <div className="panel download-panel"><div className="panel-head"><h2><Download size={18} /> Download for YouTube</h2></div>
    <p className="hint">Upload it yourself in YouTube Studio. No channel connection needed.</p>
    <div className="download-row">{d.videoDownloadUrl && <a className="button primary" href={d.videoDownloadUrl} download><Download size={15} /> Download MP4</a>}
      {d.thumbnailDownloadUrl && <a className="button" href={d.thumbnailDownloadUrl} download><Download size={15} /> Download thumbnail</a>}
      {d.captionsDownloadUrl && <a className="button" href={d.captionsDownloadUrl} download><Download size={15} /> Download captions</a>}</div>
    <label>Title<div className="copy-row"><input readOnly value={d.title} />{copyBtn('title', d.title)}</div></label>
    <label>Description<textarea readOnly rows={6} value={d.description} /><div>{copyBtn('description', d.description, 'Copy description')}</div></label>
    {!!d.tags?.length && <label>Tags<div className="copy-row"><input readOnly value={d.tags.join(', ')} />{copyBtn('tags', d.tags.join(', '))}</div></label>}
    {!!d.shorts?.length && <><h3>Shorts</h3><p className="hint">Vertical clips cut from this video, with large captions. Upload each one as its own video.</p>
      <div className="shorts-list">{d.shorts.map((sh: AnyRecord, i: number) => <div className="copy-row" key={i}><input readOnly value={sh.title} aria-label={`Short ${i + 1} title`} />
        {copyBtn(`short${i}`, sh.title)}{sh.downloadUrl && <a className="button small" href={sh.downloadUrl} download><Download size={14} /> Short {i + 1}</a>}</div>)}</div></>}
    <h3>How to upload</h3><ol className="upload-steps">{(d.steps || []).map((s: string) => <li key={s}>{s}</li>)}</ol>
    <span className="hint">Download links expire after a few minutes. Reload the page for fresh ones.</span></div>
}

/** Signed links change on every poll; swapping src would restart the player, so keep the first link until it fails (expired) and then resume on the newest one. */
function StableVideo({ url, poster, autoPlay, videoRef }: { url: string; poster?: string; autoPlay?: boolean; videoRef?: RefObject<HTMLVideoElement | null> }) {
  const [src, setSrc] = useState(url), [resumeAt, setResumeAt] = useState(0)
  const base = (u: string) => u.split('?')[0]
  useEffect(() => { if (base(url) !== base(src)) { setSrc(url); setResumeAt(0) } }, [url])
  const onError = (e: SyntheticEvent<HTMLVideoElement>) => { if (url !== src) { setResumeAt(e.currentTarget.currentTime); setSrc(url) } }
  // crossOrigin: the files host answers with CORS headers, so a paused frame can be drawn onto a canvas (thumbnail picker)
  return <video ref={videoRef} className="saas-video" controls autoPlay={autoPlay} playsInline crossOrigin="anonymous" src={src} poster={poster} onError={onError}
    onLoadedMetadata={(e) => { if (resumeAt) { e.currentTarget.currentTime = resumeAt; void e.currentTarget.play().catch(() => {}) } }} />
}

const MAX_THUMB_UPLOAD = 25 * 1024 * 1024

function ChannelChoice({ video, onChanged }: { video: AnyRecord; onChanged: () => void }) {
  const channels = useData<AnyRecord[]>('/api/channels')
  const connected = (channels.data || []).filter((c) => c.status === 'connected')
  const [pick, setPick] = useState(''), [err, setErr] = useState('')
  const current = connected.find((c) => c.id === video.channelId)
  const save = async (channelId: string) => { setErr(''); try { await api(`/api/videos/${video.id}/channel`, { body: { channelId } }); onChanged() } catch (e) { setErr((e as Error).message) } }
  if (!channels.data) return null
  if (!connected.length) return <div className="info-box">Posting needs a connected channel. <Link to="/app/channels" className="text-link">Connect one</Link>, or download the video and upload it yourself.</div>
  const value = pick || video.channelId || connected[0].id
  return <div className="channel-choice">Channel<div className="copy-row"><select value={value} onChange={(e) => setPick(e.target.value)} aria-label="Channel">{connected.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}</select>
    {(!current || value !== video.channelId) && <button className="button small" type="button" onClick={() => void save(value)}>Use this channel</button>}</div>
    {!current && <span className="hint">This video isn’t linked to a channel yet. Pick one, then press Use this channel.</span>}{err && <span className="hint">{err}</span>}</div>
}

/** Pick the thumbnail: grab the frame the player is paused on, upload an image, or go back to the rendered original. */
function ThumbnailPanel({ video, videoRef, onChanged }: { video: AnyRecord; videoRef: RefObject<HTMLVideoElement | null>; onChanged: () => void }) {
  const [busy, setBusy] = useState(''), [msg, setMsg] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)
  const save = async (blob: Blob, name: string, label: string) => {
    setBusy(label); setMsg('')
    try {
      const up = await api('/api/uploads?kind=image', { raw: blob, headers: { 'Content-Type': blob.type || 'application/octet-stream', 'x-file-name': name } })
      await api(`/api/videos/${video.id}/thumbnail`, { body: { uploadId: up.id } })
      setMsg('Thumbnail updated.'); onChanged()
    } catch (e) { setMsg((e as Error).message) } finally { setBusy('') }
  }
  const grab = () => {
    const el = videoRef.current
    if (!el || el.readyState < 2 || !el.videoWidth) { setMsg('Play the video, then pause it on the moment you want.'); return }
    el.pause()
    const canvas = document.createElement('canvas'); canvas.width = 1280; canvas.height = 720
    const ctx = canvas.getContext('2d')
    if (!ctx) { setMsg('Your browser cannot grab frames. Upload an image instead.'); return }
    const scale = Math.max(1280 / el.videoWidth, 720 / el.videoHeight), w = el.videoWidth * scale, h = el.videoHeight * scale
    ctx.drawImage(el, (1280 - w) / 2, (720 - h) / 2, w, h)
    try {
      canvas.toBlob((b) => { if (b) void save(b, 'frame.jpg', 'frame'); else setMsg('Could not grab that frame. Try again.') }, 'image/jpeg', 0.92)
    } catch { setMsg('Your browser blocked grabbing this frame. Take a screenshot and upload it instead.') }
  }
  const pick = (f: File | undefined) => {
    if (fileRef.current) fileRef.current.value = ''
    if (!f) return
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(f.type)) { setMsg('Choose a PNG, JPG or WebP image.'); return }
    if (f.size > MAX_THUMB_UPLOAD) { setMsg('That image is over 25 MB. Choose a smaller one.'); return }
    void save(f, f.name, 'upload')
  }
  const reset = async () => {
    setBusy('reset'); setMsg('')
    try { await api(`/api/videos/${video.id}/thumbnail`, { method: 'DELETE' }); setMsg('Back to the original thumbnail.'); onChanged() }
    catch (e) { setMsg((e as Error).message) } finally { setBusy('') }
  }
  return <div className="panel"><h2>Thumbnail</h2>
    <div className="thumb-row">{video.thumbnailUrl ? <img className="thumb-current" src={video.thumbnailUrl} alt="Current thumbnail" /> : <div className="thumb-current thumb-empty"><Film size={22} /></div>}
      <div className="thumb-actions">
        <button type="button" className="button" disabled={!!busy || !video.videoUrl} onClick={grab}>{busy === 'frame' ? <LoaderCircle size={15} className="spin" /> : <Camera size={15} />} Use the paused frame</button>
        <button type="button" className="button" disabled={!!busy} onClick={() => fileRef.current?.click()}>{busy === 'upload' ? <LoaderCircle size={15} className="spin" /> : <ImagePlus size={15} />} Upload an image</button>
        {video.customThumbnail && <button type="button" className="button ghost" disabled={!!busy} onClick={() => void reset()}><RotateCcw size={15} /> Use the original</button>}
        <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={(e) => pick(e.target.files?.[0])} />
      </div></div>
    <span className="hint">Pause the video on any moment and press Use the paused frame, or upload your own image. It is cropped to 16:9 (1280×720) for YouTube.</span>
    {msg && <p className="hint" role="status">{msg}</p>}</div>
}

type SceneDraft = { narration?: string; headline?: string; card?: string; picture?: string; removed?: boolean; reset?: boolean; file?: File }
const SCENE_OPEN = ['QUEUED', 'STARTING', 'NARRATION', 'RENDERING', 'QC']
const wordCount = (t: string) => t.trim().split(/\s+/).filter(Boolean).length

/** Edit Scene: change what a scene says or shows, then render the video again (no video credit; the edited video is approved again). */
function ScenesPanel({ video, videoRef, onRendered }: { video: AnyRecord; videoRef: RefObject<HTMLVideoElement | null>; onRendered: () => void }) {
  const [open, setOpen] = useState(false)
  const [poll, setPoll] = useState(0)
  const data = useData<AnyRecord>(open ? `/api/videos/${video.id}/scenes` : '', poll)
  const [drafts, setDrafts] = useState<Record<string, SceneDraft>>({}), [editing, setEditing] = useState(''), [busy, setBusy] = useState(false), [msg, setMsg] = useState('')
  const d = data.data
  const job = d?.job
  const running = !!job && SCENE_OPEN.includes(job.state)
  const wasRunning = useRef(false)
  useEffect(() => { setPoll(running ? 4000 : 0) }, [running])
  useEffect(() => {
    if (wasRunning.current && !running && job) {
      if (job.state === 'READY' && !job.snapshotOnly) { setDrafts({}); setEditing(''); setMsg('Your edited video is ready. Watch it, then approve it again.'); onRendered() }
      else if (job.state !== 'READY') setMsg(job.message || 'The changes could not be made. The video was left as it was.')
    }
    wasRunning.current = running
  }, [running, job?.state])
  const set = (id: string, patch: SceneDraft) => setDrafts((all) => ({ ...all, [id]: { ...all[id], ...patch, reset: false } }))
  const undo = (sc: AnyRecord) => setDrafts((all) => { const next = { ...all }; if (sc.edited) next[sc.id] = { reset: true }; else delete next[sc.id]; return next })
  const changed = Object.keys(drafts).length
  const seek = (t?: number | null) => { const el = videoRef.current; if (el && t != null) { el.currentTime = t; el.scrollIntoView({ behavior: 'smooth', block: 'center' }) } }
  const load = async () => { setMsg(''); try { await api(`/api/videos/${video.id}/scenes/load`, { body: { requestId: requestId() } }); void data.reload() } catch (e) { setMsg((e as Error).message) } }
  const save = async () => {
    if (!changed || !confirm(`Render the video again with ${changed} changed scene${changed === 1 ? '' : 's'}? It takes a while, and you approve the edited video again before posting it. This uses one of ${d?.editsLeft} edits left for this video, not a video credit.`)) return
    setBusy(true); setMsg('')
    try {
      const changes: AnyRecord[] = []
      for (const [id, dr] of Object.entries(drafts)) {
        if (dr.reset) { changes.push({ id, reset: true }); continue }
        const { file, ...rest } = dr
        const ch: AnyRecord = { id, ...rest }
        if (file) ch.imageUploadId = await uploadImage(file)
        changes.push(ch)
      }
      await api(`/api/videos/${video.id}/scenes`, { body: { requestId: requestId(), changes } })
      setEditing(''); void data.reload()
    } catch (e) { setMsg((e as Error).message) } finally { setBusy(false) }
  }
  if (!open) return <div className="panel scenes-panel"><h2>Edit scenes</h2><p className="hint">Change what a scene says or shows: the narration, the headline, the card text or the picture. Then FaceFree renders the video again.</p>
    <div><button type="button" className="button" onClick={() => setOpen(true)}><Clapperboard size={15} /> Edit scenes</button></div></div>
  const scenes: AnyRecord[] = d?.scenes || []
  const missingPicture = scenes.some((sc) => { const dr = drafts[sc.id]; return !!dr && !dr.reset && dr.picture === 'mine' && !dr.file && sc.picture !== 'mine' })
  return <div className="panel scenes-panel"><div className="scenes-head"><h2>Edit scenes</h2><button type="button" className="button ghost small" onClick={() => setOpen(false)} aria-label="Close the scene editor"><X size={15} /></button></div>
    {!d ? <Loading error={data.error} /> : <>
      {!d.editable && <div className="info-box">{d.reason}</div>}
      {running && <div className="info-box scenes-running"><LoaderCircle size={15} className="spin" /> {job.snapshotOnly ? 'Getting the scenes ready…' : `Rendering your changes: ${job.label}. This page updates by itself, and the current video stays until the new one is ready.`}</div>}
      {d.editable && !d.scenes && !running && <div className="form-stack"><p className="hint">This video was made before scene editing existed. Load its scenes first (free, takes a minute).</p><div><button type="button" className="button" onClick={() => void load()}><RefreshCw size={15} /> Load scenes</button></div></div>}
      {!!scenes.length && <>
        <p className="hint">{d.editsLeft} of {d.maxEdits} edits left for this video. Edits don’t use a video credit. Click a time to jump there in the player.</p>
        <ol className="scene-list">{scenes.map((sc) => {
          const dr = drafts[sc.id] || {}
          const val = (k: 'narration' | 'headline' | 'card') => (dr.reset ? undefined : dr[k]) ?? sc[k] ?? ''
          const pic = dr.reset ? 'auto' : dr.picture ?? sc.picture
          const removed = dr.reset ? false : dr.removed ?? sc.removed
          const isOpen = editing === sc.id
          const words = wordCount(val('narration'))
          return <li key={sc.id} className={`scene-row${removed ? ' removed' : ''}${drafts[sc.id] ? ' changed' : ''}`}>
            <div className="scene-top">
              <button type="button" className="scene-time" disabled={sc.start == null} onClick={() => seek(sc.start)} title="Jump to this scene"><Play size={12} /> {sc.start != null ? fmtDuration(sc.start) || '0:00' : `#${sc.n}`}</button>
              <div className="scene-sum"><b>{val('headline') || `Scene ${sc.n}`}</b><span className="hint">{[sc.chapter, removed ? 'removed' : drafts[sc.id] ? 'changed, not rendered yet' : sc.edited ? 'edited' : ''].filter(Boolean).join(' · ')}</span></div>
              {d.editable && !running && <button type="button" className="button small" onClick={() => setEditing(isOpen ? '' : sc.id)}>{isOpen ? 'Done' : 'Edit'}</button>}
            </div>
            {!isOpen && <p className="scene-narration">{val('narration')}</p>}
            {isOpen && <div className="form-stack scene-edit">
              <label>Narration <span className="optional">{words}/90 words</span><textarea rows={3} maxLength={700} value={val('narration')} onChange={(e) => set(sc.id, { narration: e.target.value })} /></label>
              <label>Headline <span className="optional">Up to 32 characters</span><input maxLength={32} value={val('headline')} onChange={(e) => set(sc.id, { headline: e.target.value })} /></label>
              {sc.cardEditable ? <label>Card text <span className="optional">Up to 72 characters</span><input maxLength={72} value={val('card')} onChange={(e) => set(sc.id, { card: e.target.value })} /></label>
                : <span className="hint">This scene shows a diagram, so its text can’t be changed here. You can show your own picture instead.</span>}
              <fieldset className="scene-pic"><legend>Picture</legend>
                <label className="check-line"><input type="radio" name={`pic-${sc.id}`} checked={pic === 'auto'} onChange={() => set(sc.id, { picture: 'auto', file: undefined })} /> FaceFree’s pick{sc.hasPicture ? '' : ' (this scene has none, so it shows the card)'}</label>
                <label className="check-line"><input type="radio" name={`pic-${sc.id}`} checked={pic === 'none'} onChange={() => set(sc.id, { picture: 'none', file: undefined })} /> No picture, just the card</label>
                <label className="check-line"><input type="radio" name={`pic-${sc.id}`} checked={pic === 'mine'} onChange={() => set(sc.id, { picture: 'mine' })} /> My own picture</label>
                {pic === 'mine' && <input type="file" accept="image/png,image/jpeg,image/webp" onChange={(e) => {
                  const f = e.target.files?.[0]; if (!f) return
                  if (!['image/png', 'image/jpeg', 'image/webp'].includes(f.type)) { setMsg('Choose a PNG, JPG or WebP image.'); return }
                  if (f.size > MAX_THUMB_UPLOAD) { setMsg('That image is over 25 MB. Choose a smaller one.'); return }
                  set(sc.id, { picture: 'mine', file: f })
                }} />}
                {pic === 'mine' && !dr.file && sc.picture !== 'mine' && <span className="hint">Choose the image to show in this scene.</span>}
                <span className="hint">Only use pictures you own or have the rights to.</span>
              </fieldset>
              <div className="btn-row">
                <button type="button" className={`button small${removed ? '' : ' danger'}`} onClick={() => set(sc.id, { removed: !removed })}>{removed ? <><RotateCcw size={14} /> Keep this scene</> : <><Trash2 size={14} /> Remove this scene</>}</button>
                {(drafts[sc.id] || sc.edited) && <button type="button" className="button small ghost" onClick={() => undo(sc)}><RotateCcw size={14} /> Put back the original</button>}
              </div>
            </div>}
          </li>
        })}</ol>
        {d.editable && <div className="scenes-save"><span className="hint">{changed ? `${changed} scene${changed === 1 ? '' : 's'} changed.` : 'No changes yet.'} Only changed scenes get new narration.</span>
          <div className="btn-row">{changed > 0 && <button type="button" className="button ghost" disabled={busy} onClick={() => { setDrafts({}); setEditing('') }}>Discard</button>}
            <button type="button" className="button primary" disabled={!changed || busy || running || !d.editsLeft || missingPicture} onClick={() => void save()}>{busy ? <LoaderCircle size={15} className="spin" /> : <Wand2 size={15} />} Render with changes</button></div></div>}
      </>}
      {msg && <p className="hint" role="status">{msg}</p>}
    </>}
  </div>
}

function VideoProgress({ d, yt }: { d: AnyRecord; yt: boolean }) {
  const made = ['ready', 'approved', 'publishing', 'published', 'publish_unknown'].includes(d.status)
  const approved = d.accepted || ['publishing', 'published'].includes(d.status)
  const posted = d.status === 'published'
  const steps: [string, boolean][] = [['Made', made], ['Approved', approved], [yt ? 'Posted' : 'Downloaded and uploaded by you', posted]]
  const cur = steps.findIndex(([, ok]) => !ok)
  return <ol className="progress-steps" aria-label="Video progress">{steps.map(([l, ok], i) => <li key={l} className={ok ? 'done' : i === cur ? 'cur' : ''} aria-current={i === cur ? 'step' : undefined}><span className="dot">{ok ? <Check size={14} /> : i + 1}</span>{l}</li>)}</ol>
}

function VideoPage({ onChange }: { onChange?: () => void }) {
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const v = useData<AnyRecord>(`/api/videos/${id}`, 5000)
  const yt = useYouTubeConnect()
  const cfg = useConfig()
  const playerRef = useRef<HTMLVideoElement>(null)
  const attempts = useData<AnyRecord[]>(`/api/videos/${id}/publish-attempts`, 5000)
  const [form, setForm] = useState({ title: '', description: '', tags: '', categoryId: '27', visibility: 'private', when: 'now', publishAt: '',
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC', containsSyntheticMedia: true })
  const [msg, setMsg] = useState(''), [watched, setWatched] = useState(false), [checklist, setChecklist] = useState<AnyRecord | null>(null)
  useEffect(() => { if (v.data && !form.title) setForm((f) => ({ ...f, title: v.data!.title?.slice(0, 100) || '' })) }, [v.data])
  if (!v.data) return <div className="page-stack"><Link to="/app/videos" className="back-link">← Videos</Link><Loading error={v.error} /></div>
  const body = () => ({ title: form.title, description: form.description, tags: form.tags.split(',').map((t) => t.trim()).filter(Boolean), categoryId: form.categoryId,
    visibility: form.visibility, publishAt: form.when === 'schedule' ? form.publishAt : null, timezone: form.timezone, containsSyntheticMedia: form.containsSyntheticMedia, requestId: requestId() })
  const approve = async () => { try { const r = await api(`/api/videos/${id}/approve`, { method: 'POST' }); if (r.autopostMessage) setMsg(r.autopostMessage); void v.reload(); onChange?.() } catch (e) { setMsg((e as Error).message) } }
  const check = async () => { try { setChecklist(await api(`/api/videos/${id}/publish/check`, { body: body() })) } catch (e) { setMsg((e as Error).message) } }
  const post = async () => {
    try { const r = await api(`/api/videos/${id}/publish`, { body: body() }); setMsg(r.privateLock ? `Uploading as Private. ${r.privateLockNote}` : form.when === 'schedule' ? 'Uploading as Private; it goes live at the scheduled time.' : 'Posting… you can leave this page.'); setChecklist(null); void v.reload(); void attempts.reload() }
    catch (e) { setMsg((e as Error).message) }
  }
  const reconcile = async (a: AnyRecord, action: string, youtubeVideoId?: string) => {
    try { const r = await api(`/api/publish-attempts/${a.id}/reconcile`, { body: { action, youtubeVideoId } }); setMsg(r.message || (r.result === 'linked' ? 'Found it on YouTube and linked it.' : 'Updated.')); void v.reload(); void attempts.reload() }
    catch (e) { setMsg((e as Error).message) }
  }
  const cancel = async (a: AnyRecord) => { try { await api(`/api/publish-attempts/${a.id}/cancel`, { method: 'POST' }); void v.reload(); void attempts.reload() } catch (e) { setMsg((e as Error).message) } }
  const d = v.data
  const notReady = d.status === 'generating' || d.status === 'in_production' ? 'This video is still being made. This page updates by itself, and we’ll email you when it’s ready.'
    : d.status === 'needs_attention' || d.status === 'failed' ? 'This video stopped before it was finished. Go to the Studio to try again or drop it.' : 'This video isn’t ready to watch yet.'
  return <div className="page-stack"><Link to="/app/videos" className="back-link">← Videos</Link>
    <div className="video-hero"><div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}><StatusPill video={d} />{d.durationSeconds ? <span className="hint">{fmtDuration(d.durationSeconds)} long</span> : null}{d.folder ? <span className="hint"><Folder size={13} className="vt-folder-icon" /> {d.folder}</span> : null}{d.archived ? <span className="pill">Archived</span> : null}
      <span className="hero-actions"><VideoActions video={d} onChange={() => { void v.reload(); onChange?.() }} onDeleted={() => navigate('/app/videos')} /></span></div><h1>{d.title}</h1><VideoProgress d={d} yt={yt} /></div>
    <div className="ready-layout"><div className="ready-main"><div className="player-card">{d.videoUrl ? <StableVideo url={d.videoUrl} poster={d.thumbnailUrl || undefined} videoRef={playerRef} /> : <div className="player-empty"><div><Film size={28} /><p>{notReady}</p></div></div>}</div>
      {d.status === 'ready' && d.videoUrl && <ThumbnailPanel video={d} videoRef={playerRef} onChanged={() => void v.reload()} />}
      {d.status === 'ready' && d.videoUrl && <ScenesPanel video={d} videoRef={playerRef} onRendered={() => { void v.reload(); onChange?.() }} />}
      {d.accepted && ['ready', 'published'].includes(d.status) && <DownloadPanel id={id} />}</div>
      <div className="panel action-panel"><h2>{d.status === 'published' ? 'Posted to YouTube' : d.status === 'ready' ? (d.accepted ? (yt ? 'Post to YouTube' : 'Approved') : 'Review this video') : d.status === 'publish_unknown' ? 'Upload uncertain' : videoStatus(d)[0]}</h2>
        {d.status === 'published' && <p>It’s on YouTube. <a className="text-link" href={`https://youtu.be/${d.youtubeVideoId}`} target="_blank" rel="noreferrer"><Youtube size={15} /> View on YouTube</a></p>}
        {d.status === 'publish_unknown' && <div className="warn-box">YouTube did not confirm the last upload. Use the buttons under Uploads to check before posting again. It is never retried automatically.</div>}
        {d.status === 'ready' && !d.accepted && <div className="approve-box"><p className="hint">Watch the whole video first. AI can get facts wrong, and you’re responsible for what you post.</p>
          <label className="check-line"><input type="checkbox" checked={watched} onChange={(e) => setWatched(e.target.checked)} /> I watched this video and it is ready to post.</label>
          <button className="button primary large block" disabled={!watched} onClick={() => void approve()}><Check size={18} /> Approve video</button></div>}
        {d.status === 'ready' && d.accepted && !yt && <p className="hint">Download it and upload it in YouTube Studio. Everything you need is in the download section.</p>}
        {d.status === 'ready' && d.accepted && yt && <div className="form-stack"><label>Title<input value={form.title} maxLength={100} onChange={(e) => setForm({ ...form, title: e.target.value })} /></label>
          <label>Description <span className="optional">Optional</span><textarea rows={3} maxLength={5000} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></label>
          <label>Tags <span className="optional">Separate with commas</span><input value={form.tags} onChange={(e) => setForm({ ...form, tags: e.target.value })} /></label>
          <div className="form-two"><label>Category<select value={form.categoryId} onChange={(e) => setForm({ ...form, categoryId: e.target.value })}>{CATEGORIES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
            <label>Visibility<select value={form.visibility} onChange={(e) => setForm({ ...form, visibility: e.target.value })}><option value="private">Private</option><option value="unlisted">Unlisted</option><option value="public">Public</option></select></label></div>
          {cfg?.youtubePrivateLock && <div className="info-box">Uploads arrive on YouTube as <b>Private</b> while FaceFree finishes Google’s YouTube review. Make the video public, or schedule it, in YouTube Studio.</div>}
          <label>When<select value={form.when} onChange={(e) => setForm({ ...form, when: e.target.value })}><option value="now">Post now</option><option value="schedule">Schedule for later</option></select></label>
          {form.when === 'schedule' && <><div className="form-two"><label>Date and time<input type="datetime-local" value={form.publishAt} onChange={(e) => setForm({ ...form, publishAt: e.target.value })} /></label>
            <label>Timezone<input value={form.timezone} onChange={(e) => setForm({ ...form, timezone: e.target.value })} /></label></div><span className="hint">Scheduled videos upload as Private and go live at that time.</span></>}
          <label className="check-line"><input type="checkbox" checked={form.containsSyntheticMedia} onChange={(e) => setForm({ ...form, containsSyntheticMedia: e.target.checked })} /> Contains altered or synthetic content (AI narration or visuals). This is declared to YouTube.</label>
          <ChannelChoice video={d} onChanged={() => { setChecklist(null); void v.reload() }} />
          <button className="button" onClick={() => void check()}><ShieldCheck size={15} /> Check before posting</button>
          {checklist && <ul className="checklist">{checklist.items.map((i: AnyRecord) => <li key={i.key} className={i.ok ? 'ok' : 'bad'}>{i.ok ? <Check size={14} /> : <X size={14} />} <span>{i.label}{i.detail ? `: ${i.detail}` : ''}</span></li>)}</ul>}
          <button className="post-button" disabled={!d.channelId || (checklist !== null && !checklist.ready)} onClick={() => void post()}><Youtube size={18} /> {form.when === 'schedule' ? 'Schedule on YouTube' : 'Post to YouTube'}</button></div>}
        {!['ready', 'published', 'publish_unknown'].includes(d.status) && <p className="hint">{notReady}</p>}
        {msg && <div className="info-box" role="status">{msg}</div>}
        {!!attempts.data?.length && <><h3>Uploads</h3>{attempts.data.map((a) => <div key={a.id} className="attempt"><div className="attempt-head"><b>{ATTEMPT_LABEL[a.state] || a.state}</b><em>{new Date(a.createdAt).toLocaleString()}</em></div>
          {a.publishAt && <span className="hint">Goes live {new Date(a.publishAt).toLocaleString()}</span>}{a.youtubeVideoId && <span className="hint">YouTube id <code>{a.youtubeVideoId}</code></span>}
          {a.diagnostic && <p className="hint">{a.diagnostic}</p>}{a.reconciliation && <p className="hint">{a.reconciliation}</p>}
          {a.state === 'AMBIGUOUS' && <div className="btn-row"><button className="button small" onClick={() => void reconcile(a, 'check')}>Check YouTube</button>
            <button className="button small" onClick={() => { const yid = prompt('YouTube video id (from YouTube Studio)'); if (yid) void reconcile(a, 'link', yid.trim()) }}>Link video id</button>
            <button className="button small danger" onClick={() => { if (confirm('Only choose this after checking YouTube Studio: the video is NOT on your channel. A new upload can then be started.')) void reconcile(a, 'not_uploaded') }}>It was not uploaded</button></div>}
          {a.state === 'PROCESSING' && <div><button className="button small" onClick={() => void reconcile(a, 'refresh')}>Refresh status</button></div>}
          {a.canCancel && <div><button className="button small" onClick={() => void cancel(a)}>Cancel upload</button></div>}</div>)}</>}
      </div></div></div>
}

// ---------------------------------------------------------------- automation
const DAYS = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN']
const STRATS: Record<string, string> = { MANUAL_QUEUE: 'Your saved topics', MIXED: 'Saved topics first, then discovered topics', AUTO_DISCOVERY: 'Discovered topics' }
const SLOT_LABEL: Record<string, string> = { queued: 'Made', skipped: 'Skipped', missed: 'Missed' }
const VIDEO_LABEL: Record<string, string> = { generating: 'Being made', ready: 'Ready', publishing: 'Uploading', published: 'Posted', needs_attention: 'Needs attention',
  failed: 'Failed', publish_unknown: 'Upload uncertain' }
const fmtWhen = (iso: string, timeZone?: string) => { const o: Intl.DateTimeFormatOptions = { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }; try { return new Date(iso).toLocaleString(undefined, { ...o, timeZone }) } catch { return new Date(iso).toLocaleString(undefined, o) } }
const zones = (): string[] => { try { return (Intl as unknown as { supportedValuesOf: (k: string) => string[] }).supportedValuesOf('timeZone') } catch { return [] } }

function AutomationPage() {
  const a = useData<AnyRecord>('/api/automation', 15000), channels = useData<AnyRecord[]>('/api/channels')
  const [msg, setMsg] = useState('')
  const names: Record<string, string> = Object.fromEntries((channels.data || []).map((c) => [c.id, c.title]))
  const warning: string = a.data?.autoPublishWarning || ''
  const call = async (path: string, init: Parameters<typeof api>[1]) => { setMsg(''); try { await api(path, init) } catch (e) { setMsg((e as Error).message) } void a.reload() }
  const toggle = (p: AnyRecord) => {
    if (!p.enabled && p.bufferWarning && !confirm(p.bufferWarning)) return
    void call(`/api/automation/${p.id}/enabled`, { body: { enabled: !p.enabled, acknowledgeBufferWarning: !!p.bufferWarning } })
  }
  const setAuto = (p: AnyRecord, on: boolean) => { if (on && !confirm(warning)) return; void call(`/api/automation/${p.id}`, { method: 'PATCH', body: { autoPublish: on, acknowledgeAutoPublish: on } }) }
  const remove = (p: AnyRecord) => { if (confirm(`Delete the schedule “${p.name}”? Videos already made are kept.`)) void call(`/api/automation/${p.id}`, { method: 'DELETE' }) }
  const allowed = a.data?.allowed
  const profiles: AnyRecord[] = a.data?.profiles || []
  return <div className="page-stack"><PageHead title="Schedules" sub="Pick the days and time. FaceFree makes each video ahead of time from your topics and posts it to your channel on schedule." />
    {allowed && !allowed.ok && <div className="upsell"><span className="empty-icon"><CalendarClock size={24} /></span><div><h2>Schedules aren’t on your plan</h2><p>{allowed.reason}</p></div><Link to="/app/settings" className="button primary">See plans</Link></div>}
    {msg && <div className="warn-box">{msg}</div>}
    {!a.data && <Loading error={a.error} />}
    <div className="grid-side"><div className="page-stack">
      {a.data && !profiles.length && <div className="panel"><Empty icon={<CalendarClock size={22} />} title="No schedules yet"><p>Schedules are optional and start switched off.</p></Empty></div>}
      {profiles.map((p) => <div key={p.id} className="panel schedule-card">
        <div className="schedule-head"><div><h2>{p.name}</h2><p className="hint">{names[p.channelId] || 'Channel'}: {p.schedule.weekdays.map((d: string) => d[0] + d.slice(1).toLowerCase()).join(', ')} at {p.schedule.publish_time} ({p.schedule.timezone}). Topics from {(STRATS[p.topicStrategy] || p.topicStrategy).toLowerCase()}.</p></div>
          <button type="button" className={`switch ${p.enabled ? 'on' : ''}`} role="switch" aria-checked={p.enabled} onClick={() => toggle(p)}><span />{p.enabled ? 'On' : 'Off'}</button></div>
        <label className="field">When a video is ready<select value={p.autoPublish ? 'auto' : 'wait'} onChange={(e) => setAuto(p, e.target.value === 'auto')}>
          <option value="wait">Wait for my approval, then post on schedule</option><option value="auto">Post automatically on schedule</option></select>
          <span className="hint">{p.autoPublish ? 'Uploads as Private as soon as it is ready and goes public at the scheduled time.' : 'You get an email when it is ready. Approve it and it posts at the scheduled time.'}</span></label>
        {p.statusReason && <div className="warn-box">{p.statusReason}</div>}
        {p.enabled && !!p.upcoming?.length && <div><div className="sub-label">Next posts</div><div className="when-chips">{p.upcoming.map((u: string) => <span key={u} className="when-chip">{fmtWhen(u, p.schedule.timezone)}</span>)}</div></div>}
        {!!p.recent?.length && <div><div className="sub-label">Recent</div><div className="list">{p.recent.map((r: AnyRecord) => <div key={r.publishAt} className="list-row">
          <span className="lr-main"><span className="lr-sub">{fmtWhen(r.publishAt, p.schedule.timezone)}</span>{r.videoId ? <Link to={`/app/videos/${r.videoId}`} className="lr-title">{r.videoTitle}</Link> : <span className="lr-title">{r.reason || SLOT_LABEL[r.status]}</span>}</span>
          <span className="pill plain">{r.videoId ? (r.videoStatus === 'published' && new Date(r.publishAt) > new Date() ? 'Scheduled on YouTube' : VIDEO_LABEL[r.videoStatus] || r.videoStatus) : SLOT_LABEL[r.status] || r.status}</span></div>)}</div></div>}
        <div className="job-actions"><button type="button" className="button small danger-quiet" onClick={() => remove(p)}><Trash2 size={14} /> Delete schedule</button></div></div>)}
    </div>{allowed?.ok && <NewSchedule channels={(channels.data || []).filter((c) => c.status === 'connected')} warning={warning} onSaved={(m) => { setMsg(''); void a.reload(); if (m) setMsg(m) }} />}</div></div>
}

function NewSchedule({ channels, warning, onSaved }: { channels: AnyRecord[]; warning: string; onSaved: (msg?: string) => void }) {
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  const [form, setForm] = useState({ channelId: '', name: '', weekdays: ['MON', 'WED', 'FRI'], publishTime: '09:00', timezone: tz, productionLeadHours: 24,
    topicStrategy: 'MANUAL_QUEUE', readyBuffer: 0, autoPublish: false })
  const [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const set = (k: string, v: unknown) => setForm((f) => ({ ...f, [k]: v }))
  const save = async (e: FormEvent) => {
    e.preventDefault(); setErr('')
    if (form.autoPublish && !confirm(warning)) return
    setBusy(true)
    try { await api('/api/automation', { body: { ...form, acknowledgeAutoPublish: form.autoPublish } }); setForm((f) => ({ ...f, name: '' })); onSaved('Schedule saved. It is off: switch it on when you are ready.') }
    catch (e2) { setErr((e2 as Error).message) } finally { setBusy(false) }
  }
  if (!channels.length) return <div className="panel"><h2>New schedule</h2><Empty icon={<Youtube size={22} />} title="Connect a channel first"><p>Schedules post to a connected YouTube channel.</p><Link to="/app/channels" className="button primary">Connect a channel</Link></Empty></div>
  return <form className="panel form-stack" onSubmit={save}><h2>New schedule</h2>
    <label>Name<input value={form.name} minLength={2} maxLength={120} placeholder="Weekday explainers" onChange={(e) => set('name', e.target.value)} required /></label>
    <label>Channel<select value={form.channelId} onChange={(e) => set('channelId', e.target.value)} required><option value="">Choose a channel</option>{channels.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}</select></label>
    <div className="field"><span>Post on</span><div className="day-row">{DAYS.map((d) => <button type="button" key={d} className={form.weekdays.includes(d) ? 'on' : ''} aria-pressed={form.weekdays.includes(d)}
      onClick={() => set('weekdays', form.weekdays.includes(d) ? form.weekdays.filter((x) => x !== d) : [...form.weekdays, d])}>{d[0] + d.slice(1, 3).toLowerCase()}</button>)}</div></div>
    <div className="form-two"><label>Time<input type="time" value={form.publishTime} onChange={(e) => set('publishTime', e.target.value)} required /></label>
      <label>Timezone<input list="tz-list" value={form.timezone} onChange={(e) => set('timezone', e.target.value)} required /><datalist id="tz-list">{zones().map((z) => <option key={z} value={z} />)}</datalist></label></div>
    <label>When a video is ready<select value={form.autoPublish ? 'auto' : 'wait'} onChange={(e) => set('autoPublish', e.target.value === 'auto')}>
      <option value="wait">Wait for my approval, then post on schedule</option><option value="auto">Post automatically on schedule</option></select></label>
    {form.autoPublish && <div className="warn-box">{warning}</div>}
    <label>Topics come from<select value={form.topicStrategy} onChange={(e) => set('topicStrategy', e.target.value)}>{Object.entries(STRATS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
    <details className="advanced"><summary>Advanced</summary>
      <label>Start making each video (hours before it posts)<input type="number" min={1} max={168} value={form.productionLeadHours} onChange={(e) => set('productionLeadHours', Number(e.target.value))} /></label>
      <span className="hint">A video takes about 40 minutes to make. 24 hours leaves time to review it.</span>
      <label>Videos made ahead <span className="optional">Default 0</span><input type="number" min={0} max={3} value={form.readyBuffer} onChange={(e) => set('readyBuffer', Number(e.target.value))} /></label>
      {form.readyBuffer > 0 && <div className="warn-box">With {form.readyBuffer} made ahead, switching this on starts making the next {form.readyBuffer} video(s) right away, each using a credit.</div>}</details>
    <span className="hint">Each scheduled video uses one video credit. If you run out of credits or topics, that post is skipped and you get an email.</span>
    <button className="button primary" disabled={busy || !form.weekdays.length}>{busy ? <LoaderCircle className="spin" size={15} /> : <CalendarClock size={15} />} Save schedule</button>{err && <div className="error-box">{err}</div>}</form>
}

// ---------------------------------------------------------------- series: a run of videos on one theme
type Often = 'day1' | 'day2' | 'day3' | 'other' | 'week' | 'days'
const OFTEN: [Often, string][] = [['day1', 'Once a day'], ['day2', 'Twice a day'], ['day3', 'Three times a day'], ['other', 'Every other day'], ['week', 'Once a week'], ['days', 'On days I choose']]
const DEFAULT_TIMES = ['09:00', '17:00', '21:00']
const dayName = (d: string) => d[0] + d.slice(1, 3).toLowerCase()

function seriesSchedule(often: Often, times: string[], days: string[], timezone: string) {
  const n = often === 'day2' ? 2 : often === 'day3' ? 3 : 1
  const publishTimes = times.slice(0, n)
  if (often === 'other') return { frequency: 'every_n_days', everyNDays: 2, publishTimes, timezone }
  if (often === 'week' || often === 'days') return { frequency: 'weekdays', weekdays: often === 'week' ? days.slice(0, 1) : days, publishTimes, timezone }
  return { frequency: 'daily', publishTimes, timezone }
}

/** "Twice a day at 09:00 and 17:00" from a stored schedule. */
function describeSchedule(sc: AnyRecord): string {
  const times: string[] = sc.publish_times || [sc.publish_time], at = ` at ${times.join(times.length > 2 ? ', ' : ' and ')}`
  const per = times.length === 1 ? 'Once' : times.length === 2 ? 'Twice' : `${times.length} times`
  if (sc.frequency_type === 'every_n_days') return `Every ${sc.every_n_days === 2 ? 'other' : sc.every_n_days} day${sc.every_n_days === 2 ? '' : 's'}${at}`
  if (sc.frequency_type === 'weekdays') return `${sc.weekdays.length === 1 ? `${per} a week, ${dayName(sc.weekdays[0])}` : sc.weekdays.map(dayName).join(', ')}${at}`
  return `${per} a day${at}`
}

async function uploadImage(file: File): Promise<string> {
  const up = await api('/api/uploads?kind=image', { raw: file, headers: { 'Content-Type': file.type || 'application/octet-stream', 'x-file-name': file.name } })
  return up.id
}

function SeriesPage() {
  const d = useData<AnyRecord>('/api/series', 15000), channels = useData<AnyRecord[]>('/api/channels')
  const [msg, setMsg] = useState('')
  const names: Record<string, string> = Object.fromEntries((channels.data || []).map((c) => [c.id, c.title]))
  const allowed = d.data?.allowed, list: AnyRecord[] = d.data?.series || []
  return <div className="page-stack"><PageHead title="Series" sub="Pick a topic and FaceFree plans and makes a whole series of videos on it, then posts them to your channel on your schedule." />
    {allowed && !allowed.ok && !list.length && <div className="upsell"><span className="empty-icon"><Layers size={24} /></span><div><h2>Series come with Creator and Pro</h2><p>{allowed.code === 'PLAN' ? 'Upgrade to Creator or Pro to have FaceFree plan, make and post a whole series of videos for you on a schedule.' : allowed.reason}</p></div><Link to="/app/settings" className="button primary">See plans</Link></div>}
    {msg && <div className="info-box">{msg}</div>}
    {!d.data && <Loading error={d.error} />}
    <div className="grid-side"><div className="page-stack">
      {d.data && !list.length && <div className="panel"><Empty icon={<Layers size={22} />} title="No series yet"><p>Start one on the right. Each video uses one video credit.</p></Empty></div>}
      {list.map((x) => <SeriesCard key={x.id} s={x} channel={names[x.channelId]} warning={d.data?.autoPublishWarning || ''} onChange={(m) => { setMsg(m || ''); void d.reload() }} />)}
    </div>{allowed?.ok && <NewSeries channels={(channels.data || []).filter((c) => c.status === 'connected')} warning={d.data?.autoPublishWarning || ''}
      defaultTitle={d.data?.defaultTitleTemplate || '{series} #{n}: {topic}'} onSaved={(m) => { setMsg(m); void d.reload() }} />}</div></div>
}

function SeriesCard({ s, channel, warning, onChange }: { s: AnyRecord; channel?: string; warning: string; onChange: (msg?: string) => void }) {
  const [err, setErr] = useState(''), [edit, setEdit] = useState(false)
  const call = async (path: string, init: Parameters<typeof api>[1], ok?: string) => { setErr(''); try { await api(path, init); onChange(ok) } catch (e) { setErr((e as Error).message) } }
  const toggle = () => void call(`/api/automation/${s.id}/enabled`, { body: { enabled: !s.enabled } }, s.enabled ? `“${s.name}” is stopped. Videos already being made still finish.` : `“${s.name}” is running.`)
  const setAuto = (on: boolean) => { if (on && !confirm(warning)) return; void call(`/api/series/${s.id}`, { method: 'PATCH', body: { autoPublish: on, acknowledgeAutoPublish: on } }) }
  const remove = () => { if (confirm(`Delete the series “${s.name}”? Videos already made are kept.`)) void call(`/api/automation/${s.id}`, { method: 'DELETE' }, 'Series deleted.') }
  const pct = s.count ? Math.min(100, Math.round((s.made / s.count) * 100)) : 0
  return <div className="panel schedule-card">
    <div className="schedule-head"><div><h2>{s.name}</h2><p className="hint">{channel || 'Channel'} · {describeSchedule(s.schedule)} ({s.schedule.timezone})</p></div>
      <button type="button" className={`switch ${s.enabled ? 'on' : ''}`} role="switch" aria-checked={s.enabled} onClick={toggle}><span />{s.enabled ? 'Running' : 'Stopped'}</button></div>
    <p className="series-theme">{s.theme}</p>
    <div className="series-progress">{s.count ? <><div className="meter"><i style={{ width: `${pct}%` }} /></div><span>{s.made} of {s.count} videos</span></>
      : <span><b>{s.made}</b> video{s.made === 1 ? '' : 's'} so far · keeps going until you stop it</span>}</div>
    {s.statusReason && <div className={s.statusReason.startsWith('Series finished') ? 'info-box' : 'warn-box'}>{s.statusReason}</div>}
    <div className="when-chips">{[s.autoTitle ? 'Titles by FaceFree' : 'Your title pattern', s.autoDescription ? 'Descriptions by FaceFree' : 'Your description', s.autoThumbnail ? 'Covers by FaceFree' : 'Your cover image',
      s.autoPublish ? 'Posts automatically' : 'Waits for your approval'].map((t) => <span key={t} className="when-chip">{t}</span>)}</div>
    {s.enabled && !!s.upcoming?.length && <div><div className="sub-label">Next posts</div><div className="when-chips">{s.upcoming.map((u: string) => <span key={u} className="when-chip">{fmtWhen(u, s.schedule.timezone)}</span>)}</div></div>}
    {!!s.episodes?.length && <div><div className="sub-label">Episodes</div><div className="list">{s.episodes.slice(0, 12).map((e: AnyRecord) => <div key={e.episode} className="list-row">
      <span className="lr-main"><span className="lr-sub">Episode {e.episode}</span>{e.videoId ? <Link to={`/app/videos/${e.videoId}`} className="lr-title">{e.videoTitle}</Link> : <span className="lr-title">{e.topic || 'Planning the topic…'}</span>}</span>
      {e.videoId ? <StatusPill video={{ status: e.videoStatus, accepted: e.accepted }} /> : <span className="pill plain">Waiting</span>}</div>)}</div></div>}
    {edit && <SeriesEdit s={s} onDone={(m) => { setEdit(false); onChange(m) }} />}
    {err && <div className="error-box">{err}</div>}
    <div className="job-actions"><select value={s.autoPublish ? 'auto' : 'wait'} aria-label="When a video is ready" onChange={(e) => setAuto(e.target.value === 'auto')}>
      <option value="wait">Wait for my approval, then post</option><option value="auto">Post automatically on schedule</option></select>
      <button type="button" className="button small" onClick={() => setEdit(!edit)}><Settings size={14} /> {edit ? 'Close' : 'Change settings'}</button>
      <button type="button" className="button small danger-quiet" onClick={remove}><Trash2 size={14} /> Delete series</button></div></div>
}

function SeriesEdit({ s, onDone }: { s: AnyRecord; onDone: (msg?: string) => void }) {
  const [f, setF] = useState({ theme: s.theme || '', keepGoing: !s.count, count: s.count || Math.max(10, s.made + 5), autoTitle: s.autoTitle, titleTemplate: s.titleTemplate,
    autoDescription: s.autoDescription, description: s.description, autoThumbnail: s.autoThumbnail })
  const [cover, setCover] = useState<File | null>(null), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const set = (k: string, v: unknown) => setF((x) => ({ ...x, [k]: v }))
  const save = async (e: FormEvent) => {
    e.preventDefault(); setErr(''); setBusy(true)
    try {
      const coverUploadId = cover ? await uploadImage(cover) : undefined
      const { keepGoing, count, ...rest } = f
      await api(`/api/series/${s.id}`, { method: 'PATCH', body: { ...rest, ...(keepGoing ? { keepGoing: true } : { count }), coverUploadId } })
      onDone('Series settings saved. They apply to the videos made from now on.')
    } catch (e2) { setErr((e2 as Error).message) } finally { setBusy(false) }
  }
  return <form className="form-stack series-edit" onSubmit={save}>
    <label>What the series is about<textarea rows={2} value={f.theme} minLength={3} maxLength={500} onChange={(e) => set('theme', e.target.value)} required /></label>
    <SeriesLength keepGoing={f.keepGoing} count={f.count} min={Math.max(1, s.made)} onChange={(k, c) => setF((x) => ({ ...x, keepGoing: k, count: c }))} />
    <SeriesMetaFields f={f} set={set} cover={cover} setCover={setCover} hasCover={!!s.coverUrl} coverUrl={s.coverUrl} />
    {err && <div className="error-box">{err}</div>}
    <button className="button primary" disabled={busy}>{busy ? <LoaderCircle className="spin" size={15} /> : <Check size={15} />} Save settings</button></form>
}

function SeriesLength({ keepGoing, count, min = 1, onChange }: { keepGoing: boolean; count: number; min?: number; onChange: (keepGoing: boolean, count: number) => void }) {
  return <div className="field"><span>How many videos</span><div className="seg-choice">
    <label className="check-line"><input type="radio" checked={!keepGoing} onChange={() => onChange(false, count)} /> A set number
      <input type="number" className="count-input" min={min} max={1000} value={count} disabled={keepGoing} aria-label="Number of videos" onChange={(e) => onChange(false, Number(e.target.value))} /></label>
    <label className="check-line"><input type="radio" checked={keepGoing} onChange={() => onChange(true, count)} /> Keep going until I stop it</label></div></div>
}

function SeriesMetaFields({ f, set, cover, setCover, hasCover, coverUrl }: { f: AnyRecord; set: (k: string, v: unknown) => void; cover: File | null; setCover: (f: File | null) => void; hasCover?: boolean; coverUrl?: string }) {
  return <div className="field"><span>For each video</span>
    <label className="check-line"><input type="checkbox" checked={f.autoTitle} onChange={(e) => set('autoTitle', e.target.checked)} /> Write the title for me</label>
    {!f.autoTitle && <label className="sub-field">Title pattern<input value={f.titleTemplate} maxLength={100} onChange={(e) => set('titleTemplate', e.target.value)} required />
      <span className="hint">{'{series}'} is the series name, {'{n}'} the episode number and {'{topic}'} the episode’s topic.</span></label>}
    <label className="check-line"><input type="checkbox" checked={f.autoDescription} onChange={(e) => set('autoDescription', e.target.checked)} /> Write the description for me <span className="optional">with chapters and sources</span></label>
    {!f.autoDescription && <label className="sub-field">Description<textarea rows={4} maxLength={4500} value={f.description} onChange={(e) => set('description', e.target.value)} required
      placeholder={'Episode {n} of {series}: {topic}\n\nSubscribe for a new episode every week.'} /><span className="hint">Used for every video. {'{series}'}, {'{n}'} and {'{topic}'} work here too.</span></label>}
    <label className="check-line"><input type="checkbox" checked={f.autoThumbnail} onChange={(e) => set('autoThumbnail', e.target.checked)} /> Make the cover photo for me</label>
    {!f.autoThumbnail && <div className="sub-field">{coverUrl && !cover && <img src={coverUrl} alt="Current cover" className="series-cover" />}
      <label>{hasCover ? 'Replace the cover image' : 'Cover image'} <span className="optional">16:9, used for every video</span>
        <input type="file" accept="image/png,image/jpeg,image/webp" onChange={(e) => setCover(e.target.files?.[0] || null)} required={!hasCover} /></label>
      {cover && <span className="hint">{cover.name}</span>}<span className="hint">You can still change the cover of any single video on its page.</span></div>}</div>
}

function NewSeries({ channels, warning, defaultTitle, onSaved }: { channels: AnyRecord[]; warning: string; defaultTitle: string; onSaved: (msg: string) => void }) {
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  const blank = { channelId: '', name: '', theme: '', keepGoing: false, count: 10, often: 'day1' as Often, times: DEFAULT_TIMES, days: ['MON'], timezone: tz,
    autoPublish: false, autoTitle: true, titleTemplate: defaultTitle, autoDescription: true, description: '', autoThumbnail: true, start: true }
  const [f, setF] = useState(blank), [cover, setCover] = useState<File | null>(null)
  const [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const set = (k: string, v: unknown) => setF((x) => ({ ...x, [k]: v }))
  const perDay = f.often === 'day2' ? 2 : f.often === 'day3' ? 3 : 1
  const save = async (e: FormEvent) => {
    e.preventDefault(); setErr('')
    if (f.autoPublish && !confirm(warning)) return
    setBusy(true)
    try {
      const coverUploadId = !f.autoThumbnail && cover ? await uploadImage(cover) : undefined
      await api('/api/series', { body: { channelId: f.channelId, name: f.name, theme: f.theme, count: f.keepGoing ? null : f.count,
        schedule: seriesSchedule(f.often, f.times, f.days, f.timezone), autoPublish: f.autoPublish, acknowledgeAutoPublish: f.autoPublish,
        autoTitle: f.autoTitle, titleTemplate: f.titleTemplate, autoDescription: f.autoDescription, description: f.description, autoThumbnail: f.autoThumbnail,
        coverUploadId, start: f.start } })
      setF({ ...blank, channelId: f.channelId }); setCover(null)
      onSaved(f.start ? `“${f.name}” is running. The first video is made ahead of its first post.` : `“${f.name}” is saved. Switch it on when you are ready.`)
    } catch (e2) { setErr((e2 as Error).message) } finally { setBusy(false) }
  }
  if (!channels.length) return <div className="panel"><h2>New series</h2><Empty icon={<Youtube size={22} />} title="Connect a channel first"><p>A series posts to a connected YouTube channel.</p><Link to="/app/channels" className="button primary">Connect a channel</Link></Empty></div>
  return <form className="panel form-stack" onSubmit={save}><h2>New series</h2>
    <label>What is the series about?<textarea rows={3} value={f.theme} minLength={3} maxLength={500} placeholder="How ancient civilisations built their greatest wonders" onChange={(e) => set('theme', e.target.value)} required />
      <span className="hint">FaceFree plans each episode from this, so every video is new and follows on from the last.</span></label>
    <div className="form-two"><label>Series name<input value={f.name} minLength={2} maxLength={120} placeholder="Ancient engineering" onChange={(e) => set('name', e.target.value)} required /></label>
      <label>Channel<select value={f.channelId} onChange={(e) => set('channelId', e.target.value)} required><option value="">Choose a channel</option>{channels.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}</select></label></div>
    <SeriesLength keepGoing={f.keepGoing} count={f.count} onChange={(k, c) => setF((x) => ({ ...x, keepGoing: k, count: c }))} />
    <label>How often to post<select value={f.often} onChange={(e) => set('often', e.target.value)}>{OFTEN.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
    {(f.often === 'week' || f.often === 'days') && <div className="field"><span>{f.often === 'week' ? 'Day' : 'Days'}</span><div className="day-row">{DAYS.map((d) => <button type="button" key={d} className={f.days.includes(d) ? 'on' : ''} aria-pressed={f.days.includes(d)}
      onClick={() => set('days', f.often === 'week' ? [d] : f.days.includes(d) ? f.days.filter((x) => x !== d) : [...f.days, d])}>{dayName(d)}</button>)}</div></div>}
    <div className="form-two"><div className="field"><span>{perDay === 1 ? 'Time' : 'Times'}</span><div className="time-row">{f.times.slice(0, perDay).map((t, i) => <input key={i} type="time" value={t} aria-label={`Posting time ${i + 1}`} required
      onChange={(e) => set('times', f.times.map((x, j) => (j === i ? e.target.value : x)))} />)}</div></div>
      <label>Timezone<input list="series-tz" value={f.timezone} onChange={(e) => set('timezone', e.target.value)} required /><datalist id="series-tz">{zones().map((z) => <option key={z} value={z} />)}</datalist></label></div>
    <SeriesMetaFields f={f} set={set} cover={cover} setCover={setCover} />
    <label>When a video is ready<select value={f.autoPublish ? 'auto' : 'wait'} onChange={(e) => set('autoPublish', e.target.value === 'auto')}>
      <option value="wait">Wait for my approval, then post on schedule</option><option value="auto">Post automatically on schedule</option></select></label>
    {f.autoPublish && <div className="warn-box">{warning}</div>}
    <label className="check-line"><input type="checkbox" checked={f.start} onChange={(e) => set('start', e.target.checked)} /> Start right away</label>
    <span className="hint">Each video uses one video credit. If you run out of credits a post is skipped and you get an email. You can stop the series at any time.</span>
    <button className="button primary" disabled={busy || ((f.often === 'days' || f.often === 'week') && !f.days.length)}>{busy ? <LoaderCircle className="spin" size={15} /> : <Layers size={15} />} {f.start ? 'Start series' : 'Save series'}</button>{err && <div className="error-box">{err}</div>}</form>
}

// ---------------------------------------------------------------- analytics
function AnalyticsPage() {
  const channels = useData<AnyRecord[]>('/api/channels')
  const [ch, setCh] = useState(''), [err, setErr] = useState('')
  const sel = ch || channels.data?.[0]?.id || ''
  const a = useData<AnyRecord>(sel ? `/api/analytics?channelId=${sel}` : '')
  const insights = useData<AnyRecord>(sel && a.data?.derivedInsightsAvailable ? `/api/analytics/insights?channelId=${sel}` : '')
  const sync = async () => { setErr(''); try { await api(`/api/analytics/${sel}/sync`, { method: 'POST' }); void a.reload() } catch (e) { setErr((e as Error).message) } }
  const t = a.data?.last28Days || {}, tr = a.data?.trends || {}
  const pct = (x: number | null | undefined) => (x === null || x === undefined ? 'No change data' : `${x > 0 ? '+' : ''}${x}% vs prior week`)
  return <div className="page-stack"><PageHead title="Analytics" sub="Views and watch time for your channel, straight from YouTube.">
    {!!channels.data?.length && <div className="toolbar"><select value={sel} onChange={(e) => setCh(e.target.value)} aria-label="Channel">{channels.data.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}</select><button className="button" onClick={() => void sync()}><Activity size={15} /> Sync now</button></div>}</PageHead>
    {!channels.data ? <Loading error={channels.error} /> : !channels.data.length ? <div className="panel"><Empty icon={<BarChart3 size={22} />} title="No channel connected"><p>Connect a YouTube channel to see how your videos do.</p><Link to="/app/channels" className="button primary">Connect a channel</Link></Empty></div> : <>
      {err && <div className="error-box">{err}</div>}{a.data?.latencyNote && <div className="info-box">{a.data.latencyNote}</div>}
      {a.data?.connection?.status === 'not_connected' && <div className="info-box"><p><b>Allow analytics for this channel.</b> It was connected before analytics was available, so YouTube has not given FaceFree permission to read its numbers yet. Connect it again and tick the analytics permission on Google’s screen. Your videos and schedules stay as they are.</p><ConnectButton /></div>}
      {a.data?.connection?.status === 'error' && <div className="warn-box">The last automatic update did not work. Press Sync now to try again, or connect the channel again if it keeps failing.</div>}
      {a.data?.connection?.lastSyncAt && <p className="hint">Numbers update automatically once a day. Last updated {new Date(a.data.connection.lastSyncAt).toLocaleString()}.</p>}
      <div className="kpi-row"><div className="kpi"><span>Views, last 28 days</span><b>{(t.views ?? 0).toLocaleString()}</b><small>{pct(tr.viewsChangePct)}</small></div>
        <div className="kpi"><span>Watch time (minutes)</span><b>{Math.round(t.watchTimeMinutes ?? 0).toLocaleString()}</b><small>{pct(tr.watchTimeChangePct)}</small></div>
        <div className="kpi"><span>Average view</span><b>{t.averageViewDurationSeconds ? fmtDuration(t.averageViewDurationSeconds) : '–'}</b><small>minutes:seconds</small></div>
        <div className="kpi"><span>Average % watched</span><b>{t.averageViewPercentage ? `${t.averageViewPercentage}%` : '–'}</b></div>
        <div className="kpi"><span>Subscribers</span><b>{t.subscriberChange >= 0 ? '+' : ''}{t.subscriberChange ?? 0}</b></div></div>
      <div className="panel"><h2>Per video</h2>{a.data?.videos?.length ? <div className="table-wrap"><table className="an-table"><thead><tr><th>Video</th><th>Views</th><th>Watch minutes</th><th>Avg % watched</th><th>Subscribers</th></tr></thead>
        <tbody>{(a.data.videos as AnyRecord[]).map((x) => <tr key={x.youtubeVideoId}><td>{x.title || <code>{x.youtubeVideoId}</code>}</td><td>{x.views}</td><td>{x.watchTimeMinutes}</td><td>{x.averageViewPercentage}</td><td>{x.subscriberChange}</td></tr>)}</tbody></table></div>
        : <p className="hint">Press Sync now to load numbers for each video.</p>}</div>
      {insights.data && <div className="panel"><h2>What’s working <span className="tag">Estimated</span></h2><p className="hint">{insights.data.note}</p><div className="list">{insights.data.labels.map((l: AnyRecord) => <div key={l.youtubeVideoId} className="list-row"><span className="lr-main"><span className="lr-title">{l.title || l.youtubeVideoId}</span></span><span className="pill plain">{l.label}</span></div>)}</div></div>}</>}</div>
}

// ---------------------------------------------------------------- channels
function ConnectButton() {
  const [msg, setMsg] = useState('')
  const go = async () => { try { const r = await api('/api/channels/connect', { method: 'POST' }); window.location.href = r.authUrl } catch (e) { setMsg((e as Error).message) } }
  return <><button className="button primary" onClick={() => void go()}><Youtube size={16} /> Connect YouTube</button>{msg && <p className="hint">{msg}</p>}</>
}

function ChannelList() {
  const channels = useData<AnyRecord[]>('/api/channels')
  const patch = async (id: string, body: AnyRecord) => { await api(`/api/channels/${id}`, { method: 'PATCH', body }).catch((e) => alert((e as Error).message)); void channels.reload() }
  const disconnect = async (id: string) => { if (!confirm('Disconnect this channel? Its stored authorization is removed. Your channel and videos on YouTube are not deleted.')) return; await api(`/api/channels/${id}/disconnect`, { method: 'POST' }); void channels.reload() }
  if (!channels.data) return <Loading error={channels.error} />
  if (!channels.data.length) return <div className="panel"><Empty icon={<Youtube size={22} />} title="No channels connected yet"><p>Connect one to post videos and see analytics. You can still download videos without it.</p></Empty></div>
  return <div className="channel-cards">{channels.data.map((c) => <div key={c.id} className="channel-tile"><div className="ct-head"><span className="ct-logo"><Youtube size={22} /></span><div><b>{c.title}</b><small>{c.handle || c.youtubeChannelId}</small></div>
    <span className={`pill ${c.status === 'connected' ? 'ok' : 'bad'}`}>{c.status === 'connected' ? 'Connected' : c.status}</span></div>
    <label className="field">Topic type<select value={c.domainProfile || ''} onChange={(e) => void patch(c.id, { domainProfile: e.target.value })}><option value="">Choose…</option>{DOMAINS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
    <label className="field">Default visibility<select value={c.defaultVisibility} onChange={(e) => void patch(c.id, { defaultVisibility: e.target.value })}><option value="private">Private</option><option value="unlisted">Unlisted</option><option value="public">Public</option></select></label>
    <div>{c.status === 'connected' ? <button className="button small ghost" onClick={() => void disconnect(c.id)}>Disconnect</button> : <button className="button small primary" onClick={async () => { const r = await api(`/api/channels/${c.id}/reconnect`, { method: 'POST' }); window.location.href = r.authUrl }}>Reconnect</button>}</div></div>)}</div>
}

function ChannelsPage() {
  const [params] = useSearchParams()
  const status = params.get('connect')
  return <div className="page-stack"><PageHead title="Channels" sub="Connect the YouTube channels FaceFree can post to." />
    {status === 'ok' && <div className={Number(params.get('added')) ? 'ok-box' : 'warn-box'}>Connected {params.get('added')} channel(s){Number(params.get('skipped')) ? `, skipped ${params.get('skipped')}` : ''}.
      {params.get('why') && <ul>{(params.get('why') || '').split('\n').filter(Boolean).map((w) => <li key={w}>{w}</li>)}</ul>}</div>}
    {status === 'error' && <div className="warn-box">The connection did not finish. Please start again.</div>}{status === 'denied' && <div className="info-box">You canceled the Google permission screen.</div>}
    <div className="panel connect-card"><span className="ct-logo"><Youtube size={22} /></span><div><h2>Add a channel</h2><p className="hint">You sign in on Google’s own page. FaceFree never sees your Google password.</p></div><ConnectButton /></div>
    <ChannelList /></div>
}

// ---------------------------------------------------------------- settings / billing / account
function BillingPanel({ compact = false }: { compact?: boolean }) {
  const b = useData<AnyRecord>('/api/billing')
  const [params] = useSearchParams()
  const [err, setErr] = useState('')
  const portal = async () => { try { const r = await api('/api/billing/portal', { method: 'POST' }); window.location.href = r.url } catch (e) { setErr((e as Error).message) } }
  const checkout = async (plan: string, interval: 'month' | 'year' = 'month') => {
    try { const r = await api('/api/billing/checkout', { body: { plan, interval } }); window.location.href = r.url }
    catch (e) { setErr((e as Error).message) }
  }
  if (!b.data) return <Loading error={b.error} />
  const d = b.data
  const addons: AnyRecord[] = (d.addons || []).filter((a: AnyRecord) => a.available || a.active)
  return <div className="form-stack">{params.get('checkout') === 'success' && <div className="ok-box">{params.get('pack') ? 'Thanks! Your extra videos are added as soon as Stripe confirms the payment, usually within a minute.' : params.get('addon') ? 'Thanks! Your add-on switches on as soon as Stripe confirms it, usually within a minute.' : 'Thanks! Your plan updates as soon as Stripe confirms it, usually within a minute.'}</div>}
    <div className="facts"><div><span>Current plan</span><b>{d.planName}</b></div><div><span>Status</span><b style={{ textTransform: 'capitalize' }}>{d.status}{d.billingInterval === 'year' ? ' (yearly)' : ''}</b></div><div><span>Renews</span><b>{d.periodEnd ? new Date(d.periodEnd).toLocaleDateString() : '–'}</b></div>
      <div><span>Videos this month</span><b>{d.videoCreditsUsed} used, {d.videoCreditsRemaining} left</b></div><div><span>Extra videos</span><b>{d.bonusVideos || 0}</b></div><div><span>Channels</span><b>{d.channelsConnected} of {d.channelLimit}</b></div><div><span>Schedules</span><b>{d.automationAvailable ? 'Included' : 'Not included'}</b></div>
      {d.stripeMode !== 'LIVE' && <div><span>Payments</span><b>{d.stripeMode}: no real charges</b></div>}</div>
    {d.access?.reason && <div className="warn-box">{d.access.reason}</div>}{d.cancelAtPeriodEnd && <div className="info-box">Your subscription ends at the end of this period.</div>}
    {err && <div className="error-box">{err}</div>}
    <PlanCards current={d.plan} currentInterval={d.billingInterval} onChoose={(k, i) => void checkout(k, i)} />
    {!compact && (d.packs || []).filter((p: AnyRecord) => p.purchasable).map((p: AnyRecord) => <div key={p.key} className="panel"><h2>Need more videos? <span className="tag">{p.displayPrice}</span></h2>
      <p className="hint">{p.name}, paid once. They are used after your monthly videos run out and never expire.</p>
      <div><button className="button primary" onClick={() => void buyPack(p.key, setErr)}><Sparkles size={15} /> Buy {p.videos} videos</button></div></div>)}
    {!compact && <ReferralPanel />}
    {!compact && addons.map((a) => <div key={a.key} className="panel"><h2 className="addon-title">{a.key === 'cartoons' && <CartoonLogo size={40} />}{a.name} add-on <span className="tag">{a.displayPrice}</span></h2><p className="hint">{a.tagline}. Billed separately from your plan.</p>
      {a.active ? <p><b>{a.granted ? 'Included on your account.' : a.cancelAtPeriodEnd ? `Active until ${a.periodEnd ? new Date(a.periodEnd).toLocaleDateString() : 'the end of this period'}.` : 'Active.'}</b> {a.key === 'cartoons' && d.cartoonEpisodes ? `${d.cartoonEpisodes.used} of ${d.cartoonEpisodes.limit} episodes used this month.` : ''}</p>
        : !a.planEligible ? <p className="hint">Available on the Starter, Creator and Pro plans.</p>
        : a.purchasable ? <button className="button primary" onClick={() => void buyAddon(a.key, setErr)}><Sparkles size={15} /> Add {a.name}</button> : <p className="hint">Coming soon.</p>}</div>)}
    {!compact && <div><button className="button" onClick={() => void portal()}><CreditCard size={15} /> Manage billing and invoices</button></div>}</div>
}

function NotificationPrefs() {
  const p = useData<AnyRecord>('/api/account/notifications')
  const LABELS: Record<string, string> = { video_ready: 'A video is ready to review', needs_attention: 'Something needs my attention', automation_stopped: 'A schedule stopped or skipped a video',
    youtube_disconnected: 'YouTube access was removed', billing_problem: 'There’s a payment problem' }
  const set = async (k: string, val: boolean) => { await api('/api/account/notifications', { method: 'PATCH', body: { email: { [k]: val } } }).catch(() => undefined); void p.reload() }
  if (!p.data) return <Loading error={p.error} />
  return <div className="form-stack">{Object.entries(LABELS).map(([k, l]) => <label key={k} className="check-line"><input type="checkbox" checked={!!p.data!.email[k]} onChange={(e) => void set(k, e.target.checked)} /> {l}</label>)}
    <span className="hint">Security emails (verification, password reset) are always sent.</span></div>
}

function ExportData() {
  const [password, setPassword] = useState(''), [msg, setMsg] = useState('')
  const go = async () => {
    try {
      await api('/api/auth/reauth', { body: { password } })
      const data = await api('/api/account/export', { method: 'POST' })
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
      const link = document.createElement('a'); link.href = url; link.download = 'facefree-export.json'; link.click(); URL.revokeObjectURL(url)
      setMsg('Export downloaded. It contains no passwords or access tokens.'); setPassword('')
    } catch (e) { setMsg((e as Error).message) }
  }
  return <div className="form-stack"><label>Confirm with your password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></label>
    <div><button className="button" disabled={!password} onClick={() => void go()}><Download size={15} /> Export my data</button></div>{msg && <p className="hint" role="status">{msg}</p>}</div>
}

function ContactSupport() {
  const [subject, setSubject] = useState(''), [message, setMessage] = useState(''), [msg, setMsg] = useState('')
  const send = async () => { try { const r = await api('/api/support', { body: { subject, message } }); setMsg(`${r.message} Reference: ${r.requestId}`); setSubject(''); setMessage('') } catch (e) { setMsg((e as Error).message) } }
  return <div className="form-stack"><label>Subject<input value={subject} maxLength={200} onChange={(e) => setSubject(e.target.value)} /></label>
    <label>Message<textarea rows={5} maxLength={5000} value={message} onChange={(e) => setMessage(e.target.value)} /></label>
    <span className="hint">Never include passwords or keys. We attach only your workspace id and a request reference.</span>
    <div><button className="button primary" disabled={subject.length < 3 || message.length < 5} onClick={() => void send()}>Send message</button></div>{msg && <p className="hint" role="status">{msg}</p>}</div>
}

function SettingsPage({ me }: { me: AnyRecord }) {
  const [password, setPassword] = useState(''), [msg, setMsg] = useState('')
  const del = async () => {
    try { await api('/api/auth/reauth', { body: { password } }); const r = await api('/api/workspace/delete', { method: 'POST' }); setMsg(r.message) } catch (e) { setMsg((e as Error).message) }
  }
  const cancelDel = async () => { try { await api('/api/workspace/delete/cancel', { method: 'POST' }); setMsg('Deletion canceled.') } catch (e) { setMsg((e as Error).message) } }
  const tab = (to: string, label: string, Icon: any) => <NavLink to={to} end className={({ isActive }) => (isActive ? 'active' : '')}><Icon size={17} />{label}</NavLink>
  const account = <div className="settings-body"><div className="panel"><h2>Account</h2><div className="facts"><div><span>Email</span><b>{me.email}</b></div><div><span>Workspace</span><b>{me.workspace.name}</b></div><div><span>Role</span><b style={{ textTransform: 'capitalize' }}>{me.role}</b></div></div></div>
    <div className="panel"><h2>Your data</h2><p className="hint">Download everything FaceFree stores about your workspace as a JSON file.</p><ExportData /></div>
    <div className="panel danger-zone form-stack"><h2>Delete workspace</h2>
      {me.workspace.status === 'deletion_pending' ? <div><button className="button" onClick={() => void cancelDel()}>Cancel deletion</button></div> : <><p className="hint">This removes your topics, videos, files, connected-channel credentials and analytics copies after a short grace period. Your YouTube channels and the videos on them are not deleted.</p>
        <label>Confirm with your password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></label><div><button className="button danger" disabled={!password} onClick={() => void del()}><Trash2 size={15} /> Delete workspace</button></div></>}
      {msg && <p className="hint" role="status">{msg}</p>}</div></div>
  return <div className="page-stack"><PageHead title="Settings" />
    <div className="settings-layout"><nav className="settings-nav" aria-label="Settings sections">{tab('/app/settings', 'Plan and billing', CreditCard)}{tab('/app/settings/voice', 'Voice and music', Mic)}{tab('/app/settings/notifications', 'Email notifications', Bell)}{tab('/app/settings/account', 'Account and data', UserRound)}{tab('/app/settings/support', 'Help and support', LifeBuoy)}</nav>
      <Routes>
        <Route index element={<div className="settings-body"><div className="panel"><h2>Plan and billing</h2><BillingPanel /></div></div>} />
        <Route path="voice" element={<VoiceSettings />} />
        <Route path="notifications" element={<div className="settings-body"><div className="panel"><h2>Email me when</h2><NotificationPrefs /></div></div>} />
        <Route path="account" element={account} />
        <Route path="support" element={<div className="settings-body"><div className="panel"><h2>Contact support</h2><p className="hint">We usually reply within two working days.</p><ContactSupport /></div></div>} />
        <Route path="*" element={account} />
      </Routes></div></div>
}

// ---------------------------------------------------------------- admin
const usd = (v: unknown) => (v === null || v === undefined ? '—' : `$${Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 })}`)
const pct = (v: unknown) => (v === null || v === undefined ? '—' : `${v}%`)

function BusinessPanel({ b }: { b: AnyRecord }) {
  return <div className="panel"><h2>Business (last 30 days)</h2><p className="hint">Estimate from list prices: no coupons, tax or refunds. Plans and add-ons you granted by hand are left out.</p>
    <div className="kpi-row"><div className="kpi"><span>Plan MRR</span><b>{usd(b.mrrUsd)}</b></div><div className="kpi"><span>Add-on MRR</span><b>{usd(b.addonMrrUsd)}</b></div>
      <div className="kpi"><span>Pack sales</span><b>{usd(b.packRevenue30dUsd)}</b></div><div className="kpi"><span>Provider cost</span><b>{usd(b.providerCost30dUsd)}</b></div>
      <div className="kpi"><span>Gross margin</span><b>{usd(b.grossMargin30dUsd)} ({pct(b.grossMargin30dPct)})</b></div></div>
    <div className="facts"><div><span>Paying workspaces</span><b>{b.payingWorkspaces} of {b.workspaces} ({pct(b.paidSharePct)})</b></div>
      <div><span>By plan</span><b>{Object.entries(b.byPlan || {}).map(([k, v]) => `${k.replace('_', ' ')} ${v}`).join(' · ') || '—'}</b></div>
      <div><span>Sign-ups</span><b>{b.signups30d}</b></div><div><span>New → paid</span><b>{b.newPaid30d} of {b.newWorkspaces30d} ({pct(b.trialToPaid30dPct)})</b></div>
      <div><span>Canceled</span><b>{b.canceled30d} · {b.cancelingAtPeriodEnd} ending</b></div><div><span>Videos made</span><b>{b.videosMade30d}</b></div>
      <div><span>Cost per video</span><b>{usd(b.costPerVideo30dUsd)}{b.costRowsUnknown30d ? ` (${b.costRowsUnknown30d} unknown)` : ''}</b></div>
      <div><span>Add-on subscriptions</span><b>{b.addonSubscriptions}</b></div><div><span>Packs sold</span><b>{b.packsSold30d}</b></div>
      <div><span>Referrals</span><b>{b.referredWorkspaces} signed up · {b.referralsRewarded} paid</b></div></div></div>
}

function QuotaPanel({ q }: { q: AnyRecord }) {
  const order = ['video_uploads', 'general', 'search']
  return <div className="panel"><h2>YouTube API quota</h2>
    <p className="hint">{q.source === 'local_estimate' ? 'Estimated by FaceFree from the calls it made (not Google Cloud metrics). ' : ''}Day {q.day} (Pacific Time); resets {new Date(q.resetsAt).toLocaleString()}.</p>
    <div className="facts">{order.filter((k) => q.buckets?.[k]).map((k) => { const b = q.buckets[k]; return <div key={k}><span>{b.name}</span>
      <b>{b.used + b.reserved} / {b.limit} {b.unit}</b><small>{b.remaining} left · {b.percent}%{b.reserved ? ` · ${b.reserved} held for uploads in progress` : ''}{b.exhaustedByGoogle ? ` · used up (reported by Google: ${b.exhaustedByGoogle})` : ''}</small></div> })}
      <div><span>Uploads possible now</span><b>{q.uploadsRemainingEstimate}</b><small>each needs {q.uploadPlan?.video_uploads} upload call + {q.uploadPlan?.general} general units</small></div></div>
    {q.warnings.map((w: string) => <div key={w} className="warn-box">{w}</div>)}</div>
}

function AdminPage() {
  const biz = useData<AnyRecord>('/api/admin/business', 60000)
  const ov = useData<AnyRecord>('/api/admin/overview', 15000), users = useData<AnyRecord[]>('/api/admin/users'), jobs = useData<AnyRecord[]>('/api/admin/jobs?state=FAILED'), rep = useData<AnyRecord>('/api/admin/reports')
  const obs = useData<AnyRecord>('/api/admin/observability', 30000), costs = useData<AnyRecord>('/api/admin/costs'), health = useData<AnyRecord>('/api/admin/health')
  const invites = useData<AnyRecord[]>('/api/admin/invites'), support = useData<AnyRecord[]>('/api/admin/support'), amb = useData<AnyRecord[]>('/api/admin/publish-attempts?state=AMBIGUOUS')
  const [invite, setInvite] = useState(''), [enf, setEnf] = useState({ workspaceId: '', reason: '' }), [msg, setMsg] = useState('')
  const toggleMaint = async () => { await api('/api/admin/maintenance', { body: { enabled: !ov.data?.maintenance?.enabled, message: 'Scheduled maintenance' } }); void ov.reload() }
  const approve = async (id: string) => { await api(`/api/admin/users/${id}/approve`, { method: 'POST' }); void users.reload() }
  const newInvite = async () => { const r = await api('/api/admin/invites', { body: { note: 'beta', maxUses: 1 } }); setInvite(r.code); void invites.reload() }
  const revoke = async (id: string) => { await api(`/api/admin/invites/${id}/revoke`, { method: 'POST' }); void invites.reload() }
  const enforce = async (body: AnyRecord) => { try { const r = await api(`/api/admin/workspaces/${enf.workspaceId}/enforcement`, { body: { ...body, reason: enf.reason } }); setMsg(`Workspace ${r.status}; generation ${r.generationDisabled ? 'disabled' : 'allowed'}; publishing ${r.publishingDisabled ? 'disabled' : 'allowed'}.`) } catch (e) { setMsg((e as Error).message) } }
  const pause = async (paused: boolean) => { await api('/api/admin/scheduler', { body: { paused } }); setMsg(paused ? 'Scheduler paused.' : 'Scheduler resumed.') }
  if (!ov.data) return <Loading error={ov.error} />
  const o = ov.data, m = obs.data
  return <div className="page-stack"><PageHead title="Admin" sub="Operator tools. Customers never see this page." /><div className="kpi-row"><div className="kpi"><span>Users</span><b>{o.users}</b></div><div className="kpi"><span>Workspaces</span><b>{o.workspaces}</b></div><div className="kpi"><span>Active subs</span><b>{o.activeSubscriptions}</b></div><div className="kpi"><span>Channels</span><b>{o.connectedChannels}</b></div><div className="kpi"><span>Active users 24h</span><b>{m?.activeUsers24h ?? '—'}</b></div></div>
    {biz.data && <BusinessPanel b={biz.data} />}
    {m && <div className="panel"><h2>Operations</h2><div className="facts">
      <div><span>Queue depth</span><b>{m.jobs.queueDepth}</b></div><div><span>Failed (24h)</span><b>{m.jobs.failed24h}</b></div><div><span>Workers healthy</span><b>{m.workers.healthy} / {m.workers.total}</b></div>
      <div><span>Scheduler</span><b>{m.scheduler.healthy ? 'healthy' : 'NOT SEEN'}</b></div><div><span>Uploads</span><b>{Object.entries(m.uploads.byState).map(([k, v]) => `${k} ${v}`).join(' · ') || '—'}</b></div>
      <div><span>Email ({m.email.mode})</span><b>{m.email.failures} failed</b></div>
      <div><span>Webhook problems 24h</span><b>{m.webhooks.failedOrIgnored24h}</b></div><div><span>OAuth failures 24h</span><b>{m.oauth.failures24h}</b></div><div><span>Storage</span><b>{(m.storage.bytes / 1e6).toFixed(1)} MB</b></div>
      <div><span>Measured costs</span><b>${m.costs.measuredTotalUsd} ({m.costs.jobsWithUnknownCost} unknown)</b></div></div>
      </div>}
    {m?.youtubeQuota && <QuotaPanel q={m.youtubeQuota} />}
    {costs.data && <div className="panel"><h2>Costs (measured only)</h2><p>{costs.data.percentiles || `P50 $${costs.data.p50} · P90 $${costs.data.p90} · max $${costs.data.max}`}</p>{costs.data.guards.blockedReason && <div className="warn-box">Paid work is blocked: {costs.data.guards.blockedReason}</div>}</div>}
    {health.data && <div className="panel"><h2>Health</h2><div className="facts"><div><span>Migration</span><b>{health.data.database.current ? 'current' : 'BEHIND'}</b></div><div><span>Storage</span><b>{health.data.storage.ok ? 'ok' : 'FAIL'}</b></div>
      <div><span>Email</span><b>{health.data.email.mode} · {health.data.email.providerConfigured ? 'configured' : 'not configured'}</b></div><div><span>Stripe</span><b>{health.data.stripe.mode}</b></div>
      <div><span>YouTube</span><b>{health.data.google.youtubeMode}</b></div><div><span>OAuth redirect</span><b>{health.data.google.redirectValid && health.data.google.redirectHttps ? 'valid (HTTPS)' : 'CHECK'}</b></div></div></div>}
    <div className="panel"><h2>Jobs</h2><p>{Object.entries(o.jobs).map(([k, v]) => `${k}: ${v}`).join(' · ')}</p><h3>Workers</h3>{o.workers.map((w: AnyRecord) => <div key={w.id} className="row"><code>{w.id}</code><em>{w.kind}</em><small>{new Date(w.lastSeen).toLocaleString()}</small></div>)}
      <div className="btn-row"><button className="button small" onClick={() => void pause(true)}>Pause scheduler</button><button className="button small" onClick={() => void pause(false)}>Resume scheduler</button></div></div>
    <div className="panel"><h2>Maintenance &amp; invites</h2><p>Maintenance: <b>{o.maintenance.enabled ? 'ON' : 'off'}</b> · Signup: <b>{o.signupMode}</b></p><button className="button" onClick={() => void toggleMaint()}>{o.maintenance.enabled ? 'End maintenance' : 'Start maintenance'}</button> <button className="button" onClick={() => void newInvite()}>Create invite</button>{invite && <p>Invite code (shown once): <code>{invite}</code></p>}
      {(invites.data || []).map((i) => <div key={i.id} className="row"><span>{i.note || 'invite'} · {i.uses}/{i.maxUses} used</span><em>{i.revokedAt ? 'revoked' : `expires ${new Date(i.expiresAt).toLocaleDateString()}`}</em>{!i.revokedAt && <button className="button small" onClick={() => void revoke(i.id)}>Revoke</button>}</div>)}</div>
    <div className="panel form-stack"><h2>Enforcement (data is never deleted)</h2><label>Workspace id<input value={enf.workspaceId} onChange={(e) => setEnf({ ...enf, workspaceId: e.target.value })} /></label><label>Reason<input value={enf.reason} maxLength={300} onChange={(e) => setEnf({ ...enf, reason: e.target.value })} /></label>
      <div className="row"><button className="button small danger" disabled={!enf.workspaceId} onClick={() => void enforce({ suspend: true })}>Suspend</button><button className="button small" disabled={!enf.workspaceId} onClick={() => void enforce({ suspend: false })}>Unsuspend</button>
        <button className="button small" disabled={!enf.workspaceId} onClick={() => void enforce({ generationDisabled: true })}>Disable generation</button><button className="button small" disabled={!enf.workspaceId} onClick={() => void enforce({ generationDisabled: false })}>Allow generation</button>
        <button className="button small" disabled={!enf.workspaceId} onClick={() => void enforce({ publishingDisabled: true })}>Disable publishing</button><button className="button small" disabled={!enf.workspaceId} onClick={() => void enforce({ publishingDisabled: false })}>Allow publishing</button></div>{msg && <p>{msg}</p>}</div>
    <div className="panel"><h2>Uncertain uploads</h2>{(amb.data || []).map((x) => <div key={x.id} className="row"><code>{x.id.slice(0, 8)}</code><span>{x.title}</span><small>{x.workspaceId.slice(0, 8)}</small></div>)}{!amb.data?.length && <p className="muted">None.</p>}</div>
    <div className="panel"><h2>Support requests</h2>{(support.data || []).map((x) => <div key={x.id} className="row"><b>{x.subject}</b><span>{x.message.slice(0, 120)}</span><small>{x.workspaceId.slice(0, 8)} · {x.requestId}</small></div>)}{!support.data?.length && <p className="muted">None.</p>}</div>
    <div className="panel"><h2>Users</h2>{(users.data || []).map((u) => <div key={u.id} className="row"><span>{u.email}</span><em>{u.status}</em>{u.status === 'pending_approval' && <button className="button small" onClick={() => void approve(u.id)}>Approve</button>}</div>)}</div>
    <div className="panel"><h2>Failed jobs</h2>{(jobs.data || []).map((j) => <div key={j.id} className="row"><code>{j.id.slice(0, 8)}</code><span>{j.message}</span><small>{j.workspaceId.slice(0, 8)}</small></div>)}{!jobs.data?.length && <p className="muted">None.</p>}</div>
    <div className="panel"><h2>Reports</h2>{rep.data && <div className="facts">{Object.entries(rep.data).map(([k, v]) => <div key={k}><span>{k}</span><b>{String(v)}</b></div>)}</div>}</div></div>
}
