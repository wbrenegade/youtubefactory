import { useCallback, useEffect, useRef, useState, type FormEvent, type RefObject, type SyntheticEvent } from 'react'
import { Link, NavLink, Route, Routes, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { Activity, BarChart3, Bell, Camera, CalendarClock, Check, Copy, Download, Film, Home, ImagePlus, Library, LoaderCircle, LogOut, Play, Radio, RefreshCw, RotateCcw, Settings, ShieldCheck, Smile, Wand2, X, Youtube } from 'lucide-react'
import { api, requestId, type AnyRecord, ApiError } from './api'
import { PlanCards, useConfig } from './root'

function useData<T = AnyRecord>(path: string, pollMs = 0) {
  const [data, setData] = useState<T | null>(null), [error, setError] = useState('')
  const load = useCallback(async () => { if (!path) return; try { setData(await api<T>(path)); setError('') } catch (e) { setError((e as Error).message) } }, [path])
  useEffect(() => { void load(); if (!pollMs) return; const t = window.setInterval(load, pollMs); return () => window.clearInterval(t) }, [load, pollMs])
  return { data, error, reload: load }
}

/** false in download-only mode: no YouTube sign-in; customers download the video and upload it in YouTube Studio. */
const useYouTubeConnect = () => useConfig()?.flags?.youtube_connect !== false

const DOMAINS: [string, string][] = [['general_education', 'General education'], ['automotive', 'Automotive'], ['technology', 'Technology'], ['science', 'Science'],
  ['history', 'History'], ['home_repair', 'Home repair'], ['personal_finance', 'Personal finance']]

export function CustomerApp() {
  const navigate = useNavigate()
  const me = useData<AnyRecord>('/api/auth/me')
  const yt = useYouTubeConnect()
  useEffect(() => { if (me.error && /log in|401/i.test(me.error)) navigate(`/login?next=${encodeURIComponent(window.location.pathname)}`) }, [me.error])
  if (!me.data) return <div className="saas-loading"><LoaderCircle className="spin" size={18} /> Loading…</div>
  const logout = async () => { await api('/api/auth/logout', { method: 'POST' }).catch(() => undefined); navigate('/login') }
  const nav = ([['/app', 'Home', Home], ['/app/topics', 'Topics', Library], ['/app/videos', 'Videos', Film], ['/app/characters', 'Characters', Smile], ['/app/automation', 'Schedules', CalendarClock],
    ['/app/analytics', 'Analytics', BarChart3], ['/app/channels', 'Channels', Radio], ['/app/settings', 'Settings', Settings]] as [string, string, any][])
    .filter(([to]) => yt || !['/app/automation', '/app/analytics', '/app/channels'].includes(to))
  return <div className="saas-shell"><aside className="saas-side"><Link to="/app" className="brand"><img className="brand-logo" src="/assets/brand/icon-128.png" alt="" /><span className="brand-name">Face<span>Free</span></span></Link>
    <nav>{nav.map(([to, label, Icon]) => <NavLink key={to} end={to === '/app'} to={to} className={({ isActive }) => `nav-link ${isActive ? 'active' : ''}`}><Icon size={17} /><span>{label}</span></NavLink>)}
      {me.data.isAdmin && <NavLink to="/app/admin" className={({ isActive }) => `nav-link admin ${isActive ? 'active' : ''}`}><ShieldCheck size={17} /><span>Admin</span></NavLink>}</nav>
    <div className="saas-side-foot"><small>{me.data.workspace.name}</small><small>{me.data.email}</small><button className="button small" onClick={() => void logout()}><LogOut size={13} /> Log out</button></div></aside>
    <main className="saas-main">{me.data.workspace.status === 'deletion_pending' && <div className="warn-box">This workspace is scheduled for deletion. Cancel in Settings → Account.</div>}
      {!me.data.emailVerified && <div className="info-box">Please verify your email address (check your inbox). <button className="text-link" onClick={() => void api('/api/auth/verify-email/resend', { method: 'POST' }).then(() => alert('A new link is on its way.')).catch((e) => alert((e as Error).message))}>Send a new link</button></div>}
      {(me.data.workspace.status === 'suspended' || me.data.workspace.generationDisabled || me.data.workspace.publishingDisabled) && <div className="warn-box">Some features are paused for this workspace. Your data is safe. Contact support from Settings.</div>}
      <Routes>
        <Route index element={me.data.onboarded ? <HomePage /> : <Onboarding onDone={me.reload} />} />
        <Route path="topics" element={<TopicsPage />} /><Route path="videos" element={<VideosPage />} /><Route path="videos/:id" element={<VideoPage />} /><Route path="characters" element={<CharactersPage />} />
        <Route path="automation" element={<AutomationPage />} /><Route path="analytics" element={<AnalyticsPage />} /><Route path="channels" element={<ChannelsPage />} />
        <Route path="settings/*" element={<SettingsPage me={me.data} />} />{me.data.isAdmin && <Route path="admin" element={<AdminPage />} />}
      </Routes></main></div>
}

// ---------------------------------------------------------------- onboarding
function Onboarding({ onDone }: { onDone: () => void }) {
  const [step, setStep] = useState(0), yt = useYouTubeConnect()
  const steps = yt ? ['Welcome', 'Plan', 'Connect YouTube', 'Channel profile', 'First topic', 'Generate'] : ['Welcome', 'Plan', 'First topic', 'Generate']
  const cur = steps[step]
  const finish = async () => { await api('/api/onboarding/complete', { method: 'POST' }); onDone() }
  return <div className="onboard"><div className="onboard-steps">{steps.map((s, i) => <span key={s} className={i === step ? 'cur' : i < step ? 'done' : ''}>{i < step ? <Check size={12} /> : i + 1} {s}</span>)}</div>
    <div className="panel onboard-body">
      {cur === 'Welcome' && <><h1>Welcome to FaceFree</h1><p>{yt ? 'We’ll set up your plan, connect YouTube, and make your first video.' : 'We’ll set up your plan and make your first video. When it’s ready you download it and upload it to your channel in YouTube Studio.'} You can skip any step.</p></>}
      {cur === 'Plan' && <><h2>Choose or confirm your plan</h2><BillingPanel compact /></>}
      {cur === 'Connect YouTube' && <><h2>Connect YouTube</h2><ConnectButton /><p className="muted">Optional. Without it you download each video and upload it yourself. You can also do this later from Channels.</p></>}
      {cur === 'Channel profile' && <><h2>Pick your channel and its topic profile</h2><ChannelList /></>}
      {cur === 'First topic' && <FirstTopicStep onSaved={() => setStep(step + 1)} />}
      {cur === 'Generate' && <><h2>Generate your first video</h2><CreateVideo /></>}
      <div className="wizard-nav">{step > 0 ? <button className="button" onClick={() => setStep(step - 1)}>Back</button> : <span />}<div className="wizard-nav-right">
        {step < steps.length - 1 && <button className="button" onClick={() => setStep(step + 1)}>Skip</button>}
        {step < steps.length - 1 ? <button className="button primary" onClick={() => setStep(step + 1)}>Continue</button> : <button className="button primary" onClick={() => void finish()}>Go to dashboard</button>}</div></div>
    </div></div>
}

function FirstTopicStep({ onSaved }: { onSaved: () => void }) {
  const topics = useData<AnyRecord[]>('/api/topics')
  const existing = topics.data || []
  if (existing.length) return <><h2>Your topics</h2><p className="muted">You already have {existing.length === 1 ? 'a topic' : `${existing.length} topics`}. Continue to generate a video, or add another from Topics later.</p>
    {existing.slice(0, 5).map((t) => <div key={t.id} className="row"><span>{t.title}</span><em>{t.status}</em></div>)}</>
  return <><h2>Create your first topic</h2><NewTopic onCreated={onSaved} /></>
}

// ---------------------------------------------------------------- home / create video
function HomePage() {
  const jobs = useData<AnyRecord[]>('/api/jobs', 3000)
  const videos = useData<AnyRecord[]>('/api/videos')
  const active = (jobs.data || []).filter((j) => !['READY', 'FAILED', 'CANCELED', 'NEEDS_ATTENTION'].includes(j.state) && j.kind === 'generate')
  const stopped = (jobs.data || []).filter((j) => ['FAILED', 'NEEDS_ATTENTION'].includes(j.state) && j.kind === 'generate').slice(0, 3)  // retry reuses the job's credit
  const shown = [...active, ...stopped]
  return <div className="page-stack"><div className="panel create-card"><h1>Create a Video</h1><CreateVideo onStarted={jobs.reload} /></div>
    <div className="saas-grid"><div className="panel"><h2>Current generation</h2>{shown.length ? shown.map((j) => <JobProgress key={j.id} job={j} onChange={jobs.reload} />) : <p className="muted">Nothing is generating.</p>}</div>
      <div className="panel"><h2>Recent videos</h2>{(videos.data || []).slice(0, 5).map((v) => <Link key={v.id} className="row-link" to={`/app/videos/${v.id}`}><Film size={15} /><span>{v.title}</span><em>{v.status}</em></Link>)}{!videos.data?.length && <p className="muted">No videos yet.</p>}</div>
      <Notifications /></div></div>
}

function CreateVideo({ onStarted }: { onStarted?: () => void }) {
  const yt = useYouTubeConnect()
  const topics = useData<AnyRecord[]>('/api/topics'), channels = useData<AnyRecord[]>(yt ? '/api/channels' : ''), ws = useData<AnyRecord>('/api/workspace')
  const [topicId, setTopicId] = useState(''), [channelId, setChannelId] = useState(''), [busy, setBusy] = useState(false), [msg, setMsg] = useState('')
  const ready = (topics.data || []).filter((t) => t.status === 'ready')
  const usage = ws.data?.usage
  const go = async () => {
    setBusy(true); setMsg('')
    try { await api('/api/generate', { body: { topicId, channelId: channelId || null, requestId: requestId() } }); setMsg('Queued. You can leave this page.'); onStarted?.(); void topics.reload() }
    catch (e) { setMsg((e as Error).message) } finally { setBusy(false) }
  }
  return <div className="create-steps">
    <div className="create-step"><span className="eyebrow">STEP 1 — TOPIC</span><select value={topicId} onChange={(e) => setTopicId(e.target.value)}><option value="">Choose a topic…</option>{ready.map((t) => <option key={t.id} value={t.id}>{t.title}</option>)}</select><Link to="/app/topics" className="text-link">Create a new topic</Link></div>
    {yt ? <div className="create-step"><span className="eyebrow">STEP 2 — CHANNEL</span><select value={channelId} onChange={(e) => setChannelId(e.target.value)}><option value="">No channel (download and upload it yourself)</option>{(channels.data || []).filter((c) => c.status === 'connected').map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}</select></div>
      : <div className="create-step"><span className="eyebrow">STEP 2 — REVIEW</span><small className="muted">When it’s ready, watch it, approve it, then download the MP4, thumbnail and description to upload in YouTube Studio.</small></div>}
    <div className="create-step"><span className="eyebrow">STEP 3 — GENERATE</span><button className="generate-button" disabled={!topicId || busy || !usage?.access?.canGenerate} onClick={() => void go()}>{busy ? <LoaderCircle className="spin" size={20} /> : <Wand2 size={20} />} GENERATE VIDEO</button>
      <small className="muted">{usage ? `${usage.videoCreditsRemaining} of ${usage.videoCreditsTotal} video credits left this period. ${usage.access?.reason || ''}` : ''}</small>{msg && <small>{msg}</small>}</div></div>
}

const FRIENDLY_STEPS = ['Researching', 'Writing', 'Creating narration', 'Finding visuals', 'Rendering', 'Checking quality']
function JobProgress({ job, onChange }: { job: AnyRecord; onChange: () => void }) {
  const cancel = async () => { await api(`/api/jobs/${job.id}/cancel`, { method: 'POST' }).catch(() => undefined); onChange() }
  const [retryMsg, setRetryMsg] = useState('')
  const retry = async () => { setRetryMsg(''); try { await api(`/api/jobs/${job.id}/retry`, { method: 'POST' }) } catch (e) { setRetryMsg((e as Error).message) } onChange() }
  const drop = async () => { if (!window.confirm('Drop this video and get your video credit back? The work done so far is discarded.')) return; setRetryMsg(''); try { await api(`/api/jobs/${job.id}/drop`, { method: 'POST' }) } catch (e) { setRetryMsg((e as Error).message) } onChange() }
  const isStopped = ['FAILED', 'NEEDS_ATTENTION'].includes(job.state)
  const heading = <>{job.title ? <><b className="job-title">{job.title}</b><span className="eyebrow">{job.label}</span></> : <b>{job.label}</b>}</>
  if (isStopped) return <div className="job-card">{heading}{job.message && <small className="muted">{job.message}</small>}
    <div className="job-actions"><button className="button small" onClick={() => void retry()}><RefreshCw size={13} /> Try again</button>
      {job.kind === 'generate' && <button className="button small danger-quiet" onClick={() => void drop()}><X size={13} /> Drop it, return my credit</button>}</div>{retryMsg && <small>{retryMsg}</small>}</div>
  return <div className="job-card">{heading}<ol className="gen-steps">{(job.steps || []).map((s: AnyRecord, i: number) => <li key={s.key} className={`gen-step ${s.state === 'done' ? 'done' : s.state === 'active' ? 'active' : ''}`}><span className="gen-dot">{s.state === 'done' ? <Check size={12} /> : s.state === 'active' ? <LoaderCircle className="spin" size={12} /> : null}</span><span>{FRIENDLY_STEPS[i] || s.label}</span></li>)}</ol>
    {job.message && <small className="muted">{job.message}</small>}{!job.cancelRequested && <button className="button small" onClick={() => void cancel()}><X size={13} /> Cancel</button>}</div>
}

function Notifications() {
  const n = useData<AnyRecord[]>('/api/notifications', 15000)
  return <div className="panel"><h2><Bell size={15} /> Notifications</h2>{(n.data || []).slice(0, 8).map((x) => <div key={x.id} className={`notif ${x.read ? 'read' : ''}`}><b>{x.title}</b><small>{x.body}</small></div>)}{!n.data?.length && <p className="muted">Nothing new.</p>}</div>
}

// ---------------------------------------------------------------- topics
function NewTopic({ onCreated }: { onCreated?: () => void }) {
  const [title, setTitle] = useState(''), [domain, setDomain] = useState('general_education'), [notes, setNotes] = useState(''), [characterId, setCharacterId] = useState(''), [clipModel, setClipModel] = useState(''), [msg, setMsg] = useState(''), [busy, setBusy] = useState(false)
  const chars = useData<AnyRecord>('/api/characters')
  const ready = chars.data?.allowed ? (chars.data.characters || []).filter((c: AnyRecord) => c.status === 'ready') : []
  const clips = useData<AnyRecord>('/api/clips')
  const submit = async (e: FormEvent) => { e.preventDefault(); if (busy) return; setBusy(true); try { await api('/api/topics', { body: { title, domain, notes, characterId: characterId || null, clipModel: clipModel || null } }); setTitle(''); setNotes(''); setMsg('Saved.'); onCreated?.() } catch (e2) { setMsg((e2 as Error).message) } finally { setBusy(false) } }
  return <form className="form-stack" onSubmit={submit}><label>Topic / video idea<input value={title} minLength={8} maxLength={240} placeholder="Why does my car shake at 60 mph?" onChange={(e) => setTitle(e.target.value)} required /></label>
    <label>Profile<select value={domain} onChange={(e) => setDomain(e.target.value)}>{DOMAINS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
    {ready.length > 0 && <label>Character <span className="optional">Optional</span><select value={characterId} onChange={(e) => setCharacterId(e.target.value)}><option value="">No character</option>{ready.map((c: AnyRecord) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>}
    {clips.data?.allowed && <label>AI video clips<select value={clipModel} onChange={(e) => setClipModel(e.target.value)}>{(clips.data.models || []).map((m: AnyRecord) => <option key={m.key} value={m.key === clips.data?.defaultModel ? '' : m.key}>{m.label}{m.unitsPerClip > 1 ? ` (uses ${m.unitsPerClip} clips from your allowance each)` : ''}</option>)}<option value="none">No clips (still images only)</option></select>
      <small className="muted">{clips.data.allowance.remaining} of {clips.data.allowance.limit} clips left this month. Up to {clips.data.maxClipsPerVideo} AI images per video are animated into {clips.data.models?.[0]?.seconds ?? 5}-second clips.</small></label>}
    <label>Notes <span className="optional">Optional</span><textarea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} /></label><button className="button primary" disabled={busy}>Save Topic</button>{msg && <small>{msg}</small>}</form>
}

function TopicsPage() {
  const topics = useData<AnyRecord[]>('/api/topics'), chars = useData<AnyRecord>('/api/characters')
  const names: Record<string, string> = Object.fromEntries((chars.data?.characters || []).map((c: AnyRecord) => [c.id, c.name]))
  const del = async (id: string) => { await api(`/api/topics/${id}`, { method: 'DELETE' }).catch((e) => alert((e as Error).message)); void topics.reload() }
  return <div className="page-stack"><h1>Topics</h1><div className="saas-grid"><div className="panel"><h2>New topic</h2><NewTopic onCreated={topics.reload} /></div>
    <div className="panel span-2"><h2>Your topics</h2>{(topics.data || []).map((t) => <div key={t.id} className="row"><span>{t.title}{t.characterId && names[t.characterId] && <small className="muted"> · with {names[t.characterId]}</small>}{t.clipModel && <small className="muted"> · {t.clipModel === 'none' ? 'no clips' : `${t.clipModel} clips`}</small>}</span><em>{t.status}</em>{t.status === 'ready' && <button className="icon-button" aria-label="Delete topic" onClick={() => void del(t.id)}><X size={14} /></button>}</div>)}</div></div></div>
}

// ---------------------------------------------------------------- characters (Pro)
const STYLE_LABELS: Record<string, string> = { illustrated: 'Illustrated', cartoon: 'Cartoon', '3d': '3D animated', anime: 'Anime', realistic: 'Realistic' }

function CharactersPage() {
  const chars = useData<AnyRecord>('/api/characters', 4000)
  const [name, setName] = useState(''), [description, setDescription] = useState(''), [style, setStyle] = useState('illustrated'), [msg, setMsg] = useState(''), [busy, setBusy] = useState(false)
  const d = chars.data
  if (!d) return <p className="muted">{chars.error || 'Loading…'}</p>
  const list: AnyRecord[] = d.characters || []
  const create = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setMsg('')
    try { await api('/api/characters', { body: { name, description, style } }); setName(''); setDescription(''); setMsg('Drawing your character. This takes about a minute.'); void chars.reload() }
    catch (e2) { setMsg((e2 as Error).message) } finally { setBusy(false) }
  }
  const act = async (path: string, method: string) => { try { await api(path, { method }) } catch (e) { alert((e as Error).message) } void chars.reload() }
  return <div className="page-stack"><h1>Characters</h1>
    <p className="muted">Design a recurring host or mascot once. FaceFree draws it, then puts the same character into the AI scenes of every video you give it.</p>
    {!d.allowed ? <div className="panel"><h2>Included in Pro</h2><p>{d.reason}</p><Link to="/app/settings" className="button primary">See plans</Link></div> : <div className="saas-grid">
      <div className="panel"><h2>New character</h2>{list.length >= d.max ? <p className="muted">You have {d.max} characters, the most you can keep. Delete one to make another.</p> :
        <form className="form-stack" onSubmit={create}><label>Name<input value={name} minLength={2} maxLength={60} placeholder="Professor Pixel" onChange={(e) => setName(e.target.value)} required /></label>
          <label>Look and personality<textarea rows={4} value={description} minLength={10} maxLength={600} placeholder="A friendly robot teacher with a round teal body, big round glasses and a yellow bow tie" onChange={(e) => setDescription(e.target.value)} required /></label>
          <label>Style<select value={style} onChange={(e) => setStyle(e.target.value)}>{(d.styles || []).map((st: string) => <option key={st} value={st}>{STYLE_LABELS[st] || st}</option>)}</select></label>
          <small className="muted">Describe an original character, not a real person or an existing film or cartoon character. Drawing it uses one AI image from your plan’s AI budget.</small>
          <button className="button primary" disabled={busy}>{busy ? <LoaderCircle className="spin" size={14} /> : <Wand2 size={14} />} Draw character</button>{msg && <small>{msg}</small>}</form>}</div>
      <div className="panel span-2"><h2>Your characters</h2>{!list.length && <p className="muted">No characters yet.</p>}
        <div className="character-grid">{list.map((c) => <div key={c.id} className="character-card">
          {c.imageUrl ? <img src={c.imageUrl} alt={c.name} /> : <div className="character-placeholder">{c.status === 'drawing' ? <><LoaderCircle className="spin" size={18} /> Drawing…</> : 'No image'}</div>}
          <b>{c.name}</b><small className="muted">{STYLE_LABELS[c.style] || c.style}</small>{c.message && <small>{c.message}</small>}
          <div className="character-actions">{c.status !== 'drawing' && <button className="button small" onClick={() => void act(`/api/characters/${c.id}/redraw`, 'POST')}><RefreshCw size={13} /> Redraw</button>}
            <button className="button small" onClick={() => { if (confirm(`Delete ${c.name}? Topics that use it go back to no character.`)) void act(`/api/characters/${c.id}`, 'DELETE') }}><X size={13} /> Delete</button></div></div>)}</div>
        <small className="muted">To use a character, pick it when you create a topic.</small></div></div>}</div>
}

// ---------------------------------------------------------------- videos
function VideosPage() {
  const videos = useData<AnyRecord[]>('/api/videos', 8000)
  const [open, setOpen] = useState<AnyRecord | null>(null)
  return <div className="page-stack"><h1>Videos</h1><div className="video-tiles">{(videos.data || []).map((v) => <button type="button" key={v.id} className="video-tile" onClick={() => setOpen(v)} title={v.title}>
    <div className="cr-thumb">{v.thumbnailUrl ? <img src={v.thumbnailUrl} alt="" loading="lazy" /> : <Film size={20} />}{v.status === 'ready' || v.status === 'published' || v.status === 'approved' ? <span className="play-badge"><Play size={14} /></span> : null}</div>
    <div className="vc-body"><b>{v.title}</b><small>{v.status}</small></div></button>)}</div>{!videos.data?.length && <p className="muted">No videos yet.</p>}
    {open && <VideoModal video={open} onClose={() => setOpen(null)} />}</div>
}

function VideoModal({ video, onClose }: { video: AnyRecord; onClose: () => void }) {
  const v = useData<AnyRecord>(`/api/videos/${video.id}`)
  useEffect(() => { const k = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }; window.addEventListener('keydown', k); return () => window.removeEventListener('keydown', k) }, [onClose])
  const d = v.data
  return <div className="video-modal-backdrop" onClick={onClose}><div className="video-modal" role="dialog" aria-modal="true" aria-label={video.title} onClick={(e) => e.stopPropagation()}>
    <div className="video-modal-head"><b>{video.title}</b><button type="button" className="icon-button" aria-label="Close" onClick={onClose}><X size={16} /></button></div>
    {d?.videoUrl ? <StableVideo url={d.videoUrl} poster={d.thumbnailUrl || undefined} autoPlay /> : <p className="muted">{v.error || (d ? `The video is not ready yet (${d.status}).` : 'Loading…')}</p>}
    <div className="video-modal-foot"><small className="muted">{video.status}</small><Link className="button small primary" to={`/app/videos/${video.id}`}>Approve, download &amp; details</Link></div></div></div>
}

const CATEGORIES: [string, string][] = [['27', 'Education'], ['28', 'Science & Technology'], ['26', 'Howto & Style'], ['2', 'Autos & Vehicles'], ['22', 'People & Blogs'],
  ['24', 'Entertainment'], ['25', 'News & Politics'], ['19', 'Travel & Events'], ['15', 'Pets & Animals'], ['17', 'Sports'], ['1', 'Film & Animation'], ['10', 'Music'], ['20', 'Gaming'], ['23', 'Comedy'], ['29', 'Nonprofits & Activism']]
const ATTEMPT_LABEL: Record<string, string> = { QUEUED: 'Waiting to upload', VALIDATING: 'Checking', UPLOADING: 'Uploading', PROCESSING: 'YouTube is processing', SCHEDULED: 'Scheduled',
  PUBLISHED: 'Posted', FAILED: 'Not posted', AMBIGUOUS: 'Uncertain — needs reconciling', CANCELED: 'Canceled' }

function DownloadPanel({ id }: { id: string }) {
  const p = useData<AnyRecord>(`/api/videos/${id}/package`)
  const [copied, setCopied] = useState('')
  const copy = async (label: string, text: string) => { try { await navigator.clipboard.writeText(text); setCopied(label) } catch { setCopied('') } }
  if (!p.data) return p.error ? <p className="muted">{p.error}</p> : null
  const d = p.data
  return <div className="panel download-panel"><h2><Download size={16} /> Download for YouTube</h2>
    <p className="muted">Upload it yourself in YouTube Studio. No channel connection needed.</p>
    <div className="row">{d.videoDownloadUrl && <a className="button primary" href={d.videoDownloadUrl} download><Download size={14} /> Download MP4</a>}
      {d.thumbnailDownloadUrl && <a className="button" href={d.thumbnailDownloadUrl} download><Download size={14} /> Download thumbnail</a>}</div>
    <label>Title<div className="row"><input readOnly value={d.title} /><button className="button small" onClick={() => void copy('title', d.title)}><Copy size={13} /> {copied === 'title' ? 'Copied' : 'Copy'}</button></div></label>
    <label>Description<textarea readOnly rows={6} value={d.description} /><button className="button small" disabled={!d.description} onClick={() => void copy('description', d.description)}><Copy size={13} /> {copied === 'description' ? 'Copied' : 'Copy description'}</button></label>
    {!!d.tags?.length && <label>Tags<div className="row"><input readOnly value={d.tags.join(', ')} /><button className="button small" onClick={() => void copy('tags', d.tags.join(', '))}><Copy size={13} /> {copied === 'tags' ? 'Copied' : 'Copy'}</button></div></label>}
    <h3>How to upload</h3><ol className="upload-steps">{(d.steps || []).map((s: string) => <li key={s}>{s}</li>)}</ol>
    <small className="muted">Links expire after a few minutes. Reload the page for fresh ones.</small></div>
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

/** Pick the thumbnail: grab the frame the player is paused on, upload an image, or go back to the rendered original. */
function ChannelChoice({ video, onChanged }: { video: AnyRecord; onChanged: () => void }) {
  const channels = useData<AnyRecord[]>('/api/channels')
  const connected = (channels.data || []).filter((c) => c.status === 'connected')
  const [pick, setPick] = useState(''), [err, setErr] = useState('')
  const current = connected.find((c) => c.id === video.channelId)
  const save = async (channelId: string) => { setErr(''); try { await api(`/api/videos/${video.id}/channel`, { body: { channelId } }); onChanged() } catch (e) { setErr((e as Error).message) } }
  if (!channels.data) return null
  if (!connected.length) return <small className="muted">Posting needs a connected channel. <Link to="/app/channels" className="text-link">Connect one on the Channels page</Link>, or download the video below and upload it yourself.</small>
  const value = pick || video.channelId || connected[0].id
  return <label>Channel<span className="row"><select value={value} onChange={(e) => setPick(e.target.value)}>{connected.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}</select>
    {(!current || value !== video.channelId) && <button className="button small" type="button" onClick={() => void save(value)}>Use this channel</button>}</span>
    {!current && <small className="muted">This video isn’t linked to a channel yet. Pick one, then click “Use this channel”.</small>}{err && <small>{err}</small>}</label>
}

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
  return <div className="panel thumb-panel"><h2>Thumbnail</h2>
    <div className="thumb-row">{video.thumbnailUrl ? <img className="thumb-current" src={video.thumbnailUrl} alt="Current thumbnail" /> : <div className="thumb-current thumb-empty"><Film size={20} /></div>}
      <div className="thumb-actions">
        <button type="button" className="button" disabled={!!busy || !video.videoUrl} onClick={grab}>{busy === 'frame' ? <LoaderCircle size={14} className="spin" /> : <Camera size={14} />} Use the paused frame</button>
        <button type="button" className="button" disabled={!!busy} onClick={() => fileRef.current?.click()}>{busy === 'upload' ? <LoaderCircle size={14} className="spin" /> : <ImagePlus size={14} />} Upload an image</button>
        {video.customThumbnail && <button type="button" className="button" disabled={!!busy} onClick={() => void reset()}><RotateCcw size={14} /> Use the original</button>}
        <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={(e) => pick(e.target.files?.[0])} />
      </div></div>
    <small className="muted">Pause the video on any moment and click Use the paused frame, or upload your own image. It is cropped to 16:9 (1280×720) for YouTube.</small>
    {msg && <p className="thumb-msg">{msg}</p>}</div>
}

function VideoPage() {
  const { id = '' } = useParams()
  const v = useData<AnyRecord>(`/api/videos/${id}`, 5000)
  const yt = useYouTubeConnect()
  const cfg = useConfig()
  const playerRef = useRef<HTMLVideoElement>(null)
  const attempts = useData<AnyRecord[]>(`/api/videos/${id}/publish-attempts`, 5000)
  const [form, setForm] = useState({ title: '', description: '', tags: '', categoryId: '27', visibility: 'private', when: 'now', publishAt: '',
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC', containsSyntheticMedia: true })
  const [msg, setMsg] = useState(''), [watched, setWatched] = useState(false), [checklist, setChecklist] = useState<AnyRecord | null>(null)
  useEffect(() => { if (v.data && !form.title) setForm((f) => ({ ...f, title: v.data!.title?.slice(0, 100) || '' })) }, [v.data])
  if (!v.data) return <p className="muted">{v.error || 'Loading…'}</p>
  const body = () => ({ title: form.title, description: form.description, tags: form.tags.split(',').map((t) => t.trim()).filter(Boolean), categoryId: form.categoryId,
    visibility: form.visibility, publishAt: form.when === 'schedule' ? form.publishAt : null, timezone: form.timezone, containsSyntheticMedia: form.containsSyntheticMedia, requestId: requestId() })
  const approve = async () => { try { const r = await api(`/api/videos/${id}/approve`, { method: 'POST' }); if (r.autopostMessage) setMsg(r.autopostMessage); void v.reload() } catch (e) { setMsg((e as Error).message) } }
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
  return <div className="page-stack"><Link to="/app/videos" className="text-link">← Videos</Link><h1>{d.title}</h1>
    <div className="ready-layout"><div className="ready-main"><div className="panel">{d.videoUrl ? <StableVideo url={d.videoUrl} poster={d.thumbnailUrl || undefined} videoRef={playerRef} /> : <p className="muted">The video is not ready yet ({d.status}).</p>}</div>
      {d.status === 'ready' && d.videoUrl && <ThumbnailPanel video={d} videoRef={playerRef} onChanged={() => void v.reload()} />}</div>
      <div className="panel"><h2>{d.status === 'published' ? 'Posted' : d.status === 'ready' ? 'Video ready' : d.status === 'publish_unknown' ? 'Upload uncertain' : d.status}</h2>
        {d.status === 'published' && <p>On YouTube as <code>{d.youtubeVideoId}</code>. <a href={`https://youtu.be/${d.youtubeVideoId}`} target="_blank" rel="noreferrer">View on YouTube</a></p>}
        {d.status === 'publish_unknown' && <div className="warn-box">YouTube did not confirm the last upload. Use <b>Reconcile</b> below before posting again — it is never retried automatically.</div>}
        {d.status === 'ready' && !d.accepted && <><label className="check-line"><input type="checkbox" checked={watched} onChange={(e) => setWatched(e.target.checked)} /> I watched this video and it is ready to post.</label><button className="button primary" disabled={!watched} onClick={() => void approve()}>Approve video</button></>}
        {d.status === 'ready' && d.accepted && !yt && <p>Approved. Download it below and upload it in YouTube Studio.</p>}
        {d.status === 'ready' && d.accepted && yt && <div className="form-stack"><label>Title<input value={form.title} maxLength={100} onChange={(e) => setForm({ ...form, title: e.target.value })} /></label>
          <label>Description <span className="optional">Optional</span><textarea rows={3} maxLength={5000} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></label>
          <label>Tags <span className="optional">comma separated</span><input value={form.tags} onChange={(e) => setForm({ ...form, tags: e.target.value })} /></label>
          <label>Category<select value={form.categoryId} onChange={(e) => setForm({ ...form, categoryId: e.target.value })}>{CATEGORIES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          <label>Visibility<select value={form.visibility} onChange={(e) => setForm({ ...form, visibility: e.target.value })}><option value="private">Private</option><option value="unlisted">Unlisted</option><option value="public">Public</option></select></label>
          {cfg?.youtubePrivateLock && <div className="info-box">Uploads arrive on YouTube as <b>Private</b> while FaceFree finishes Google’s YouTube review. Make the video public, or schedule it, in YouTube Studio.</div>}
          <label>When<select value={form.when} onChange={(e) => setForm({ ...form, when: e.target.value })}><option value="now">Publish now</option><option value="schedule">Schedule</option></select></label>
          {form.when === 'schedule' && <><label>Date and time<input type="datetime-local" value={form.publishAt} onChange={(e) => setForm({ ...form, publishAt: e.target.value })} /></label>
            <label>Timezone<input value={form.timezone} onChange={(e) => setForm({ ...form, timezone: e.target.value })} /></label><small className="muted">Scheduled videos upload as Private and go live at that time.</small></>}
          <label className="check-line"><input type="checkbox" checked={form.containsSyntheticMedia} onChange={(e) => setForm({ ...form, containsSyntheticMedia: e.target.checked })} /> Contains altered or synthetic content (AI narration/visuals). Declared to YouTube.</label>
          <button className="button" onClick={() => void check()}>Run pre-upload checklist</button>
          {checklist && <ul className="checklist">{checklist.items.map((i: AnyRecord) => <li key={i.key} className={i.ok ? 'ok' : 'bad'}>{i.ok ? <Check size={12} /> : <X size={12} />} {i.label}{i.detail ? ` — ${i.detail}` : ''}</li>)}</ul>}
          <ChannelChoice video={d} onChanged={() => { setChecklist(null); void v.reload() }} />
          <button className="post-button" disabled={!d.channelId || (checklist !== null && !checklist.ready)} onClick={() => void post()}><Youtube size={16} /> {form.when === 'schedule' ? 'SCHEDULE ON YOUTUBE' : 'POST TO YOUTUBE'}</button></div>}
        {msg && <p>{msg}</p>}
        {!!attempts.data?.length && <><h3>Uploads</h3>{attempts.data.map((a) => <div key={a.id} className="attempt"><div className="row"><b>{ATTEMPT_LABEL[a.state] || a.state}</b><em>{new Date(a.createdAt).toLocaleString()}</em></div>
          {a.publishAt && <small>Goes live {new Date(a.publishAt).toLocaleString()}</small>}{a.youtubeVideoId && <small> · <code>{a.youtubeVideoId}</code></small>}
          {a.diagnostic && <p className="muted">{a.diagnostic}</p>}{a.reconciliation && <p className="muted">{a.reconciliation}</p>}
          {a.state === 'AMBIGUOUS' && <div className="row"><button className="button small" onClick={() => void reconcile(a, 'check')}>Check YouTube</button>
            <button className="button small" onClick={() => { const yid = prompt('YouTube video id (from YouTube Studio)'); if (yid) void reconcile(a, 'link', yid.trim()) }}>Link video id</button>
            <button className="button small danger" onClick={() => { if (confirm('Only choose this after checking YouTube Studio: the video is NOT on your channel. A new upload can then be started.')) void reconcile(a, 'not_uploaded') }}>It was not uploaded</button></div>}
          {a.state === 'PROCESSING' && <button className="button small" onClick={() => void reconcile(a, 'refresh')}>Refresh status</button>}
          {a.canCancel && <button className="button small" onClick={() => void cancel(a)}>Cancel upload</button>}</div>)}</>}
      </div></div>
    {d.accepted && ['ready', 'published'].includes(d.status) && <DownloadPanel id={id} />}</div>
}

// ---------------------------------------------------------------- automation
const DAYS = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN']
const STRATS: Record<string, string> = { MANUAL_QUEUE: 'Your topic queue', MIXED: 'Queue first, then discovered topics', AUTO_DISCOVERY: 'Discovered topics' }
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
  return <div className="page-stack"><h1>Schedules <span className="beta">BETA</span></h1>
    <p className="muted">Pick the days and time. FaceFree makes each video ahead of time from your topics and posts it to your channel on schedule.</p>
    {allowed && !allowed.ok && <div className="info-box">{allowed.reason}</div>}{msg && <div className="warn-box">{msg}</div>}
    {!profiles.length && <div className="panel"><p className="muted">No schedules yet. Schedules are optional and start switched off.</p></div>}
    {profiles.map((p) => <div key={p.id} className="panel schedule-card">
      <div className="schedule-head"><div><h2>{p.name}</h2><small className="muted">{names[p.channelId] || 'Channel'} · {p.schedule.weekdays.map((d: string) => d[0] + d.slice(1).toLowerCase()).join(', ')} at {p.schedule.publish_time} ({p.schedule.timezone}) · {STRATS[p.topicStrategy] || p.topicStrategy}</small></div>
        <button type="button" className={`switch ${p.enabled ? 'on' : ''}`} role="switch" aria-checked={p.enabled} onClick={() => toggle(p)}><span />{p.enabled ? 'On' : 'Off'}</button></div>
      <div className="schedule-mode"><label>When a video is ready<select value={p.autoPublish ? 'auto' : 'wait'} onChange={(e) => setAuto(p, e.target.value === 'auto')}>
        <option value="wait">Wait for my approval, then post on schedule</option><option value="auto">Post automatically on schedule</option></select></label>
        <small className="muted">{p.autoPublish ? 'Uploads as Private as soon as it is ready and goes public at the scheduled time.' : 'You get an email when it is ready. Approve it and it posts at the scheduled time.'}</small></div>
      {p.statusReason && <div className="warn-box">{p.statusReason}</div>}
      {p.enabled && !!p.upcoming?.length && <div className="schedule-next"><span className="eyebrow">NEXT POSTS</span><div>{p.upcoming.map((u: string) => <span key={u} className="when-chip">{fmtWhen(u, p.schedule.timezone)}</span>)}</div></div>}
      {!!p.recent?.length && <div><span className="eyebrow">RECENT</span>{p.recent.map((r: AnyRecord) => <div key={r.publishAt} className="row slot-row">
        <span className="slot-when">{fmtWhen(r.publishAt, p.schedule.timezone)}</span>
        {r.videoId ? <Link to={`/app/videos/${r.videoId}`} className="text-link">{r.videoTitle}</Link> : <span className="muted">{r.reason || SLOT_LABEL[r.status]}</span>}
        <em>{r.videoId ? (r.videoStatus === 'published' && new Date(r.publishAt) > new Date() ? 'Scheduled on YouTube' : VIDEO_LABEL[r.videoStatus] || r.videoStatus) : SLOT_LABEL[r.status] || r.status}</em></div>)}</div>}
      <div className="job-actions"><button type="button" className="button small danger-quiet" onClick={() => remove(p)}><X size={13} /> Delete schedule</button></div></div>)}
    {allowed?.ok && <NewSchedule channels={(channels.data || []).filter((c) => c.status === 'connected')} warning={warning} onSaved={(m) => { setMsg(''); void a.reload(); if (m) setMsg(m) }} />}</div>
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
  if (!channels.length) return <div className="panel"><h2>New schedule</h2><p className="muted">Connect a YouTube channel first.</p><Link to="/app/channels" className="button primary">Connect a channel</Link></div>
  return <form className="panel form-stack" onSubmit={save}><h2>New schedule</h2>
    <label>Name<input value={form.name} minLength={2} maxLength={120} placeholder="Weekday explainers" onChange={(e) => set('name', e.target.value)} required /></label>
    <label>Channel<select value={form.channelId} onChange={(e) => set('channelId', e.target.value)} required><option value="">Choose…</option>{channels.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}</select></label>
    <div className="form-field"><span>Post on</span><div className="day-row">{DAYS.map((d) => <button type="button" key={d} className={form.weekdays.includes(d) ? 'on' : ''} aria-pressed={form.weekdays.includes(d)}
      onClick={() => set('weekdays', form.weekdays.includes(d) ? form.weekdays.filter((x) => x !== d) : [...form.weekdays, d])}>{d[0] + d.slice(1, 3).toLowerCase()}</button>)}</div></div>
    <div className="form-two"><label>Time<input type="time" value={form.publishTime} onChange={(e) => set('publishTime', e.target.value)} required /></label>
      <label>Timezone<input list="tz-list" value={form.timezone} onChange={(e) => set('timezone', e.target.value)} required /><datalist id="tz-list">{zones().map((z) => <option key={z} value={z} />)}</datalist></label></div>
    <label>When a video is ready<select value={form.autoPublish ? 'auto' : 'wait'} onChange={(e) => set('autoPublish', e.target.value === 'auto')}>
      <option value="wait">Wait for my approval, then post on schedule</option><option value="auto">Post automatically on schedule</option></select></label>
    {form.autoPublish && <div className="warn-box">{warning}</div>}
    <label>Topics<select value={form.topicStrategy} onChange={(e) => set('topicStrategy', e.target.value)}>{Object.entries(STRATS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
    <details className="advanced"><summary>Advanced</summary>
      <label>Start making each video (hours before it posts)<input type="number" min={1} max={168} value={form.productionLeadHours} onChange={(e) => set('productionLeadHours', Number(e.target.value))} /></label>
      <small className="muted">A video takes about 40 minutes to make. 24 hours leaves time to review it.</small>
      <label>Ready buffer <span className="optional">videos made ahead (default 0)</span><input type="number" min={0} max={3} value={form.readyBuffer} onChange={(e) => set('readyBuffer', Number(e.target.value))} /></label>
      {form.readyBuffer > 0 && <div className="warn-box">With a ready buffer of {form.readyBuffer}, switching this on starts making the next {form.readyBuffer} video(s) right away, each using a credit.</div>}</details>
    <small className="muted">Each scheduled video uses one video credit. If you run out of credits or topics, that post is skipped and you get an email.</small>
    <button className="button primary" disabled={busy || !form.weekdays.length}>{busy ? <LoaderCircle className="spin" size={14} /> : <CalendarClock size={14} />} Save schedule</button>{err && <small>{err}</small>}</form>
}

// ---------------------------------------------------------------- analytics
function AnalyticsPage() {
  const channels = useData<AnyRecord[]>('/api/channels')
  const [ch, setCh] = useState('')
  const sel = ch || channels.data?.[0]?.id || ''
  const a = useData<AnyRecord>(sel ? `/api/analytics?channelId=${sel}` : '')
  const insights = useData<AnyRecord>(sel && a.data?.derivedInsightsAvailable ? `/api/analytics/insights?channelId=${sel}` : '')
  const sync = async () => { try { await api(`/api/analytics/${sel}/sync`, { method: 'POST' }); void a.reload() } catch (e) { alert((e as Error).message) } }
  const t = a.data?.last28Days || {}, tr = a.data?.trends || {}
  const pct = (x: number | null | undefined) => (x === null || x === undefined ? '—' : `${x > 0 ? '+' : ''}${x}%`)
  return <div className="page-stack"><h1>Analytics</h1>{!channels.data?.length ? <p className="muted">Connect a channel to see analytics.</p> : <>
    <div className="row"><select value={sel} onChange={(e) => setCh(e.target.value)}>{channels.data.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}</select><button className="button small" onClick={() => void sync()}><Activity size={13} /> Sync now</button></div>
    <div className="info-box">{a.data?.latencyNote}</div>
    <div className="kpi-row small"><div className="kpi"><span>Views (28 days)</span><b>{(t.views ?? 0).toLocaleString()}</b><small>{pct(tr.viewsChangePct)} vs prior week</small></div>
      <div className="kpi"><span>Watch time (min)</span><b>{Math.round(t.watchTimeMinutes ?? 0).toLocaleString()}</b><small>{pct(tr.watchTimeChangePct)} vs prior week</small></div>
      <div className="kpi"><span>Avg view duration</span><b>{t.averageViewDurationSeconds ? `${Math.round(t.averageViewDurationSeconds)} s` : '—'}</b></div>
      <div className="kpi"><span>Avg % viewed</span><b>{t.averageViewPercentage ? `${t.averageViewPercentage}%` : '—'}</b></div>
      <div className="kpi"><span>Subscribers</span><b>{t.subscriberChange >= 0 ? '+' : ''}{t.subscriberChange ?? 0}</b></div></div>
    <div className="panel"><h2>Videos (API-derived)</h2><table className="an-table"><thead><tr><th>Video</th><th>Views</th><th>Watch min</th><th>Avg %</th><th>Subs</th></tr></thead>
      <tbody>{(a.data?.videos || []).map((x: AnyRecord) => <tr key={x.youtubeVideoId}><td>{x.title || <code>{x.youtubeVideoId}</code>}</td><td>{x.views}</td><td>{x.watchTimeMinutes}</td><td>{x.averageViewPercentage}</td><td>{x.subscriberChange}</td></tr>)}</tbody></table>
      {!a.data?.videos?.length && <p className="muted">Sync to load per-video numbers.</p>}</div>
    {insights.data && <div className="panel"><h2>Insights <span className="beta">DERIVED</span></h2><p className="muted">{insights.data.note}</p>{insights.data.labels.map((l: AnyRecord) => <div key={l.youtubeVideoId} className="row"><span>{l.title || l.youtubeVideoId}</span><em>{l.label}</em></div>)}</div>}</>}</div>
}

// ---------------------------------------------------------------- channels
function ConnectButton() {
  const [msg, setMsg] = useState('')
  const go = async () => { try { const r = await api('/api/channels/connect', { method: 'POST' }); window.location.href = r.authUrl } catch (e) { setMsg((e as Error).message) } }
  return <><button className="button primary" onClick={() => void go()}><Youtube size={15} /> Connect YouTube</button>{msg && <p className="muted">{msg}</p>}</>
}

function ChannelList() {
  const channels = useData<AnyRecord[]>('/api/channels')
  const patch = async (id: string, body: AnyRecord) => { await api(`/api/channels/${id}`, { method: 'PATCH', body }).catch((e) => alert((e as Error).message)); void channels.reload() }
  const disconnect = async (id: string) => { if (!confirm('Disconnect this channel? Its stored authorization is removed. Your channel and videos on YouTube are not deleted.')) return; await api(`/api/channels/${id}/disconnect`, { method: 'POST' }); void channels.reload() }
  if (!channels.data?.length) return <p className="muted">No channels connected yet.</p>
  return <div className="channel-cards">{channels.data.map((c) => <div key={c.id} className="channel-tile"><div className="ct-head"><Youtube size={18} /><div><b>{c.title}</b><small>{c.handle || ''}</small><code>{c.youtubeChannelId}</code></div></div>
    <div className="ct-flags"><span className={c.status === 'connected' ? 'ok' : 'off'}>{c.status}</span></div>
    <label>Topic profile<select value={c.domainProfile || ''} onChange={(e) => void patch(c.id, { domainProfile: e.target.value })}><option value="">Choose…</option>{DOMAINS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
    <label>Default visibility<select value={c.defaultVisibility} onChange={(e) => void patch(c.id, { defaultVisibility: e.target.value })}><option value="private">Private</option><option value="unlisted">Unlisted</option><option value="public">Public</option></select></label>
    {c.status === 'connected' ? <button className="button small" onClick={() => void disconnect(c.id)}>Disconnect</button> : <button className="button small" onClick={async () => { const r = await api(`/api/channels/${c.id}/reconnect`, { method: 'POST' }); window.location.href = r.authUrl }}>Reconnect</button>}</div>)}</div>
}

function ChannelsPage() {
  const [params] = useSearchParams()
  const status = params.get('connect')
  return <div className="page-stack"><h1>Channels</h1>
    {status === 'ok' && <div className={Number(params.get('added')) ? 'ok-box' : 'warn-box'}>Connected {params.get('added')} channel(s){Number(params.get('skipped')) ? `, skipped ${params.get('skipped')}` : ''}.
      {params.get('why') && <ul className="skip-reasons">{(params.get('why') || '').split('\n').filter(Boolean).map((w) => <li key={w}>{w}</li>)}</ul>}</div>}
    {status === 'error' && <div className="warn-box">The connection did not complete. Please start again.</div>}{status === 'denied' && <div className="info-box">You canceled the Google permission screen.</div>}
    <div className="panel"><ConnectButton /><p className="muted">You will sign in on Google’s own page. FaceFree never sees your Google password.</p></div><ChannelList /></div>
}

// ---------------------------------------------------------------- settings / billing / account
function BillingPanel({ compact = false }: { compact?: boolean }) {
  const b = useData<AnyRecord>('/api/billing')
  const [params] = useSearchParams()
  const portal = async () => { try { const r = await api('/api/billing/portal', { method: 'POST' }); window.location.href = r.url } catch (e) { alert((e as Error).message) } }
  const checkout = async (plan: string) => {
    try { const r = await api('/api/billing/checkout', { body: { plan } }); window.location.href = r.url }
    catch (e) { alert((e as Error).message) }
  }
  if (!b.data) return <p className="muted">{b.error || 'Loading…'}</p>
  const d = b.data
  return <div className="form-stack">{params.get('checkout') === 'success' && <div className="info-box">Thanks! Your plan updates as soon as Stripe confirms it (usually within a minute).</div>}
    <div className="billing-facts"><div><span>Current plan</span><b>{d.planName}</b></div><div><span>Status</span><b>{d.status}</b></div><div><span>Billing period</span><b>{d.periodEnd ? `until ${new Date(d.periodEnd).toLocaleDateString()}` : '—'}</b></div>
      <div><span>Video credits</span><b>{d.videoCreditsUsed} used · {d.videoCreditsRemaining} left</b></div><div><span>Channels</span><b>{d.channelsConnected} of {d.channelLimit}</b></div><div><span>Automation</span><b>{d.automationAvailable ? 'Available (beta)' : 'Not included'}</b></div>
      <div><span>Payments</span><b>{d.stripeMode === 'LIVE' ? 'Live' : `${d.stripeMode} — no real charges`}</b></div></div>
    {d.access?.reason && <div className="warn-box">{d.access.reason}</div>}{d.cancelAtPeriodEnd && <div className="info-box">Your subscription ends at the end of this period.</div>}
    <PlanCards current={d.plan} onChoose={(k) => void checkout(k)} />{!compact && <button className="button" onClick={() => void portal()}>Manage billing</button>}</div>
}

function NotificationPrefs() {
  const p = useData<AnyRecord>('/api/account/notifications')
  const LABELS: Record<string, string> = { video_ready: 'A video is ready to review', needs_attention: 'Something needs my attention', automation_stopped: 'Automation stopped or skipped a video',
    youtube_disconnected: 'YouTube access was removed', billing_problem: 'A payment problem' }
  const set = async (k: string, val: boolean) => { await api('/api/account/notifications', { method: 'PATCH', body: { email: { [k]: val } } }).catch(() => undefined); void p.reload() }
  if (!p.data) return <p className="muted">Loading…</p>
  return <div className="form-stack">{Object.entries(LABELS).map(([k, l]) => <label key={k} className="check-line"><input type="checkbox" checked={!!p.data!.email[k]} onChange={(e) => void set(k, e.target.checked)} /> Email me when: {l}</label>)}
    <small className="muted">Account security emails (verification, password reset) are always sent.</small></div>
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
    <button className="button" disabled={!password} onClick={() => void go()}>Export my data</button>{msg && <small>{msg}</small>}</div>
}

function ContactSupport() {
  const [subject, setSubject] = useState(''), [message, setMessage] = useState(''), [msg, setMsg] = useState('')
  const send = async () => { try { const r = await api('/api/support', { body: { subject, message } }); setMsg(`${r.message} Reference: ${r.requestId}`); setSubject(''); setMessage('') } catch (e) { setMsg((e as Error).message) } }
  return <div className="form-stack"><label>Subject<input value={subject} maxLength={200} onChange={(e) => setSubject(e.target.value)} /></label>
    <label>Message<textarea rows={4} maxLength={5000} value={message} onChange={(e) => setMessage(e.target.value)} /></label>
    <small className="muted">Never include passwords or keys. We attach only your workspace id and a request reference.</small>
    <button className="button" disabled={subject.length < 3 || message.length < 5} onClick={() => void send()}>Contact support</button>{msg && <small>{msg}</small>}</div>
}

function SettingsPage({ me }: { me: AnyRecord }) {
  const [password, setPassword] = useState(''), [msg, setMsg] = useState('')
  const del = async () => {
    try { await api('/api/auth/reauth', { body: { password } }); const r = await api('/api/workspace/delete', { method: 'POST' }); setMsg(r.message) } catch (e) { setMsg((e as Error).message) }
  }
  const cancelDel = async () => { try { await api('/api/workspace/delete/cancel', { method: 'POST' }); setMsg('Deletion canceled.') } catch (e) { setMsg((e as Error).message) } }
  return <div className="page-stack"><h1>Settings</h1><div className="panel"><h2>Billing</h2><BillingPanel /></div>
    <div className="panel"><h2>Email notifications</h2><NotificationPrefs /></div>
    <div className="panel"><h2>Your data</h2><ExportData /></div>
    <div className="panel"><h2>Contact support</h2><ContactSupport /></div>
    <div className="panel form-stack"><h2>Account</h2><p>{me.email} · role {me.role}</p>
      {me.workspace.status === 'deletion_pending' ? <button className="button" onClick={() => void cancelDel()}>Cancel deletion</button> : <><p className="muted">Deleting the workspace removes your topics, videos, files, connected-channel credentials and analytics copies after a short grace period. Your YouTube channels and videos on YouTube are not deleted.</p>
        <label>Confirm with your password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></label><button className="button danger" disabled={!password} onClick={() => void del()}>Delete workspace</button></>}
      {msg && <p>{msg}</p>}</div></div>
}

// ---------------------------------------------------------------- admin
function AdminPage() {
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
  if (!ov.data) return <p className="muted">Loading…</p>
  const o = ov.data, m = obs.data
  return <div className="page-stack"><h1>Admin</h1><div className="kpi-row"><div className="kpi"><span>Users</span><b>{o.users}</b></div><div className="kpi"><span>Workspaces</span><b>{o.workspaces}</b></div><div className="kpi"><span>Active subs</span><b>{o.activeSubscriptions}</b></div><div className="kpi"><span>Channels</span><b>{o.connectedChannels}</b></div><div className="kpi"><span>Active users 24h</span><b>{m?.activeUsers24h ?? '—'}</b></div></div>
    {m && <div className="panel"><h2>Operations</h2><div className="billing-facts">
      <div><span>Queue depth</span><b>{m.jobs.queueDepth}</b></div><div><span>Failed (24h)</span><b>{m.jobs.failed24h}</b></div><div><span>Workers healthy</span><b>{m.workers.healthy} / {m.workers.total}</b></div>
      <div><span>Scheduler</span><b>{m.scheduler.healthy ? 'healthy' : 'NOT SEEN'}</b></div><div><span>Uploads</span><b>{Object.entries(m.uploads.byState).map(([k, v]) => `${k} ${v}`).join(' · ') || '—'}</b></div>
      <div><span>YouTube quota (estimate)</span><b>{m.youtubeQuota.estimatedUnitsUsed} / {m.youtubeQuota.dailyLimitUnits}</b></div><div><span>Email ({m.email.mode})</span><b>{m.email.failures} failed</b></div>
      <div><span>Webhook problems 24h</span><b>{m.webhooks.failedOrIgnored24h}</b></div><div><span>OAuth failures 24h</span><b>{m.oauth.failures24h}</b></div><div><span>Storage</span><b>{(m.storage.bytes / 1e6).toFixed(1)} MB</b></div>
      <div><span>Measured costs</span><b>${m.costs.measuredTotalUsd} ({m.costs.jobsWithUnknownCost} unknown)</b></div></div>
      {m.youtubeQuota.warnings.map((w: string) => <div key={w} className="warn-box">{w}</div>)}</div>}
    {costs.data && <div className="panel"><h2>Costs (measured only)</h2><p>{costs.data.percentiles || `P50 $${costs.data.p50} · P90 $${costs.data.p90} · max $${costs.data.max}`}</p>{costs.data.guards.blockedReason && <div className="warn-box">Paid work is blocked: {costs.data.guards.blockedReason}</div>}</div>}
    {health.data && <div className="panel"><h2>Health</h2><div className="billing-facts"><div><span>Migration</span><b>{health.data.database.current ? 'current' : 'BEHIND'}</b></div><div><span>Storage</span><b>{health.data.storage.ok ? 'ok' : 'FAIL'}</b></div>
      <div><span>Email</span><b>{health.data.email.mode} · {health.data.email.providerConfigured ? 'configured' : 'not configured'}</b></div><div><span>Stripe</span><b>{health.data.stripe.mode}</b></div>
      <div><span>YouTube</span><b>{health.data.google.youtubeMode}</b></div><div><span>OAuth redirect</span><b>{health.data.google.redirectValid && health.data.google.redirectHttps ? 'valid (HTTPS)' : 'CHECK'}</b></div></div></div>}
    <div className="panel"><h2>Jobs</h2><p>{Object.entries(o.jobs).map(([k, v]) => `${k}: ${v}`).join(' · ')}</p><h3>Workers</h3>{o.workers.map((w: AnyRecord) => <div key={w.id} className="row"><code>{w.id}</code><em>{w.kind}</em><small>{new Date(w.lastSeen).toLocaleString()}</small></div>)}
      <div className="row"><button className="button small" onClick={() => void pause(true)}>Pause scheduler</button><button className="button small" onClick={() => void pause(false)}>Resume scheduler</button></div></div>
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
    <div className="panel"><h2>Reports</h2>{rep.data && <div className="billing-facts">{Object.entries(rep.data).map(([k, v]) => <div key={k}><span>{k}</span><b>{String(v)}</b></div>)}</div>}</div></div>
}
