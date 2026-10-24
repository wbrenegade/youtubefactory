import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import {
  Activity, AlertTriangle, ArrowRight, BarChart3, Bell, CalendarClock, Check, CheckCircle2, ChevronRight, CircleHelp, Clapperboard,
  Clock3, ExternalLink, Film, Gauge, Library, LoaderCircle, Plug, Plus, Radio, RefreshCw, Search, Settings2, ShieldCheck, Sparkles,
  TerminalSquare, ThumbsUp, TrendingDown, TrendingUp, Upload, Users, Wand2, WalletCards, X, Youtube,
} from 'lucide-react'
import {
  type AnyRecord, Button, Card, Empty, ErrorBox, Loading, Modal, PageTitle, PublishTab, SectionTitle, StatusBadge, dateLabel, formatDuration,
  getJson, money, postJson, timeAgo, useApi, useToast,
} from './shared'

// ---------------------------------------------------------------- helpers

async function postDetailed(path: string, body: AnyRecord = {}) {
  const res = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  const data = await res.json().catch(() => ({}))
  if (res.ok) window.dispatchEvent(new Event('factory-refresh'))
  return { ok: res.ok, status: res.status, data }
}
function detailMessage(data: AnyRecord): string {
  const d = data?.detail
  if (!d) return 'Request failed.'
  if (typeof d === 'string') return d
  if (Array.isArray(d)) return d.map((x: AnyRecord) => x.msg || String(x)).join('; ')
  return d.message || JSON.stringify(d)
}
function usePoll<T = AnyRecord>(path: string, ms: number) {
  const api = useApi<T>(path)
  useEffect(() => {
    if (!path || !ms) return
    const t = window.setInterval(() => void api.refresh(), ms)
    return () => window.clearInterval(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, ms])
  return api
}
export function compact(n?: number | null) {
  if (n == null || !Number.isFinite(Number(n))) return '—'
  const v = Number(n)
  if (Math.abs(v) >= 1e6) return `${(v / 1e6).toFixed(1)}M`
  if (Math.abs(v) >= 1e4) return `${(v / 1e3).toFixed(1)}K`
  return Math.round(v).toLocaleString()
}
function hours(n?: number | null) { return n == null ? '—' : `${n >= 100 ? Math.round(n).toLocaleString() : Number(n).toFixed(1)} h` }
function dur(n?: number | null) { return n == null ? '—' : formatDuration(n) }
function pct(n?: number | null) { return n == null ? '—' : `${Number(n).toFixed(0)}%` }
function dateTime(value?: string | null) {
  if (!value) return '—'
  const d = new Date(value)
  return Number.isNaN(d.valueOf()) ? value : d.toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}
const LABEL_TONE: Record<string, string> = { 'Strong Performer': 'good', Average: 'neutral', Underperforming: 'weak', 'Too Early To Judge': 'early' }
function PerfLabel({ label, reason }: { label?: string; reason?: string }) {
  if (!label) return null
  const Icon = label === 'Strong Performer' ? TrendingUp : label === 'Underperforming' ? TrendingDown : label === 'Average' ? Activity : Clock3
  return <span className={`perf-label perf-${LABEL_TONE[label] || 'neutral'}`} title={reason}><Icon size={12} />{label}</span>
}
function Thumb({ src, duration }: { src?: string | null; duration?: number | null }) {
  return <div className="cr-thumb">{src ? <img src={src} alt="" loading="lazy" /> : <Film size={22} />}{duration ? <span>{formatDuration(duration)}</span> : null}</div>
}

// ---------------------------------------------------------------- notifications for finished generations

export function GenerationWatcher() {
  const toast = useToast(), navigate = useNavigate()
  const last = useRef<{ id: string; status: string } | null>(null)
  useEffect(() => {
    let stop = false
    const poll = async () => {
      try {
        const { generation: g } = await getJson('/api/creator/generation/current')
        const prev = last.current
        if (g && prev && prev.id === g.id && prev.status === 'running' && g.status !== 'running') {
          window.dispatchEvent(new Event('factory-refresh'))
          if (g.status === 'ready') {
            const go = () => navigate(`/videos/${g.projectSlug}`)
            toast({ type: 'success', title: 'Your video is ready.', message: 'Click Videos → Ready to review it. Nothing is posted until you choose to.' })
            if ('Notification' in window && Notification.permission === 'granted') {
              const n = new Notification('Your video is ready.', { body: `${g.title} — click to review.` })
              n.onclick = () => { window.focus(); go() }
            }
          } else if (g.status === 'needs_attention') {
            toast({ type: 'error', title: 'Needs your attention', message: g.attention?.title || 'Generation stopped.' })
            if ('Notification' in window && Notification.permission === 'granted') new Notification('YouTubeFactory needs your attention', { body: g.attention?.title || g.title })
          }
        }
        last.current = g ? { id: g.id, status: g.status } : null
      } catch { /* backend starting */ }
      if (!stop) window.setTimeout(poll, last.current?.status === 'running' ? 2500 : 8000)
    }
    void poll()
    return () => { stop = true }
  }, [])
  return null
}

// ---------------------------------------------------------------- topic picker + create topic

const TOPIC_FILTERS = ['All', 'Unused', 'Queued', 'Completed', 'Published'] as const
function topicMatches(t: AnyRecord, f: string) {
  if (f === 'Unused') return !t.used && ['ready', 'queued'].includes(t.status)
  if (f === 'Queued') return (t.source === 'manual' && t.status === 'queued') || ['in_production', 'paused', 'needs_attention'].includes(t.status)
  if (f === 'Completed') return ['generated', 'completed', 'legacy'].includes(t.status)
  if (f === 'Published') return t.status === 'published'
  return true
}
function sortTopics(rows: AnyRecord[], sort: string) {
  const r = [...rows]
  if (sort === 'Newest') return r.sort((a, b) => String(b.createdAt || '').localeCompare(String(a.createdAt || '')))
  if (sort === 'Oldest') return r.sort((a, b) => String(a.createdAt || '9').localeCompare(String(b.createdAt || '9')))
  if (sort === 'A–Z') return r.sort((a, b) => String(a.title).localeCompare(String(b.title)))
  return r.sort((a, b) => (Number(a.used) - Number(b.used)) || (Number(b.rankScore || 0) - Number(a.rankScore || 0)) || String(a.title).localeCompare(String(b.title)))
}

function TopicCard({ t, onPick, actionLabel = 'Choose' }: { t: AnyRecord; onPick?: (t: AnyRecord) => void; actionLabel?: string }) {
  const tone = t.status === 'published' ? 'published' : t.used ? 'used' : ['in_production', 'needs_attention', 'paused'].includes(t.status) ? 'busy' : 'ready'
  return <button type="button" className={`topic-card tone-${tone}`} onClick={() => onPick?.(t)}>
    <div className="topic-card-top"><span className="topic-domain">{t.domainLabel}</span><span className={`topic-status st-${tone}`}>{t.statusLabel}</span></div>
    <b>{t.title}</b>
    <div className="topic-card-foot"><span>{t.sourceLabel}{t.opportunityScore ? ` · score ${Number(t.opportunityScore).toFixed(0)}` : ''}</span>{onPick && <span className="topic-pick">{actionLabel} <ChevronRight size={13} /></span>}</div>
    {t.similarTo && <small className="topic-warn"><AlertTriangle size={12} /> Same problem as “{t.similarTo.title}”</small>}
  </button>
}

function TopicLibrary({ onPick, actionLabel, compactView = false }: { onPick: (t: AnyRecord) => void; actionLabel?: string; compactView?: boolean }) {
  const { data, loading, error, refresh } = useApi<AnyRecord[]>('/api/creator/topics')
  const [filter, setFilter] = useState<string>('All'), [search, setSearch] = useState(''), [sort, setSort] = useState('Best Opportunity')
  const rows = useMemo(() => sortTopics((data || []).filter((t) => topicMatches(t, filter) && (!search || `${t.title} ${t.question} ${t.domainLabel} ${t.sourceLabel}`.toLowerCase().includes(search.toLowerCase()))), sort), [data, filter, search, sort])
  return <div className="topic-library">
    <div className="topic-toolbar"><div className="filter-pills">{TOPIC_FILTERS.map((f) => <button key={f} className={filter === f ? 'selected' : ''} onClick={() => setFilter(f)}>{f}{data ? <i>{data.filter((t) => topicMatches(t, f)).length}</i> : null}</button>)}</div>
      <div className="topic-toolbar-right"><div className="search-box"><Search size={15} /><input autoFocus={compactView} placeholder="Search topics" value={search} onChange={(e) => setSearch(e.target.value)} /></div>
        <select className="cr-select" value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort topics">{['Best Opportunity', 'Newest', 'Oldest', 'A–Z'].map((s) => <option key={s}>{s}</option>)}</select></div></div>
    {loading && !data ? <Loading label="Loading topics" /> : error ? <ErrorBox message={error} retry={refresh} /> : rows.length === 0 ? <Empty title="No topics in this view" note="Try another filter or create a new topic." icon={<Library size={20} />} /> :
      <div className={`topic-grid ${compactView ? 'compact' : ''}`}>{rows.map((t) => <TopicCard key={t.id} t={t} onPick={onPick} actionLabel={actionLabel} />)}</div>}
  </div>
}

function TopicPickerModal({ onClose, onPick }: { onClose: () => void; onPick: (t: AnyRecord) => void }) {
  return <Modal title="Choose a topic" description="Your ideas, queued topics, discovered topics and existing projects." width="wide" onClose={onClose}>
    <TopicLibrary compactView onPick={(t) => { onPick(t); onClose() }} />
  </Modal>
}

export function CreateTopicModal({ onClose, onSaved, channels }: { onClose: () => void; onSaved: (t: AnyRecord, generate: boolean) => void; channels: AnyRecord[] }) {
  const toast = useToast()
  const { data: domains } = useApi<AnyRecord[]>('/api/domains')
  const [idea, setIdea] = useState(''), [channelId, setChannelId] = useState(channels[0]?.channelId || ''), [notes, setNotes] = useState('')
  const [domain, setDomain] = useState(''), [busy, setBusy] = useState(false), [dup, setDup] = useState<AnyRecord | null>(null), [reason, setReason] = useState('')
  useEffect(() => { if (!channelId && channels[0]) setChannelId(channels[0].channelId) }, [channels])
  const save = async (generate: boolean) => {
    setBusy(true)
    const r = await postDetailed('/api/creator/topics', { idea, channelId, domain, notes, allowDuplicateReason: dup ? reason : '' })
    setBusy(false)
    if (r.ok) { toast({ type: 'success', title: 'Topic saved', message: r.data.title }); onSaved(r.data, generate); onClose(); return }
    if (r.status === 409 && r.data?.detail?.code === 'DUPLICATE') { setDup(r.data.detail); return }
    toast({ type: 'error', title: 'Could not save topic', message: detailMessage(r.data) })
  }
  const valid = idea.trim().length >= 8 && (!dup || reason.trim().length >= 4)
  const channelDomains: string[] = channels.find((c) => c.channelId === channelId)?.domains || []
  return <Modal title="Create a new topic" description="Describe the video in one sentence. It is saved to your topic library." onClose={onClose}
    footer={<><Button onClick={onClose}>Cancel</Button><Button disabled={busy || !valid} onClick={() => void save(false)}>Save Topic</Button><Button variant="primary" disabled={busy || !valid} onClick={() => void save(true)}>{busy ? <LoaderCircle className="spin" size={15} /> : <Wand2 size={15} />} Save &amp; Generate</Button></>}>
    <div className="form-stack">
      <label>Topic / video idea<input autoFocus value={idea} maxLength={240} placeholder="Why does my car shake at 60 mph?" onChange={(e) => { setIdea(e.target.value); setDup(null) }} /></label>
      <label>Channel<select value={channelId} onChange={(e) => setChannelId(e.target.value)}>{channels.length ? channels.map((c) => <option key={c.channelId} value={c.channelId}>{c.title}</option>) : <option value="">No channel connected</option>}</select></label>
      <label>Notes <span className="optional">Optional</span><textarea rows={3} maxLength={1000} value={notes} placeholder="Angle, audience or anything to keep in mind" onChange={(e) => setNotes(e.target.value)} /></label>
      <details className="cr-advanced"><summary>Advanced</summary><label>Domain / profile<select value={domain} onChange={(e) => setDomain(e.target.value)}><option value="">Use the channel’s profile</option>{(domains || []).filter((d) => !channelId || channelDomains.includes(d.id)).map((d) => <option key={d.id} value={d.id}>{d.label}</option>)}</select></label></details>
      {dup && <div className="cr-warning"><AlertTriangle size={16} /><div><b>{dup.message}</b><p>If this is genuinely a different video, say why and save anyway.</p><input value={reason} placeholder="How is this video different?" onChange={(e) => setReason(e.target.value)} /></div></div>}
    </div>
  </Modal>
}

// ---------------------------------------------------------------- generation progress

const STEP_ICON: Record<string, ReactNode> = { done: <Check size={13} />, active: <LoaderCircle className="spin" size={13} />, attention: <AlertTriangle size={13} />, pending: null }

export function GenerationPanel({ gen, compactView = false }: { gen: AnyRecord | null; compactView?: boolean }) {
  const toast = useToast()
  const [details, setDetails] = useState<AnyRecord | null>(null), [busy, setBusy] = useState(false)
  if (!gen) return <Empty title="Nothing is generating" note="Pick a topic and click Generate Video to start." icon={<Clapperboard size={20} />} />
  const openDetails = async () => { try { setDetails(await getJson(`/api/creator/generation/${gen.id}`)) } catch (e) { toast({ type: 'error', title: 'Could not open details', message: (e as Error).message }) } }
  const retry = async () => { setBusy(true); const r = await postDetailed(`/api/creator/generation/${gen.id}/retry`); setBusy(false); if (!r.ok) toast({ type: 'error', title: 'Could not try again', message: detailMessage(r.data) }); else toast({ type: 'info', title: 'Trying again', message: 'The factory resumes from the step that stopped.' }) }
  const dismiss = async () => { await postDetailed(`/api/creator/generation/${gen.id}/dismiss`) }
  const running = gen.status === 'running'
  return <div className={`gen-panel status-${gen.status}`}>
    <div className="gen-head"><div><span className="eyebrow">{running ? 'GENERATING' : gen.status === 'ready' ? 'VIDEO READY' : gen.status === 'needs_attention' ? 'NEEDS YOUR ATTENTION' : 'LAST GENERATION'}</span><b>{gen.title}</b><small>{gen.channelTitle || 'No channel'} · started {timeAgo(gen.startedAt)}</small></div>
      {running && <span className="gen-live"><LoaderCircle className="spin" size={14} /> Working</span>}</div>
    <ol className={`gen-steps ${compactView ? 'compact' : ''}`}>{(gen.steps || []).map((s: AnyRecord) => <li key={s.key} className={`gen-step ${s.state}`}><span className="gen-dot">{STEP_ICON[s.state]}</span><span>{s.label}{s.state === 'active' ? ' …' : ''}</span></li>)}</ol>
    {running && gen.latest && <p className="gen-latest">{String(gen.latest).slice(0, 160)}</p>}
    {gen.status === 'needs_attention' && gen.attention && <div className="attention-box"><AlertTriangle size={18} /><div><b>{gen.attention.title}</b><p>{gen.attention.message}</p>{gen.attention.reasons?.length ? <ul>{gen.attention.reasons.map((r: string, i: number) => <li key={i}>{r}</li>)}</ul> : null}
      <div className="attention-actions"><Button size="small" onClick={() => void openDetails()}>View Details</Button><Button size="small" variant="primary" disabled={busy} onClick={() => void retry()}>{busy ? <LoaderCircle className="spin" size={14} /> : <RefreshCw size={14} />} Try Again</Button>{gen.projectSlug && ['script_review', 'visual_review'].includes(gen.attention.kind) && <Link className="button small" to={`/projects/${gen.projectSlug}?tab=${gen.attention.kind === 'script_review' ? 'script' : 'visuals'}`}>Open review <ArrowRight size={13} /></Link>}<Button size="small" onClick={() => void dismiss()}>Dismiss</Button></div></div></div>}
    {gen.status === 'ready' && gen.video && <Link to={`/videos/${gen.video.slug}`} className="gen-ready"><Thumb src={gen.video.thumbnail} duration={gen.video.durationSeconds} /><div><b>Your video is ready.</b><small>Click to watch it and decide whether to post.</small></div><span className="button primary small">Review video <ArrowRight size={13} /></span></Link>}
    {!running && gen.status !== 'needs_attention' && gen.hasTechnicalDetails && <button className="gen-tech-link" onClick={() => void openDetails()}><TerminalSquare size={13} /> View Technical Details</button>}
    {running && <button className="gen-tech-link" onClick={() => void openDetails()}><TerminalSquare size={13} /> View Technical Details</button>}
    {details && <Modal title="Technical details" description={`${details.title} · ${details.status}`} width="wide" onClose={() => setDetails(null)}>
      {details.technical?.summary && <div className="job-detail-summary"><span>Summary</span><code>{details.technical.summary}</code></div>}
      {details.technical?.events?.length ? <div className="tech-events">{details.technical.events.map((e: AnyRecord, i: number) => <div key={i}><small>{dateTime(e.at)} · {e.type}</small><p>{e.message}</p></div>)}</div> : null}
      <pre className="job-log-view">{details.technical?.log || 'No log recorded.'}</pre>
    </Modal>}
  </div>
}

// ---------------------------------------------------------------- HOME (create a video)

export function HomePage() {
  const toast = useToast(), navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const { data: home, refresh } = usePoll<AnyRecord>('/api/creator/home', 6000)
  const { data: topics } = useApi<AnyRecord[]>('/api/creator/topics')
  const channels: AnyRecord[] = home?.channels || []
  const [topic, setTopic] = useState<AnyRecord | null>(null), [channelId, setChannelId] = useState('')
  const [picker, setPicker] = useState(false), [creating, setCreating] = useState(false), [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState<AnyRecord | null>(null), [reason, setReason] = useState('')
  useEffect(() => { const id = params.get('topic'); if (id && topics) { const t = topics.find((x) => x.id === id); if (t) setTopic(t) } }, [params, topics])
  useEffect(() => {
    const wanted = params.get('channel')
    if (wanted && channels.some((c) => c.channelId === wanted) && (!topic || channels.find((c) => c.channelId === wanted)?.domains.includes(topic.domain))) setChannelId(wanted)
    else if (topic?.channelId) setChannelId(topic.channelId)
    else if (!channelId && channels[0]) setChannelId(channels[0].channelId)
  }, [topic, channels, params])
  const gen = home?.generation, running = gen?.status === 'running'
  const eligibleChannels = topic ? channels.filter((c) => c.domains.includes(topic.domain)) : channels
  const budget = home?.budget || {}
  const generate = async (extra: AnyRecord = {}) => {
    if (!topic) return
    if ('Notification' in window && Notification.permission === 'default') { try { await Notification.requestPermission() } catch { /* optional */ } }
    setBusy(true)
    const r = await postDetailed('/api/creator/generate', { topicId: topic.id, channelId, ...extra })
    setBusy(false)
    if (r.ok) { toast({ type: 'info', title: 'Generating your video', message: 'You can leave this page; you will be notified when it is ready.' }); setConfirm(null); setReason(''); setTopic(null); setParams({}); void refresh(); return }
    const code = r.data?.detail?.code
    if (r.status === 409 && (code === 'ALREADY_USED' || code === 'SIMILAR_TOPIC')) { setConfirm(r.data.detail); return }
    toast({ type: 'error', title: code === 'BUDGET' ? 'Budget limit reached' : 'Could not start', message: detailMessage(r.data) })
  }
  const nextAuto = home?.automation?.nextPublishSlot
  const readyCount = home?.readyToPost?.filter((v: AnyRecord) => v.statusLabel === 'Ready to Post' || v.statusLabel === 'Ready to Review').length || 0
  const now: string[] = []
  if (running) now.push(`A video is being generated: “${gen.title}”.`)
  if (gen?.status === 'needs_attention') now.push(`“${gen.title}” needs your attention.`)
  if (readyCount) now.push(`${readyCount} video${readyCount === 1 ? ' is' : 's are'} ready to review or post.`)
  if (!running) now.push('Pick a topic and generate a new video.')
  return <div className="page-stack creator-home">
    <div className="right-now"><Sparkles size={15} /><span><b>Right now:</b> {now.join(' ')}</span></div>
    <Card className="create-card">
      <h1>Create a Video</h1>
      <div className="create-steps">
        <div className="create-step"><span className="step-num">1</span><div className="step-body"><span className="eyebrow">STEP 1 — TOPIC</span>
          {topic ? <div className="chosen-topic"><div><b>{topic.title}</b><small>{topic.domainLabel} · {topic.sourceLabel} · {topic.statusLabel}</small>{topic.used && <small className="topic-warn"><AlertTriangle size={12} /> This topic already has a video. You will be asked to confirm.</small>}{topic.similarTo && <small className="topic-warn"><AlertTriangle size={12} /> Same problem as “{topic.similarTo.title}”.</small>}</div><button className="icon-button" onClick={() => { setTopic(null); setParams({}) }} aria-label="Clear topic"><X size={16} /></button></div> : null}
          <div className="step-actions"><Button onClick={() => setPicker(true)}><Library size={15} /> Choose Existing Topic</Button><Button onClick={() => setCreating(true)}><Plus size={15} /> Create New Topic</Button></div></div></div>
        <div className="create-step"><span className="step-num">2</span><div className="step-body"><span className="eyebrow">STEP 2 — CHANNEL</span>
          <select className="cr-select wide" value={channelId} onChange={(e) => setChannelId(e.target.value)} disabled={!eligibleChannels.length}>{eligibleChannels.length ? eligibleChannels.map((c) => <option key={c.channelId} value={c.channelId}>{c.title}</option>) : <option value="">{topic ? `No channel is connected for ${topic.domainLabel}` : 'No channel connected'}</option>}</select></div></div>
        <div className="create-step"><span className="step-num">3</span><div className="step-body"><span className="eyebrow">STEP 3 — GENERATE</span>
          <button className="generate-button" disabled={!topic || busy || running || !channelId || home?.factoryBusy} onClick={() => void generate()}>{busy ? <LoaderCircle className="spin" size={22} /> : <Wand2 size={22} />} GENERATE VIDEO</button>
          <small className="generate-note">{running ? 'A video is already being generated.' : home?.factoryBusy ? 'The factory is busy with another job.' : `Standard Generation: continues automatically through passing checks and stops only when something needs you. Uses up to ${money(budget.standardBudgetPerVideo)}${budget.remaining != null ? ` · ${money(budget.remaining)} remaining` : ''}. Nothing is posted automatically.`}</small></div></div>
      </div>
    </Card>
    <div className="home-grid">
      <Card className="home-gen"><SectionTitle title="Current Generation" />{home ? <GenerationPanel gen={gen} /> : <Loading />}</Card>
      <Card><SectionTitle title="Ready to Post" action={<Link className="text-link" to="/videos?tab=ready">All <ArrowRight size={13} /></Link>} />
        {home?.readyToPost?.length ? <div className="mini-list">{home.readyToPost.map((v: AnyRecord) => <Link key={v.slug} to={`/videos/${v.slug}`} className="mini-row"><Thumb src={v.thumbnail} duration={v.durationSeconds} /><div><b>{v.title}</b><small>{v.channelTitle ? `${v.channelTitle} · ${v.statusLabel}` : v.statusLabel}</small></div><ChevronRight size={15} /></Link>)}</div> : <Empty title="Nothing waiting" note="Finished videos appear here for your final decision." icon={<Film size={20} />} />}</Card>
      <Card><SectionTitle title="Next Scheduled Video" action={<Link className="text-link" to="/automation">Automation <ArrowRight size={13} /></Link>} />
        {nextAuto ? <div className="next-slot"><CalendarClock size={20} /><div><b>{dateTime(nextAuto.scheduled_publish_utc)}</b><small>Publish slot · production begins {dateTime(nextAuto.production_start_utc)}</small><small>{(home?.automation?.profiles || []).filter((p: AnyRecord) => p.enabled).map((p: AnyRecord) => p.name).join(', ')}</small></div></div> : <Empty title="No scheduled videos" note="Automation is optional. Set it up when you want a regular schedule." icon={<CalendarClock size={20} />} />}
        <div className="auto-status-line"><span>Automation</span><b>{home?.automation?.available === false ? 'Unavailable' : (home?.automation?.profiles || []).some((p: AnyRecord) => p.enabled && !p.paused) ? 'On' : 'Off'}</b>{home?.automation?.weeklyCap ? <small>{money(home.automation.weeklySpend)} of {money(home.automation.weeklyCap)} weekly automation budget</small> : null}</div></Card>
      <Card><SectionTitle title="Channel Performance" action={<Link className="text-link" to="/analytics">Analytics <ArrowRight size={13} /></Link>} />
        {channels.map((c) => <div key={c.channelId} className="perf-row"><div className="perf-channel"><Youtube size={16} /><b>{c.title}</b></div>{c.analytics?.synced ? <div className="perf-stats"><div><span>Subscribers</span><b>{compact(c.analytics.subscribers)}</b></div><div><span>Views (28 days)</span><b>{compact(c.analytics.views28d)}</b></div><div><span>Watch time (28 days)</span><b>{hours(c.analytics.watchHours28d)}</b></div></div> : <p className="muted-note">{c.analytics?.authorized ? 'Analytics is connected. Run the first sync on the Analytics page.' : 'Connect analytics to see views, watch time and subscribers here.'}</p>}</div>)}
        {!channels.length && <Empty title="No channel connected" />}</Card>
      <Card className="span-2"><SectionTitle title="Recent Published Videos" action={<Link className="text-link" to="/videos?tab=published">All <ArrowRight size={13} /></Link>} />
        {home?.recentPublished?.length ? <div className="mini-list">{home.recentPublished.map((v: AnyRecord) => <Link key={v.slug} to={`/videos/${v.slug}`} className="mini-row"><Thumb src={v.thumbnail} duration={v.durationSeconds} /><div><b>{v.title}</b><small>{v.channelTitle} · {v.statusLabel} {dateLabel(v.date)}</small></div><div className="mini-stats">{v.stats ? <><span>{compact(v.stats.views)} views</span><span>{compact(v.stats.likes)} likes</span></> : <span>Stats after analytics sync</span>}</div></Link>)}</div> : <Empty title="No published videos yet" note="Videos you post appear here with their performance." icon={<Youtube size={20} />} />}</Card>
      <Card className="budget-mini"><SectionTitle title="Budget" /><div className="budget-simple"><div><span>Spent</span><b>{money(budget.spent)}</b></div><div><span>Remaining</span><b>{budget.remaining == null ? 'No cap' : money(budget.remaining)}</b></div><div><span>Automation budget</span><b>{budget.automationWeeklyCap ? `${money(budget.automationWeeklyCap)} / week` : 'Off'}</b></div></div><Link className="text-link" to="/settings?section=creator">Budget settings <ArrowRight size={13} /></Link></Card>
    </div>
    {picker && <TopicPickerModal onClose={() => setPicker(false)} onPick={(t) => setTopic(t)} />}
    {creating && <CreateTopicModal channels={channels} onClose={() => setCreating(false)} onSaved={(t, gen2) => { setTopic(t); if (gen2) window.setTimeout(() => document.querySelector<HTMLButtonElement>('.generate-button')?.focus(), 50); if (gen2) toast({ type: 'info', title: 'Topic ready', message: 'Check the channel, then click GENERATE VIDEO.' }) }} />}
    {confirm && <Modal title={confirm.code === 'SIMILAR_TOPIC' ? 'This looks like an existing video' : 'This topic was already used'} description={confirm.message} onClose={() => setConfirm(null)}
      footer={<><Button onClick={() => setConfirm(null)}>Choose another topic</Button><Button variant="primary" disabled={busy || reason.trim().length < 4} onClick={() => void generate({ confirmDuplicate: true, duplicateReason: reason })}>Generate a new video anyway</Button></>}>
      <div className="form-stack"><p className="modal-copy">A second video on the same problem can compete with the first one. Continue only if this video is clearly different.</p><label>What makes this video different?<input autoFocus value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. focuses on rear brakes only" /></label></div>
    </Modal>}
  </div>
}

// ---------------------------------------------------------------- TOPICS

export function TopicsPage() {
  const navigate = useNavigate()
  const { data: channels } = useApi<AnyRecord[]>('/api/creator/channels')
  const [creating, setCreating] = useState(false)
  return <div className="page-stack"><PageTitle eyebrow="LIBRARY" title="Topics" description="Every idea, queued topic, discovered topic and existing project in one place." action={<Button variant="primary" onClick={() => setCreating(true)}><Plus size={16} /> Create New Topic</Button>} />
    <Card><TopicLibrary actionLabel="Generate" onPick={(t) => navigate(`/?topic=${encodeURIComponent(t.id)}`)} /></Card>
    {creating && <CreateTopicModal channels={channels || []} onClose={() => setCreating(false)} onSaved={(t, gen) => { window.dispatchEvent(new Event('factory-refresh')); if (gen) navigate(`/?topic=${encodeURIComponent(t.id)}`) }} />}
  </div>
}

// ---------------------------------------------------------------- VIDEOS

const VIDEO_TABS = [['generating', 'Generating'], ['ready', 'Ready'], ['scheduled', 'Scheduled'], ['published', 'Published'], ['failed', 'Failed']] as const
function VideoCard({ v }: { v: AnyRecord }) {
  const body = <><div className="vc-thumb"><Thumb src={v.thumbnail} duration={v.durationSeconds} />{v.status === 'running' && <span className="vc-live"><LoaderCircle className="spin" size={12} /> Generating</span>}</div>
    <div className="vc-body"><div className="vc-meta"><span>{v.channelTitle || 'No channel connected'}</span><span className={`vc-status s-${v.status}`}>{v.statusLabel}</span></div><b>{v.title}</b>
      <small>{v.status === 'scheduled' ? `Goes public ${dateTime(v.date)}` : v.date ? dateLabel(v.date) : ''}{v.durationSeconds ? ` · ${formatDuration(v.durationSeconds)}` : ''}</small>
      {v.attention && <small className="topic-warn"><AlertTriangle size={12} /> {v.attention.title}</small>}
      {(v.status === 'published' || v.status === 'scheduled') && <div className="vc-stats">{v.stats ? <><div><span>Views</span><b>{compact(v.stats.views)}</b></div><div><span>Watch time</span><b>{hours(v.stats.watchHours)}</b></div><div><span>Avg view</span><b>{dur(v.stats.avgViewDuration)}</b></div><div><span>Likes</span><b>{compact(v.stats.likes)}</b></div></> : <small className="muted-note">Stats appear after an analytics sync.</small>}</div>}</div></>
  return v.slug ? <Link className="video-tile" to={`/videos/${v.slug}`}>{body}</Link> : <div className="video-tile">{body}</div>
}
export function CreatorVideosPage() {
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') || 'ready'
  const { data, loading, error, refresh } = usePoll<AnyRecord>('/api/creator/videos', 8000)
  const rows: AnyRecord[] = data?.[tab] || []
  return <div className="page-stack"><PageTitle eyebrow="LIBRARY" title="Videos" description="Everything you have made, from generating to published." action={<Button onClick={refresh}><RefreshCw size={15} /> Refresh</Button>} />
    <div className="cr-tabs">{VIDEO_TABS.map(([id, label]) => <button key={id} className={tab === id ? 'active' : ''} onClick={() => setParams({ tab: id })}>{label}<i>{data?.[id]?.length ?? 0}</i></button>)}</div>
    {loading && !data ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : rows.length === 0 ? <Card><Empty title={`No ${VIDEO_TABS.find((x) => x[0] === tab)?.[1].toLowerCase()} videos`} note={tab === 'ready' ? 'Generated videos wait here for you to watch and post.' : undefined} icon={<Film size={20} />} /></Card> :
      <div className="video-tiles">{rows.map((v) => <VideoCard key={`${v.slug}-${v.generationId || ''}`} v={v} />)}</div>}
  </div>
}

// ---------------------------------------------------------------- VIDEO READY / POST TO CHANNEL

export function VideoReadyPage() {
  const { slug = '' } = useParams()
  const toast = useToast()
  const { data: v, loading, error, refresh } = usePoll<AnyRecord>(`/api/creator/videos/${slug}`, 5000)
  const [post, setPost] = useState<'approve' | 'publish' | null>(null), [watched, setWatched] = useState(false), [busy, setBusy] = useState(false)
  const [fix, setFix] = useState(false), [fixReason, setFixReason] = useState('')
  if (loading && !v) return <Loading label="Opening video" />
  if (error || !v) return <ErrorBox message={error || 'Video not found'} retry={refresh} />
  const published = v.publishedRecord, attempt = v.attempt || {}
  const uploading = ['preparing', 'uploading'].includes(attempt.status)
  const channelOk = Boolean(v.channel?.id)
  const startPost = () => setPost(v.accepted ? 'publish' : 'approve')
  const approve = async () => {
    setBusy(true)
    try { await postJson(`/api/projects/${slug}/accept-render`, { reviewer: '' }); toast({ type: 'success', title: 'Video approved for posting', message: 'Now choose how to post it.' }); setPost('publish'); await refresh() }
    catch (e) { toast({ type: 'error', title: 'Could not approve this video', message: (e as Error).message }) } finally { setBusy(false) }
  }
  const regenerate = async () => {
    setBusy(true)
    const r = await postDetailed(`/api/creator/videos/${slug}/regenerate`, { reason: fixReason })
    setBusy(false)
    if (r.ok) { toast({ type: 'info', title: 'Re-rendering', message: 'The factory will make a new render. You will be notified when it is ready.' }); setFix(false); void refresh() }
    else toast({ type: 'error', title: 'Could not regenerate', message: detailMessage(r.data) })
  }
  const blockersNotAcceptance = (v.publishBlockers || []).filter((b: string) => !/accepted by a human|ready_to_upload|already has a successful/i.test(b))
  return <div className="page-stack video-ready-page">
    <div className="project-breadcrumb"><Link to="/videos">Videos</Link><ChevronRight size={14} /><span>{v.title}</span></div>
    {published ? <Card className="published-card"><CheckCircle2 size={26} /><div><span className="eyebrow">{published.scheduledAt && new Date(published.scheduledAt) > new Date() ? 'SCHEDULED SUCCESSFULLY' : 'PUBLISHED SUCCESSFULLY'}</span><h2>{published.title}</h2>
      <div className="published-facts"><div><span>Channel</span><b>{published.channelTitle}</b></div><div><span>Visibility</span><b>{published.visibility}</b></div><div><span>YouTube ID</span><code>{published.videoId}</code></div><div><span>{published.scheduledAt ? 'Scheduled for' : 'Published'}</span><b>{dateTime(published.scheduledAt || published.uploadedAt)}</b></div></div>
      <div className="published-actions"><a className="button primary" href={published.watchUrl} target="_blank" rel="noreferrer"><ExternalLink size={15} /> View on YouTube</a><Link className="button" to={`/analytics/video/${published.videoId}`}><BarChart3 size={15} /> View Analytics</Link></div></div></Card> : null}
    <div className="ready-layout">
      <Card className="ready-player"><div className="ready-video">{v.videoUrl ? <video controls playsInline preload="metadata" poster={v.thumbnail || undefined} src={v.videoUrl} /> : <div className="render-placeholder"><Film size={30} /><span>The video file is not available.</span></div>}</div></Card>
      <div className="ready-side">
        <Card><span className="eyebrow">{published ? 'POSTED' : v.accepted ? 'APPROVED · READY TO POST' : 'VIDEO READY'}</span><h1 className="ready-title">{v.title}</h1>
          <div className="ready-facts"><div><span>Channel</span><b>{v.channel?.title || 'No channel connected'}</b></div><div><span>Duration</span><b>{formatDuration(v.durationSeconds)}</b></div><div><span>Quality check</span><b className={v.qcPassed ? 'text-green' : 'text-amber'}>{v.qcPassed ? 'Passed' : 'Needs review'}</b></div><div><span>Resolution</span><b>{v.resolution || '—'}</b></div></div>
          {v.thumbnail && <div className="ready-thumb"><span>Thumbnail</span><img src={v.thumbnail} alt="Video thumbnail" /></div>}
          {!published && <div className="ready-actions">
            <button className="post-button" disabled={!channelOk || uploading || !v.videoAvailable || blockersNotAcceptance.length > 0} onClick={startPost}><Upload size={18} /> {uploading ? 'POSTING…' : 'POST TO CHANNEL'}</button>
            <div className="ready-secondary"><Button disabled={v.accepted} onClick={() => setFix(true)}><RefreshCw size={15} /> Regenerate / Fix</Button><Link className="button" to={`/projects/${slug}`}><Settings2 size={15} /> Advanced Details</Link></div>
            {!channelOk && <p className="muted-note"><CircleHelp size={13} /> This video’s profile has no connected channel, so it can’t be posted.</p>}
            {channelOk && blockersNotAcceptance.length > 0 && <ul className="publish-blockers">{blockersNotAcceptance.map((b: string, i: number) => <li key={i}>{b}</li>)}</ul>}
            {uploading && <p className="muted-note"><LoaderCircle className="spin" size={13} /> Uploading with the factory publisher. You can leave this page.</p>}
            <p className="muted-note"><ShieldCheck size={13} /> Nothing is posted until you confirm the final step.</p></div>}
        </Card>
        {v.qcWarnings?.length > 0 && <Card><SectionTitle title="Quality notes" note={`${v.qcWarnings.length}`} />{v.qcWarnings.slice(0, 6).map((w: string, i: number) => <div className="warning-row" key={i}><CircleHelp size={14} /><span>{w}</span></div>)}</Card>}
      </div>
    </div>
    {post === 'approve' && <Modal title="Approve this video for posting" description="This records your human approval (render acceptance). It does not post anything yet." onClose={() => setPost(null)}
      footer={<><Button onClick={() => setPost(null)}>Keep watching</Button><Button variant="primary" disabled={!watched || busy} onClick={() => void approve()}>{busy ? <LoaderCircle className="spin" size={15} /> : <ThumbsUp size={15} />} Approve &amp; continue</Button></>}>
      <div className="accept-summary"><div className="accept-check"><ShieldCheck size={20} /></div><div><b>{v.title}</b><p>{formatDuration(v.durationSeconds)} · QC {v.qcPassed ? 'passed' : 'needs attention'} · {v.channel?.title}</p></div></div>
      <label className="check-line"><input type="checkbox" checked={watched} onChange={(e) => setWatched(e.target.checked)} /> I watched this video and it is ready to post.</label>
    </Modal>}
    {post === 'publish' && <Modal title="Post to channel" description="Review the details, choose visibility and when to publish, then confirm." width="wide" onClose={() => { setPost(null); void refresh() }}>
      <PublishTab slug={slug} project={{ ...v, accepted: true }} />
    </Modal>}
    {fix && <Modal title="Regenerate / Fix" description="Make a new render of this video. The current render is archived, not deleted." onClose={() => setFix(false)}
      footer={<><Button onClick={() => setFix(false)}>Cancel</Button><Button variant="primary" disabled={busy || fixReason.trim().length < 4} onClick={() => void regenerate()}>{busy ? <LoaderCircle className="spin" size={15} /> : <RefreshCw size={15} />} Re-render video</Button></>}>
      <div className="form-stack"><label>What should change?<textarea rows={4} value={fixReason} onChange={(e) => setFixReason(e.target.value)} placeholder="e.g. a visual in scene 4 shows the wrong part" /></label>
        <div className="form-hint"><CircleHelp size={15} /> For script or visual changes, use <Link to={`/projects/${slug}`}>Advanced Details</Link>.</div></div>
    </Modal>}
  </div>
}

// ---------------------------------------------------------------- CHANNELS

export function CreatorChannelsPage() {
  const { data, loading, error, refresh } = useApi<AnyRecord[]>('/api/creator/channels')
  return <div className="page-stack"><PageTitle eyebrow="PUBLISHING" title="Channels" description="Each connected YouTube channel, its automation and its performance." action={<Button onClick={refresh}><RefreshCw size={15} /> Refresh</Button>} />
    {loading && !data ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : !data?.length ? <Card><Empty title="No channel connected" note="Channels come from your publishing profiles." /></Card> :
      <div className="channel-cards">{data.map((c) => <Link key={c.channelId} to={`/channels/${c.channelId}`} className="channel-tile">
        <div className="ct-head"><span className="channel-avatar"><Youtube size={20} /></span><div><b>{c.title}</b><code>{c.channelId}</code></div><ChevronRight size={16} /></div>
        <div className="ct-flags"><span className={c.connected ? 'ok' : 'off'}>{c.connected ? <Check size={12} /> : <X size={12} />} Connected</span><span className={c.publishingReady ? 'ok' : 'off'}>{c.publishingReady ? <Check size={12} /> : <X size={12} />} Publishing ready</span><span className={c.automationOn ? 'ok' : 'off'}><CalendarClock size={12} /> Automation {c.automationOn ? 'On' : 'Off'}</span></div>
        <div className="ct-stats"><div><span>Subscribers</span><b>{compact(c.analytics?.subscribers)}</b></div><div><span>Views last 28 days</span><b>{compact(c.analytics?.views28d)}</b></div><div><span>Next scheduled video</span><b>{c.nextScheduled ? dateTime(c.nextScheduled.publishAt) : '—'}</b></div><div><span>Last published</span><b>{c.analytics?.lastPublished?.title || c.lastPublishedRecord?.title || '—'}</b></div></div>
        {!c.analytics?.synced && <small className="muted-note">{c.analytics?.authorized ? 'Analytics connected — run the first sync.' : 'Analytics not connected yet.'}</small>}
      </Link>)}</div>}
  </div>
}

export function ChannelDetailPage() {
  const { channelId = '' } = useParams()
  const [tab, setTab] = useState('overview')
  const { data: c, loading, error, refresh } = useApi<AnyRecord>(`/api/creator/channels/${channelId}`)
  if (loading && !c) return <Loading />
  if (error || !c) return <ErrorBox message={error || 'Channel not found'} retry={refresh} />
  const allVideos: AnyRecord[] = Object.values(c.videos || {}).flat() as AnyRecord[]
  return <div className="page-stack"><div className="project-breadcrumb"><Link to="/channels">Channels</Link><ChevronRight size={14} /><span>{c.title}</span></div>
    <div className="channel-hero"><span className="channel-avatar big"><Youtube size={26} /></span><div><h1>{c.title}</h1><code>{c.channelId}</code><small>{(c.domainLabels || []).join(', ')}</small></div></div>
    <div className="cr-tabs">{[['overview', 'Overview'], ['videos', 'Videos'], ['automation', 'Automation'], ['analytics', 'Analytics'], ['settings', 'Settings']].map(([id, l]) => <button key={id} className={tab === id ? 'active' : ''} onClick={() => setTab(id)}>{l}</button>)}</div>
    {tab === 'overview' && <div className="home-grid"><Card><SectionTitle title="Status" /><div className="ready-facts"><div><span>Connected</span><b>{c.connected ? 'Yes' : 'No'}</b></div><div><span>Publishing</span><b>{c.publishingReady ? 'Ready' : 'Blocked'}</b></div><div><span>Automation</span><b>{c.automationOn ? 'On' : 'Off'}</b></div><div><span>Next scheduled</span><b>{c.nextScheduled ? dateTime(c.nextScheduled.publishAt) : '—'}</b></div></div></Card>
      <Card><SectionTitle title="Performance" action={<Link className="text-link" to={`/analytics?channel=${c.channelId}`}>Open analytics <ArrowRight size={13} /></Link>} /><div className="ready-facts"><div><span>Subscribers</span><b>{compact(c.analytics?.subscribers)}</b></div><div><span>Views (28 days)</span><b>{compact(c.analytics?.views28d)}</b></div><div><span>Watch time (28 days)</span><b>{hours(c.analytics?.watchHours28d)}</b></div><div><span>Last published</span><b>{c.analytics?.lastPublished?.title || c.lastPublishedRecord?.title || '—'}</b></div></div></Card></div>}
    {tab === 'videos' && (allVideos.length ? <div className="video-tiles">{allVideos.map((v) => <VideoCard key={v.slug} v={v} />)}</div> : <Card><Empty title="No videos for this channel yet" /></Card>)}
    {tab === 'automation' && <Card><SectionTitle title="Automations for this channel" action={<Link className="text-link" to="/automation">Manage <ArrowRight size={13} /></Link>} />{c.automationProfiles?.length ? c.automationProfiles.map((p: AnyRecord) => <div className="auto-row" key={p.id}><CalendarClock size={16} /><div><b>{p.name}</b><small>{p.enabled ? (p.paused ? 'Paused' : 'On') : 'Off'} · {p.mode === 'FULL_AUTOMATION' ? 'Full Automation' : p.mode === 'ASSISTED' ? 'Assisted' : 'Manual'} · {p.statusReason}</small></div></div>) : <Empty title="No automation for this channel" note="Automation is optional." />}</Card>}
    {tab === 'analytics' && <AnalyticsBody channelId={c.channelId} />}
    {tab === 'settings' && <Card><SectionTitle title="Channel settings" note="From the publishing profile" /><div className="ready-facts"><div><span>Profiles</span><b>{(c.domainLabels || []).join(', ')}</b></div><div><span>Upload permission</span><b>{c.auth?.uploadToken?.hasUpload ? 'Granted' : 'Missing'}</b></div><div><span>Analytics permission</span><b>{c.auth?.analyticsAuthorized ? 'Connected' : 'Not connected'}</b></div><div><span>Publishing blockers</span><b>{c.publishBlockers?.length ? c.publishBlockers.join('; ') : 'None'}</b></div></div><p className="muted-note">Channel credentials are stored on this computer and never shown in the app.</p></Card>}
  </div>
}

// ---------------------------------------------------------------- charts (single-series line charts; one axis each)

export function LineChart({ title, rows, valueKey, format, emptyNote }: { title: string; rows: AnyRecord[]; valueKey: string; format: (v: number) => string; emptyNote?: string }) {
  const ref = useRef<HTMLDivElement>(null)
  const [w, setW] = useState(560), [hover, setHover] = useState<number | null>(null)
  useEffect(() => {
    if (!ref.current) return
    const ro = new ResizeObserver((e) => setW(Math.max(260, Math.floor(e[0].contentRect.width))))
    ro.observe(ref.current)
    return () => ro.disconnect()
  }, [])
  const pts = rows.map((r) => ({ day: r.day, v: r[valueKey] == null ? null : Number(r[valueKey]), prov: Boolean(r.provisional) }))
  const vals = pts.filter((p) => p.v != null).map((p) => p.v as number)
  const H = 190, padL = 44, padR = 12, padT = 12, padB = 26
  if (!vals.length) return <div className="chart-card" ref={ref}><div className="chart-title">{title}</div><div className="chart-empty">{emptyNote || 'No processed data in this range yet.'}</div></div>
  const max = Math.max(...vals, 0), min = Math.min(...vals, 0)
  const span = max - min || 1
  const x = (i: number) => padL + (pts.length <= 1 ? (w - padL - padR) / 2 : (i / (pts.length - 1)) * (w - padL - padR))
  const y = (v: number) => padT + (1 - (v - min) / span) * (H - padT - padB)
  const ticks = [0, 0.5, 1].map((f) => min + f * span)
  const seg = (prov: boolean) => {
    let d = ''
    pts.forEach((p, i) => {
      if (p.v == null) return
      const inSeg = prov ? p.prov || pts[i + 1]?.prov : !p.prov
      if (!inSeg) { d += ' '; return }
      d += `${d.endsWith(' ') || !d ? 'M' : 'L'}${x(i).toFixed(1)},${y(p.v).toFixed(1)}`
    })
    return d.replace(/ +/g, ' ').trim().split(' ').filter((s) => s.includes('L')).join(' ')
  }
  const solid = seg(false), dashed = seg(true)
  const onMove = (e: React.MouseEvent<SVGRectElement>) => {
    const rect = (e.target as SVGRectElement).getBoundingClientRect()
    const px = e.clientX - rect.left
    const i = Math.round(((px) / (rect.width)) * (pts.length - 1))
    setHover(Math.max(0, Math.min(pts.length - 1, i)))
  }
  const hp = hover != null ? pts[hover] : null
  const step = Math.max(1, Math.ceil(pts.length / 5))
  return <div className="chart-card" ref={ref}>
    <div className="chart-title">{title}{pts.some((p) => p.prov) && <span className="chart-prov-key"><i /> provisional</span>}</div>
    <div className="chart-wrap">
      <svg width={w} height={H} role="img" aria-label={`${title} line chart`}>
        {ticks.map((t, i) => <g key={i}><line x1={padL} x2={w - padR} y1={y(t)} y2={y(t)} className="chart-gridline" /><text x={padL - 6} y={y(t) + 3} textAnchor="end" className="chart-axis">{format(t)}</text></g>)}
        {pts.map((p, i) => (i % step === 0 || i === pts.length - 1) ? <text key={p.day} x={x(i)} y={H - 8} textAnchor={i === 0 ? 'start' : i === pts.length - 1 ? 'end' : 'middle'} className="chart-axis">{new Date(`${p.day}T00:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}</text> : null)}
        {solid && <path d={solid} className="chart-line" />}
        {dashed && <path d={dashed} className="chart-line provisional" />}
        {hp && hp.v != null && <><line x1={x(hover!)} x2={x(hover!)} y1={padT} y2={H - padB} className="chart-cross" /><circle cx={x(hover!)} cy={y(hp.v)} r={4.5} className="chart-dot" /></>}
        <rect x={padL} y={padT} width={Math.max(1, w - padL - padR)} height={H - padT - padB} fill="transparent" onMouseMove={onMove} onMouseLeave={() => setHover(null)} />
      </svg>
      {hp && <div className="chart-tip" style={{ left: Math.min(w - 150, Math.max(0, x(hover!) - 70)) }}><b>{hp.v == null ? '—' : format(hp.v)}</b><span>{new Date(`${hp.day}T00:00:00`).toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })}{hp.prov ? ' · provisional' : ''}</span></div>}
    </div>
    <details className="chart-table"><summary>View data table</summary><table><thead><tr><th>Day</th><th>{title}</th></tr></thead><tbody>{pts.map((p) => <tr key={p.day}><td>{p.day}{p.prov ? ' (provisional)' : ''}</td><td>{p.v == null ? '—' : format(p.v)}</td></tr>)}</tbody></table></details>
  </div>
}

function CompareBars({ rows, format }: { rows: { label: string; value: number | null | undefined; own?: boolean; n?: number }[]; format: (v: number) => string }) {
  const max = Math.max(...rows.map((r) => Number(r.value || 0)), 1)
  return <div className="compare-bars">{rows.map((r) => <div key={r.label} className="cb-row"><span className="cb-label">{r.label}{r.n ? <small> ({r.n} videos)</small> : null}</span><div className="cb-track"><i className={r.own ? 'own' : ''} style={{ width: `${r.value == null ? 0 : Math.max(2, (Number(r.value) / max) * 100)}%` }} /></div><b>{r.value == null ? '—' : format(Number(r.value))}</b></div>)}</div>
}

// ---------------------------------------------------------------- ANALYTICS

const RANGES = [['7', '7 Days'], ['28', '28 Days'], ['90', '90 Days'], ['lifetime', 'Lifetime']] as const

function ConnectPanel({ status, onChange }: { status: AnyRecord; onChange: () => void }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const auth = status.auth || {}, connect = status.connect || {}
  const waiting = connect.status === 'waiting_for_browser'
  useEffect(() => { if (!waiting) return; const t = window.setInterval(onChange, 2500); return () => window.clearInterval(t) }, [waiting])
  const start = async () => {
    setBusy(true)
    const r = await postDetailed('/api/analytics/connect', { channelId: status.channel?.channelId })
    setBusy(false)
    if (!r.ok) toast({ type: 'error', title: 'Could not start the connection', message: detailMessage(r.data) }); else onChange()
  }
  return <Card className="connect-card"><div className="connect-icon"><Plug size={22} /></div><div className="connect-body">
    <span className="eyebrow">ANALYTICS PERMISSION NEEDED</span><h2>Connect YouTube Analytics</h2>
    <p>{auth.message}</p>
    <ul className="connect-facts"><li><Check size={13} /> Read-only: views, watch time, subscribers and retention for <b>{status.channel?.title}</b>.</li><li><Check size={13} /> Uses a separate token; your upload connection is not changed.</li><li><Check size={13} /> Uses the official YouTube Analytics and Data APIs (no scraping).</li><li><CircleHelp size={13} /> The Google Cloud project behind your OAuth client must have the YouTube Analytics API enabled.</li></ul>
    {connect.status === 'failed' && <div className="cr-warning"><AlertTriangle size={15} /><div><b>Connection did not complete</b><p>{connect.message}</p></div></div>}
    {waiting ? <p className="muted-note"><LoaderCircle className="spin" size={13} /> {connect.message}</p> : <Button variant="primary" disabled={busy || !auth.clientConfigured} onClick={() => void start()}>{busy ? <LoaderCircle className="spin" size={15} /> : <Youtube size={15} />} {auth.analyticsToken?.exists ? 'Reconnect YouTube with Analytics Access' : 'Connect Analytics'}</Button>}
  </div></Card>
}

export function AnalyticsBody({ channelId }: { channelId?: string }) {
  const toast = useToast()
  const [range, setRange] = useState('28')
  const q = channelId ? `channel=${encodeURIComponent(channelId)}` : ''
  const status = useApi<AnyRecord>(`/api/analytics/status${q ? `?${q}` : ''}`)
  const syncing = Boolean(status.data?.syncRunning)
  const overview = usePoll<AnyRecord>(`/api/analytics/overview?range=${range}${q ? `&${q}` : ''}`, syncing ? 4000 : 0)
  useEffect(() => { if (!syncing) return; const t = window.setInterval(() => void status.refresh(), 3000); return () => window.clearInterval(t) }, [syncing])
  const [busy, setBusy] = useState(false)
  if (status.loading && !status.data) return <Loading label="Checking analytics" />
  if (status.error) return <ErrorBox message={status.error} retry={status.refresh} />
  const st = status.data || {}, auth = st.auth || {}, sync = st.sync || {}
  const o = overview.data || {}, p = o.processed || {}, live = o.live || {}
  const runSync = async () => {
    setBusy(true)
    const r = await postDetailed('/api/analytics/sync', { channelId: st.channel?.channelId, kind: 'all' })
    setBusy(false)
    if (!r.ok) toast({ type: 'error', title: 'Sync could not start', message: detailMessage(r.data) }); else { toast({ type: 'info', title: 'Analytics sync started', message: 'This takes a few seconds.' }); void status.refresh() }
  }
  const dismissAlert = async (id: number) => { await postDetailed(`/api/analytics/alerts/${id}/dismiss`); void overview.refresh() }
  if (!auth.analyticsAuthorized) return <ConnectPanel status={st} onChange={() => void status.refresh()} />
  return <div className="page-stack analytics-body">
    <div className="latency-note"><Clock3 size={14} /><span>{st.latencyNote}</span></div>
    <Card className="sync-card"><div><span className="eyebrow">SYNC</span><b>{sync.lastPublicSync || sync.lastProcessedSync ? `Last synced ${timeAgo(sync.lastPublicSync || sync.lastProcessedSync)}` : 'Not synced yet'}</b>
      <small>{sync.autoSyncEnabled ? `Automatic: public stats every ${st.schedule?.publicEveryHours} h, processed analytics every ${st.schedule?.processedEveryHours} h · next ${dateTime(sync.nextPublicSync)}` : 'Automatic sync starts after your first sync.'}</small>
      {sync.lastError && <small className="text-red"><AlertTriangle size={12} /> {sync.lastError}</small>}</div>
      <Button variant={sync.lastPublicSync ? 'secondary' : 'primary'} disabled={busy || syncing} onClick={() => void runSync()}>{syncing ? <LoaderCircle className="spin" size={15} /> : <RefreshCw size={15} />} {syncing ? 'Syncing…' : sync.lastPublicSync ? 'Sync now' : 'Run first sync'}</Button></Card>
    {!o.hasData ? <Card><Empty title="No analytics yet" note="Run the first sync to load your channel's history." icon={<BarChart3 size={20} />} /></Card> : <>
      <section><div className="section-label"><Radio size={13} /> LIVE / RECENT STATS <small>YouTube Data API · as of {dateTime(live.fetchedAt)}</small></div>
        <div className="kpi-row small"><div className="kpi"><span>Subscribers</span><b>{compact(live.subscribers)}</b></div><div className="kpi"><span>Total channel views</span><b>{compact(live.totalViews)}</b></div><div className="kpi"><span>Public videos</span><b>{compact(live.videoCount)}</b></div></div></section>
      <section><div className="section-label-row"><div className="section-label"><BarChart3 size={13} /> PROCESSED ANALYTICS <small>YouTube Analytics API · processed through {p.processedThrough ? dateLabel(p.processedThrough) : '—'}</small></div>
        <div className="filter-pills">{RANGES.map(([id, l]) => <button key={id} className={range === id ? 'selected' : ''} onClick={() => setRange(id)}>{l}</button>)}</div></div>
        <div className="kpi-row"><div className="kpi"><span>Total Views</span><b>{compact(p.views)}</b></div><div className="kpi"><span>Watch Time</span><b>{hours(p.hoursWatched)}</b></div><div className="kpi"><span>Subscribers Gained</span><b>{p.subsNet == null ? '—' : `${p.subsNet >= 0 ? '+' : ''}${compact(p.subsNet)}`}</b><small>{compact(p.subsGained)} gained · {compact(p.subsLost)} lost</small></div><div className="kpi"><span>Average View Duration</span><b>{dur(p.avgViewDuration)}</b></div><div className="kpi"><span>Videos Published</span><b>{compact(p.videosPublished)}</b></div></div>
        {p.provisionalDays > 0 && <p className="muted-note">{p.provisionalDays} recent day(s) in this range are provisional and may still change.</p>}
        <div className="chart-grid">
          <LineChart title="Views Over Time" rows={o.series || []} valueKey="views" format={(v) => compact(v)} />
          <LineChart title="Watch Time Over Time (minutes)" rows={o.series || []} valueKey="minutesWatched" format={(v) => compact(v)} />
          <LineChart title="Subscribers Over Time (net per day)" rows={o.series || []} valueKey="subsNet" format={(v) => `${v > 0 ? '+' : ''}${Math.round(v)}`} />
          <LineChart title="Average View Duration" rows={o.series || []} valueKey="avgViewDuration" format={(v) => formatDuration(v)} />
        </div></section>
      <div className="analytics-two">
        <Card><SectionTitle title="Insights" note="Observed patterns, not proof of cause" /><div className="insight-list">{(o.insights || []).map((i: AnyRecord) => <div key={i.id} className={`insight insight-${i.kind}`}><Sparkles size={15} /><p>{i.text}</p></div>)}{!o.insights?.length && <p className="muted-note">Insights appear after a sync.</p>}</div></Card>
        <Card><SectionTitle title="Alerts" /><div className="alert-list">{(o.alerts || []).map((a: AnyRecord) => <div key={a.id} className={`cr-alert sev-${a.severity}`}><Bell size={14} /><div><b>{a.title}</b><p>{a.message}</p><small>{timeAgo(a.created_at)}</small></div><button className="icon-button" onClick={() => void dismissAlert(a.id)} aria-label="Dismiss alert"><X size={14} /></button></div>)}{!o.alerts?.length && <p className="muted-note">No alerts.</p>}</div></Card>
      </div>
      <Card className="table-panel"><SectionTitle title="Recent Videos" note="Click a video for its full performance" /><div className="an-table-wrap"><table className="an-table"><thead><tr><th>Video</th><th>Published</th><th>Views</th><th>Watch time</th><th>Avg view</th><th>Avg % viewed</th><th>Likes</th><th>Performance</th></tr></thead>
        <tbody>{(o.videos || []).map((v: AnyRecord) => <tr key={v.videoId}><td><Link to={`/analytics/video/${v.videoId}`}>{v.title}</Link>{v.privacy && v.privacy !== 'public' ? <small> · {v.privacy}</small> : null}</td><td>{dateLabel(v.publishedAt)}</td><td>{compact(v.views)}</td><td>{hours(v.watchHours)}</td><td>{dur(v.avgViewDuration)}</td><td>{pct(v.avgViewPct)}</td><td>{compact(v.likes)}</td><td><PerfLabel label={v.label} reason={v.labelReason} /></td></tr>)}</tbody></table></div></Card>
      <TopicSignals signals={o.signals || []} enabled={Boolean(o.settings?.usePerformanceFeedback)} />
    </>}
  </div>
}

function TopicSignals({ signals, enabled }: { signals: AnyRecord[]; enabled: boolean }) {
  return <Card><SectionTitle title="Topic Performance Signals" note={enabled ? 'Used as one input for automatic topic ranking' : 'Monitoring only — not used for topic selection'} action={<Link className="text-link" to="/settings?section=creator">Setting <ArrowRight size={13} /></Link>} />
    {signals.length ? <div className="signal-list">{signals.map((s) => <div key={s.key} className="signal-row"><span>{s.label}<small> · {s.kind === 'family' ? 'topic family' : 'topic type'} · {s.videos} videos</small></span><b className={s.lift > 0 ? 'text-green' : s.lift < 0 ? 'text-amber' : ''}>{s.lift > 0 ? '+' : ''}{(s.lift * 100).toFixed(0)}%</b></div>)}</div> : <p className="muted-note">Signals need at least two published topic groups with a week or more of processed analytics.</p>}
    <p className="muted-note">Signals are capped at ±15% and shrink toward zero for small samples. Search demand, competition, duplicate protection, domain fit and editorial safety always still apply.</p>
  </Card>
}

export function AnalyticsPage() {
  const [params, setParams] = useSearchParams()
  const { data: channels } = useApi<AnyRecord[]>('/api/creator/channels')
  const channelId = params.get('channel') || channels?.[0]?.channelId || ''
  return <div className="page-stack"><PageTitle eyebrow="PERFORMANCE" title="Analytics" description="How your published videos are doing, from the official YouTube APIs."
    action={channels && channels.length > 1 ? <select className="cr-select" value={channelId} onChange={(e) => setParams({ channel: e.target.value })}>{channels.map((c) => <option key={c.channelId} value={c.channelId}>{c.title}</option>)}</select> : undefined} />
    {channelId ? <AnalyticsBody key={channelId} channelId={channelId} /> : channels ? <Card><Empty title="No channel connected" /></Card> : <Loading />}
  </div>
}

export function VideoAnalyticsPage() {
  const { videoId = '' } = useParams()
  const { data, loading, error, refresh } = useApi<AnyRecord>(`/api/analytics/videos/${videoId}`)
  if (loading && !data) return <Loading />
  if (error || !data) return <ErrorBox message={error || 'No analytics'} retry={refresh} />
  const v = data.video, live = data.live, m = data.processed, f28 = data.first28, cmp = data.compare || {}
  const metricRows = (key: string) => [{ label: 'This video (first 28 days)', value: f28?.[key], own: true }, { label: 'Channel average', value: cmp.channelAverage?.[key], n: cmp.channelAverage?.videos }, { label: 'Recent 10 videos', value: cmp.recent10?.[key], n: cmp.recent10?.videos }, { label: 'Similar topic videos', value: cmp.similarTopic?.[key], n: cmp.similarTopic?.videos }]
  return <div className="page-stack"><div className="project-breadcrumb"><Link to="/analytics">Analytics</Link><ChevronRight size={14} /><span>{v.title}</span></div>
    <div className="va-head"><div><h1>{v.title}</h1><small>Published {dateLabel(v.publishedAt)} · {v.ageDays != null ? `${Math.floor(v.ageDays)} days old` : ''} · {formatDuration(v.durationSeconds)}{v.topicType ? ` · ${v.topicType}` : ''}</small></div><div className="va-actions"><PerfLabel label={data.label?.label} reason={data.label?.reason} /><a className="button" href={v.watchUrl} target="_blank" rel="noreferrer"><ExternalLink size={14} /> YouTube</a>{v.projectSlug && <Link className="button" to={`/videos/${v.projectSlug}`}><Film size={14} /> Video</Link>}</div></div>
    {data.label?.reason && <p className="muted-note">{data.label.reason}</p>}
    <div className="latency-note"><Clock3 size={14} /><span>{data.latencyNote}</span></div>
    <section><div className="section-label"><Radio size={13} /> LIVE / RECENT STATS <small>as of {dateTime(live.fetchedAt)}</small></div><div className="kpi-row small"><div className="kpi"><span>Views</span><b>{compact(live.views)}</b></div><div className="kpi"><span>Likes</span><b>{compact(live.likes)}</b></div><div className="kpi"><span>Comments</span><b>{compact(live.comments)}</b></div></div></section>
    <section><div className="section-label"><BarChart3 size={13} /> PROCESSED ANALYTICS <small>since publish</small></div>
      <div className="kpi-row"><div className="kpi"><span>Views</span><b>{compact(m.views)}</b></div><div className="kpi"><span>Watch time</span><b>{hours(m.hoursWatched)}</b></div><div className="kpi"><span>Average view duration</span><b>{dur(m.avgViewDuration)}</b></div><div className="kpi"><span>Average % viewed</span><b>{pct(m.avgViewPct)}</b></div><div className="kpi"><span>Subscribers</span><b>{m.subsNet == null ? '—' : `${m.subsNet >= 0 ? '+' : ''}${compact(m.subsNet)}`}</b><small>{compact(m.subsGained)} gained · {compact(m.subsLost)} lost</small></div><div className="kpi"><span>Likes</span><b>{compact(m.likes)}</b></div></div>
      <div className="chart-grid"><LineChart title="Views per day" rows={data.series || []} valueKey="views" format={(x) => compact(x)} /><LineChart title="Views since publish (cumulative)" rows={data.series || []} valueKey="cumulativeViews" format={(x) => compact(x)} /></div></section>
    <Card><SectionTitle title="Compared with" note="First 28 days of each video (processed days only)" />
      <div className="compare-grid"><div><h3>Views</h3><CompareBars rows={metricRows('views')} format={(x) => compact(x)} /></div><div><h3>Average view duration</h3><CompareBars rows={metricRows('avgViewDuration')} format={(x) => formatDuration(x)} /></div><div><h3>Average % viewed</h3><CompareBars rows={metricRows('avgViewPct')} format={(x) => `${x.toFixed(0)}%`} /></div><div><h3>Net subscribers</h3><CompareBars rows={metricRows('subsNet')} format={(x) => `${x >= 0 ? '+' : ''}${Math.round(x)}`} /></div></div></Card>
  </div>
}

// ---------------------------------------------------------------- settings section + automation learning + advanced logs

export function CreatorSettingsSection() {
  const toast = useToast()
  const { data, refresh } = useApi<AnyRecord>('/api/creator/settings')
  const [budget, setBudget] = useState('')
  useEffect(() => { if (data) setBudget(String(data.standardBudgetPerVideo)) }, [data])
  const save = async (body: AnyRecord, msg: string) => {
    const r = await postDetailed('/api/creator/settings', body)
    if (r.ok) { toast({ type: 'success', title: msg }); void refresh() } else toast({ type: 'error', title: 'Could not save', message: detailMessage(r.data) })
  }
  if (!data) return <Loading />
  return <><div className="settings-section-head"><h2>Creator</h2><p>How Generate Video and analytics behave.</p></div>
    <div className="setting-row"><div><b>Budget per generated video</b><small>Standard Generation stops if a video would cost more. Lifetime cap: {money(data.lifetimeCap)} (unchanged here).</small></div><div className="setting-value inline-edit"><span>$</span><input type="number" min={0.05} max={5} step={0.05} value={budget} onChange={(e) => setBudget(e.target.value)} /><Button size="small" onClick={() => void save({ standardBudgetPerVideo: Number(budget) }, 'Budget saved')}>Save</Button></div></div>
    <div className="setting-row"><div><b>Notify me when a video is ready</b><small>Uses your browser’s notification permission.</small></div><div className="setting-value"><label className="switch"><input type="checkbox" checked={Boolean(data.notifyWhenReady)} onChange={(e) => void save({ notifyWhenReady: e.target.checked }, 'Saved')} /><span /></label></div></div>
    <div className="setting-row"><div><b>Use Performance Feedback for Topic Selection</b><small>Off: analytics still monitors and explains performance but never changes topic ranking. On: stronger topic families get a small boost (at most ±15%) as one input; search demand, competition, duplicate protection, domain fit and editorial safety still apply.</small></div><div className="setting-value"><label className="switch"><input type="checkbox" checked={Boolean(data.usePerformanceFeedback)} onChange={(e) => void save({ usePerformanceFeedback: e.target.checked }, e.target.checked ? 'Performance feedback on' : 'Performance feedback off')} /><span /></label></div></div>
    <div className="settings-callout"><ShieldCheck size={16} /><span>Generate Video never posts by itself. Script and visual checks pass automatically only when every deterministic check passes; AI images and flagged content always wait for you.</span></div>
  </>
}

export function LearningPanel() {
  const { data } = useApi<AnyRecord>('/api/analytics/signals')
  if (!data) return null
  const comparisons = (data.insights || []).filter((i: AnyRecord) => i.kind === 'comparison')
  return <Card className="learning-panel"><SectionTitle title="What the system is learning" note={data.enabled ? 'Performance feedback is ON (one bounded input)' : 'Performance feedback is OFF (monitoring only)'} action={<Link className="text-link" to="/analytics">Analytics <ArrowRight size={13} /></Link>} />
    <div className="learning-facts"><div><span>Best recent topic family</span><b>{data.best ? `${data.best.label} (+${(data.best.lift * 100).toFixed(0)}%)` : 'Not enough data yet'}</b></div><div><span>Weakest</span><b>{data.weakest ? `${data.weakest.label} (${(data.weakest.lift * 100).toFixed(0)}%)` : '—'}</b></div></div>
    {comparisons.slice(0, 2).map((i: AnyRecord) => <p key={i.id} className="muted-note">{i.text}</p>)}
    {!comparisons.length && (data.insights || [])[0] && <p className="muted-note">{data.insights[0].text}</p>}
  </Card>
}

export function RawLogsPage() {
  const { data: jobs, refresh } = useApi<AnyRecord[]>('/api/jobs')
  const { data: autoLog } = useApi<AnyRecord[]>('/api/automation/log?limit=100')
  const { data: an } = useApi<AnyRecord>('/api/analytics/status')
  const [open, setOpen] = useState<AnyRecord | null>(null)
  return <div className="page-stack"><PageTitle eyebrow="ADVANCED" title="Raw Logs" description="Factory jobs, automation events and analytics syncs." action={<Button onClick={refresh}><RefreshCw size={15} /> Refresh</Button>} />
    <Card><SectionTitle title="Factory jobs" />{jobs?.length ? <div className="log-rows">{jobs.map((j) => <button key={j.id} className="log-row" onClick={async () => setOpen(await getJson(`/api/jobs/${j.id}`))}><code>{j.id}</code><span>{j.label}</span><StatusBadge status={j.status === 'completed' ? 'completed' : j.status === 'running' ? 'running' : 'failed'} label={j.status} /><small>{dateTime(j.startedAt)}</small></button>)}</div> : <Empty title="No jobs yet" />}</Card>
    <Card><SectionTitle title="Automation events" />{autoLog?.length ? <div className="log-rows">{autoLog.map((e) => <div key={e.id} className="log-row"><code>{e.event_type}</code><span>{e.message}</span><small>{dateTime(e.timestamp)}</small></div>)}</div> : <Empty title="No automation events" />}</Card>
    <Card><SectionTitle title="Analytics syncs" />{an?.recentSyncs?.length ? <div className="log-rows">{an.recentSyncs.map((s: AnyRecord) => <div key={s.id} className="log-row"><code>{s.kind}</code><span>{s.status}{s.error ? ` — ${s.error}` : ''}</span><small>{dateTime(s.started_at)} · {s.trigger}</small></div>)}</div> : <Empty title="No analytics syncs yet" />}</Card>
    {open && <Modal title={open.label} description={`${open.status} · ${dateTime(open.startedAt)}`} width="wide" onClose={() => setOpen(null)}><pre className="job-log-view">{open.log || 'No output recorded.'}</pre></Modal>}
  </div>
}

export const CreatorIcons = { Gauge, Users, WalletCards, Activity }
