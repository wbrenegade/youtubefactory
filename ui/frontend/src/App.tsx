import { useEffect, useMemo, useState, createContext, useContext, type ReactNode, type FormEvent } from 'react'
import { Link, NavLink, Outlet, Route, Routes, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import {
  Activity, ArrowDownRight, ArrowRight, ArrowUpRight, AudioLines, Banknote, Battery, BookOpen, Boxes, Check,
  CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, CircleHelp, CirclePlay, Clapperboard, Clock3, FileText,
  Film, Gauge, Globe2, HardDrive, History, Home, Layers3, ListOrdered, LoaderCircle, Menu, MoreHorizontal,
  Pause, Play, Plus, Radio, RefreshCw, Search, Settings, ShieldCheck, Sparkles, SquareArrowOutUpRight,
  CalendarClock, ExternalLink, TerminalSquare, ThumbsDown, ThumbsUp, Upload, Video, WalletCards, WandSparkles, X, Youtube,
} from 'lucide-react'
import { AutomationPage } from './AutomationPage'
import { Library } from 'lucide-react'
import {
  AnalyticsPage as CreatorAnalyticsPage, ChannelDetailPage, CreatorChannelsPage, CreatorSettingsSection, CreatorVideosPage, GenerationWatcher,
  HomePage, LearningPanel, RawLogsPage, TopicsPage, VideoAnalyticsPage, VideoReadyPage,
} from './creator'
import { ChannelPage, ChannelSetupWizard, ChannelsHubPage } from './channelsSetup'
import {
  type AnyRecord, type Toast, NewIdeaContext, ToastContext, API, getJson, postJson, useApi, useToast, money, formatDuration,
  dateLabel, timeAgo, statusKey, StatusBadge, PageTitle, SectionTitle, Button, IconBox, Empty, Loading, ErrorBox, Card,
  ProgressBar, Modal, PublishTab,
} from './shared'

const DOMAINS = [
  ['automotive', 'Automotive'], ['technology', 'Technology'], ['science', 'Science'], ['history', 'History'],
  ['home_repair', 'Home Repair'], ['personal_finance', 'Personal Finance'], ['general_education', 'General Education'],
]

function NewIdeaModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const toast = useToast()
  const { data: profiles } = useApi<AnyRecord[]>('/api/domains')
  const [idea, setIdea] = useState('')
  const [domain, setDomain] = useState('automotive')
  const [notes, setNotes] = useState('')
  const [busy, setBusy] = useState(false)
  const domainOptions = profiles?.length ? profiles.map((x) => [x.id, x.label]) : DOMAINS
  useEffect(() => { if (open) { setIdea(''); setDomain('automotive'); setNotes('') } }, [open])
  if (!open) return null
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true)
    try { const item = await postJson('/api/ideas', { idea, domain, notes }); toast({ type: 'success', title: 'Idea added to queue', message: `${item.id} · ${item.domain}` }); onClose() }
    catch (e) { toast({ type: 'error', title: 'Could not add idea', message: (e as Error).message }) } finally { setBusy(false) }
  }
  return <Modal title="Add a video idea" description="Your idea will join the existing factory queue." onClose={onClose} footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" type="submit" form="new-idea-form" disabled={busy || idea.trim().length < 4}>{busy ? <LoaderCircle className="spin" size={16} /> : <Plus size={16} />} Add to queue</Button></>}>
    <form id="new-idea-form" className="form-stack" onSubmit={submit}><label>Video idea or question<input autoFocus placeholder="e.g. Why do headlights get cloudy?" value={idea} onChange={(e) => setIdea(e.target.value)} maxLength={240} required /></label>
      <label>Domain<select value={domainOptions.some(([id]) => id === domain) ? domain : String(domainOptions[0]?.[0] || 'automotive')} onChange={(e) => setDomain(e.target.value)}>{domainOptions.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>Notes <span className="optional">Optional</span><textarea rows={3} placeholder="Context or angle to keep in mind" value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={1000} /></label>
      <div className="form-hint"><ShieldCheck size={15} /> Added ideas use the current queue and existing approval gates.</div>
    </form>
  </Modal>
}

// Phase 14: simple creator navigation. Every engineering page is kept, under Advanced.
const navItems = [
  { to: '/', label: 'Home', icon: Home, end: true },
  { to: '/topics', label: 'Topics', icon: Library },
  { to: '/videos', label: 'Videos', icon: Film },
  { to: '/automation', label: 'Automation', icon: CalendarClock },
  { to: '/analytics', label: 'Analytics', icon: Activity },
  { to: '/channels', label: 'Channels', icon: Radio },
  { to: '/settings', label: 'Settings', icon: Settings },
]
const advancedItems = [
  { to: '/advanced/dashboard', label: 'Factory Dashboard', icon: Gauge },
  { to: '/queue', label: 'Queue', icon: ListOrdered },
  { to: '/ideas', label: 'Ideas', icon: Sparkles },
  { to: '/projects', label: 'Projects', icon: Boxes },
  { to: '/review', label: 'Review Center', icon: ShieldCheck },
  { to: '/advanced/videos', label: 'Renders & Publish History', icon: Video },
  { to: '/advanced/stats', label: 'Factory Stats', icon: HardDrive },
  { to: '/advanced/logs', label: 'Raw Logs', icon: TerminalSquare },
  { to: '/setup', label: 'Setup wizard', icon: WandSparkles },
]

function JobStatusBar() {
  const [job, setJob] = useState<AnyRecord | null>(null)
  const [details, setDetails] = useState<AnyRecord | null>(null)
  const [dismissedId, setDismissedId] = useState('')
  const toast = useToast()
  useEffect(() => {
    let lastId = '', lastStatus = ''
    const poll = async () => {
      try {
        const list = await getJson('/api/jobs') as AnyRecord[]
        const current = list.find((x) => x.status === 'running') || null
        const recent = list[0] && ['completed', 'failed', 'interrupted'].includes(list[0].status) && list[0].id !== dismissedId ? list[0] : null
        setJob(current || recent)
        if (!current && lastId && lastStatus === 'running') {
          const done = list.find((x) => x.id === lastId)
          if (done) toast({ type: done.status === 'failed' ? 'error' : 'success', title: done.status === 'failed' ? 'Factory job failed' : 'Factory job finished', message: done.error || done.result?.stopped || 'Project state has been refreshed.' })
          window.dispatchEvent(new Event('factory-refresh'))
        }
        if (current) { lastId = current.id; lastStatus = current.status } else if (list[0]) { lastId = list[0].id; lastStatus = list[0].status }
      } catch { /* keep the app usable while the backend starts */ }
    }
    void poll()
    const timer = window.setInterval(poll, 1400)
    return () => window.clearInterval(timer)
  }, [dismissedId])
  if (!job || job.kind === 'generate') return null  // Generate Video shows its own friendly progress; raw output stays under Details
  const running = job.status === 'running'
  const openDetails = async () => { try { setDetails(await getJson(`/api/jobs/${job.id}`)) } catch (e) { toast({ type: 'error', title: 'Could not open job details', message: (e as Error).message }) } }
  return <><div className={`job-banner ${running ? '' : `job-${job.status}`}`}><span className="job-pulse">{running ? <LoaderCircle className="spin" size={16} /> : job.status === 'completed' ? <CheckCircle2 size={16} /> : <CircleHelp size={16} />}</span><div><b>{job.label}</b><small>{job.latestLine || (running ? 'Working…' : job.error || 'Job finished.')}</small></div><button className="job-details-link" onClick={() => void openDetails()}>View Details <ArrowRight size={13} /></button><span className="job-live">{running ? 'RUNNING' : job.status.toUpperCase()}</span>{!running && <button className="job-dismiss" onClick={() => setDismissedId(job.id)} aria-label="Dismiss latest job"><X size={14} /></button>}</div>
    {details && <Modal title={details.label || 'Factory job details'} description={`${details.status} · Started ${dateLabel(details.startedAt)}`} onClose={() => setDetails(null)} width="wide"><div className="job-detail-summary"><span>Job ID</span><code>{details.id}</code>{details.error && <span className="job-error-text">{details.error}</span>}</div><pre className="job-log-view">{details.log || 'No command output was recorded for this job.'}</pre></Modal>}
  </>
}

function AppLayout() {
  const [collapsed, setCollapsed] = useState(false)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [newOpen, setNewOpen] = useState(false)
  const location = useLocation(), navigate = useNavigate()
  const advancedActive = advancedItems.some((x) => location.pathname === x.to || location.pathname.startsWith('/projects/'))
  const [advancedOpen, setAdvancedOpen] = useState(() => { try { return localStorage.getItem('ytf-advanced-open') === '1' } catch { return false } })
  const toggleAdvanced = () => setAdvancedOpen((v) => { try { localStorage.setItem('ytf-advanced-open', v ? '0' : '1') } catch { /* optional */ } return !v })
  const routeName = useMemo(() => {
    if (location.pathname.startsWith('/projects/')) return 'Advanced · Project workspace'
    if (location.pathname.startsWith('/videos/')) return 'Videos · Video'
    if (location.pathname.startsWith('/analytics/video/')) return 'Analytics · Video'
    if (location.pathname.startsWith('/channels/')) return 'Channels · Channel'
    const adv = advancedItems.find((x) => x.to === location.pathname)
    if (adv) return `Advanced · ${adv.label}`
    return navItems.find((x) => x.to === location.pathname)?.label || 'Home'
  }, [location.pathname])
  const { data: health } = useApi<AnyRecord>('/api/health')
  return <NewIdeaContext.Provider value={() => setNewOpen(true)}>
    <div className={`app-shell ${collapsed ? 'collapsed' : ''} ${mobileOpen ? 'mobile-open' : ''}`}>
      <aside className="sidebar">
        <Link to="/" className="brand"><span className="brand-mark"><Clapperboard size={19} /></span><span className="brand-name">YouTube<span>Factory</span></span><span className="brand-version">LOCAL</span></Link>
        <div className="workspace-chip"><span className="workspace-avatar">Y</span><div><b>Creator workspace</b><small>Local factory</small></div><ChevronDown size={15} /></div>
        <div className="nav-section-label">CREATE</div>
        <nav className="main-nav">{navItems.map(({ to, label, icon: Icon, end }) => <NavLink key={to} to={to} end={end} onClick={() => setMobileOpen(false)} className={({ isActive }) => `nav-link ${isActive || (to !== '/' && location.pathname.startsWith(`${to}/`)) ? 'active' : ''}`}><Icon size={18} strokeWidth={1.8} /><span>{label}</span></NavLink>)}</nav>
        <button className={`nav-advanced-toggle ${advancedOpen || advancedActive ? 'open' : ''}`} onClick={toggleAdvanced} aria-expanded={advancedOpen || advancedActive}><TerminalSquare size={16} /><span>Advanced</span><ChevronDown size={14} /></button>
        {(advancedOpen || advancedActive) && <nav className="main-nav advanced-nav">{advancedItems.map(({ to, label, icon: Icon }) => <NavLink key={to} to={to} onClick={() => setMobileOpen(false)} className={({ isActive }) => `nav-link subtle-link ${isActive || (to === '/projects' && location.pathname.startsWith('/projects/')) ? 'active' : ''}`}><Icon size={16} strokeWidth={1.8} /><span>{label}</span></NavLink>)}</nav>}
        <div className="sidebar-bottom"><div className="sidebar-divider" />
          <div className="local-card"><div className="local-card-icon"><ShieldCheck size={16} /></div><div><b>Private by default</b><small>Runs on this computer</small></div><span className="green-dot" /></div>
          <button className="collapse-control" onClick={() => setCollapsed(!collapsed)}><ChevronLeft size={16} /><span>Collapse sidebar</span></button>
        </div>
      </aside>
      <div className="main-column">
        <header className="topbar"><button className="mobile-menu icon-button" onClick={() => setMobileOpen(!mobileOpen)}><Menu size={19} /></button><div className="breadcrumbs"><span>Workspace</span><ChevronRight size={14} /><b>{routeName}</b></div>
          <div className="topbar-actions"><div className="health-pill"><span className="green-dot" />{health?.ok ? 'Factory healthy' : 'Connecting…'}</div><div className="topbar-divider" /><button className="button primary compact" onClick={() => navigate('/')}><Plus size={16} /> Create Video</button><div className="user-avatar" title="Local user">T</div></div>
        </header>
        <JobStatusBar />
        <GenerationWatcher />
        <main className="main-content"><Outlet /></main>
        <footer className="app-footer"><span><span className="green-dot" /> YouTubeFactory is running locally</span><span>Local control center <i>·</i> Nothing publishes automatically</span></footer>
      </div>
      {mobileOpen && <button className="mobile-scrim" aria-label="Close navigation" onClick={() => setMobileOpen(false)} />}
      <NewIdeaModal open={newOpen} onClose={() => setNewOpen(false)} />
    </div>
  </NewIdeaContext.Provider>
}

function DashboardPage() {
  const { data, loading, error, refresh } = useApi<AnyRecord>('/api/dashboard')
  const openNewIdea = useContext(NewIdeaContext)
  if (loading && !data) return <Loading label="Loading dashboard" />
  if (error) return <ErrorBox message={error} retry={refresh} />
  const d = data || {}, counts = d.counts || {}
  const stats = [
    { label: 'Videos in queue', value: counts.queue || 0, caption: 'Ideas ready to start', icon: ListOrdered, tone: 'blue' },
    { label: 'In progress', value: counts.inProgress || 0, caption: 'Moving through the factory', icon: Activity, tone: 'violet' },
    { label: 'Waiting for review', value: counts.waitingReview || 0, caption: 'Your decision is needed', icon: ShieldCheck, tone: 'amber' },
    { label: 'Ready to upload', value: counts.ready || 0, caption: 'Accepted render required', icon: CirclePlay, tone: 'green' },
    { label: 'Completed', value: counts.completed || 0, caption: 'Accepted by a human', icon: CheckCircle2, tone: 'teal' },
  ]
  const cap = Number(d.lifetimeCap || 0), spend = Number(d.spend || 0)
  return <div className="page-stack">
    <PageTitle eyebrow="OVERVIEW" title="Good to see you, Tyler" description="Here’s what’s happening across your video factory." action={<Button variant="primary" onClick={openNewIdea}><Plus size={17} /> New Video</Button>} />
    <div className="stats-grid">{stats.map((s) => <Card key={s.label} className="stat-card"><div className="stat-top"><span>{s.label}</span><IconBox tone={s.tone}><s.icon size={17} /></IconBox></div><strong>{s.value}</strong><small>{s.caption}</small></Card>)}</div>
    <div className="dashboard-feature-grid">
      <Card className="budget-card"><div className="card-heading"><div><span className="eyebrow">LIFETIME AI SPEND</span><h2>{money(spend)}</h2></div><IconBox tone="lime"><WalletCards size={18} /></IconBox></div>
        {cap > 0 ? <><div className="budget-line"><span>Configured cap</span><b>{money(cap)}</b></div><ProgressBar value={spend / cap * 100} /><div className="budget-foot"><span>{money(Math.max(0, cap - spend))} remaining</span><Link to="/settings?section=budget">Manage budget <ArrowRight size={14} /></Link></div></> : <div className="cap-not-set"><span>No lifetime cap is configured</span><Link to="/settings?section=budget">View budget settings <ArrowRight size={14} /></Link></div>}
      </Card>
      <Card className="active-card"><div className="section-title"><div><span className="eyebrow">CURRENT WORK</span><h2>Active project</h2></div><Link to="/projects">All projects <ArrowRight size={14} /></Link></div>
        {d.activeProject ? <Link className="active-project" to={`/projects/${d.activeProject.slug}`}><div className="active-project-art"><Clapperboard size={23} /><span>{d.activeProject.domainLabel}</span></div><div className="active-project-info"><div className="active-project-title"><h3>{d.activeProject.title}</h3><StatusBadge status={d.activeProject.status} label={d.activeProject.statusLabel} /></div><p>{d.activeProject.stage} <span>·</span> {d.activeProject.wordCount ? `${d.activeProject.wordCount.toLocaleString()} words` : 'Project in progress'}</p><div className="active-project-bottom"><span>Project spend <b>{money(d.activeProject.projectSpend)}</b></span><span>Open workspace <ArrowRight size={14} /></span></div></div></Link> : <Empty title="No active project" note="Start the next idea in your queue when you’re ready." icon={<Boxes size={20} />} />}
      </Card>
    </div>
    <div className="dashboard-lower-grid">
      <Card><SectionTitle title="Latest videos" note="Recently rendered projects" action={<Link to="/videos" className="text-link">View all <ArrowRight size={14} /></Link>} />
        {d.recentVideos?.length ? <div className="latest-videos">{d.recentVideos.slice(0, 3).map((p: AnyRecord) => <Link key={p.slug} to={`/projects/${p.slug}?tab=render`} className="latest-video-row"><div className="video-thumb">{p.thumbnail ? <img src={p.thumbnail} /> : <Film size={20} />}<span>{formatDuration(p.durationSeconds)}</span></div><div className="latest-video-copy"><b>{p.title}</b><small>{p.domainLabel} <i>·</i> {dateLabel(p.renderedAt)}</small></div><StatusBadge status={p.accepted ? 'completed' : p.status} label={p.accepted ? 'Accepted' : p.statusLabel} /><ChevronRight size={16} className="row-chevron" /></Link>)}</div> : <Empty title="No renders yet" note="Your finished videos will appear here." icon={<Film size={20} />} />}
      </Card>
      <Card><SectionTitle title="Recent activity" note="Across all projects" action={<Link to="/analytics" className="text-link">Activity log <ArrowRight size={14} /></Link>} />
        {d.recentActivity?.length ? <div className="activity-list">{d.recentActivity.map((a: AnyRecord, i: number) => <div className="activity-row" key={`${a.project}-${a.at}-${i}`}><span className="activity-dot" /><div><b>{a.label}</b><small><Link to={`/projects/${a.project}`}>{a.title || a.project}</Link> <i>·</i> {timeAgo(a.at)}</small></div></div>)}</div> : <Empty title="Activity will show here" note="Factory work and review decisions appear in this timeline." icon={<History size={20} />} />}
      </Card>
    </div>
    <div className="dashboard-note"><ShieldCheck size={16} /><span>Script approval, visual approval, and render acceptance always stay in your hands.</span><Link to="/review">Open Review Center <ArrowRight size={14} /></Link></div>
  </div>
}

function IdeasPage() {
  const { data, loading, error, refresh } = useApi<AnyRecord[]>('/api/queue')
  const openNewIdea = useContext(NewIdeaContext), toast = useToast()
  const [confirm, setConfirm] = useState<AnyRecord | null>(null)
  const [busyKey, setBusyKey] = useState('')
  const perform = async (row: AnyRecord, action: string) => {
    setBusyKey(`${row.id}-${action}`)
    try { await postJson(`/api/queue/${row.id}/${action}`); toast({ type: 'success', title: action === 'remove' ? 'Idea removed from queue' : `Idea ${action === 'start' ? 'started' : `${action}d`}`, message: row.idea }) }
    catch (e) { toast({ type: 'error', title: 'Queue action failed', message: (e as Error).message }) } finally { setBusyKey(''); setConfirm(null) }
  }
  const resumeProject = async (row: AnyRecord) => {
    setBusyKey(`${row.id}-resume-project`)
    try { const job = await postJson(`/api/projects/${row.projectSlug}/resume`); toast({ type: 'info', title: 'Project resume started', message: `Job ${job.id} is running with paid calls disabled.` }) }
    catch (e) { toast({ type: 'error', title: 'Could not resume project', message: (e as Error).message }) } finally { setBusyKey('') }
  }
  const items = data || []
  return <div className="page-stack"><PageTitle eyebrow="IDEAS" title="Your idea library" description="Ideas flow into the factory through the existing production queue." action={<Button variant="primary" onClick={openNewIdea}><Plus size={16} /> Add Idea</Button>} />
    <Card className="table-panel"><div className="table-toolbar"><div><b>{items.length} ideas and projects</b><small>Sorted by factory priority and queue order</small></div><Button size="small" onClick={refresh}><RefreshCw size={15} /> Refresh</Button></div>
      {loading && !data ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : items.length === 0 ? <Empty title="Your idea queue is empty" note="Add a topic to start building your library." icon={<Sparkles size={21} />} /> : <div className="ideas-list">{items.map((row) => <div className="idea-row" key={row.id}>
        <div className="idea-ident"><span className="idea-id">{row.id}</span><div><b>{row.idea}</b><small>{row.domain || 'General Education'}{row.projectSlug && <> <i>·</i> <Link to={`/projects/${row.projectSlug}`}>{row.projectSlug}</Link></>}</small></div></div>
        <div className="idea-stage"><span>{row.stage || 'Queued'}</span><small>{row.addedAt ? dateLabel(row.addedAt) : 'Imported project'}</small></div><StatusBadge status={row.status} label={row.statusLabel} />
        <div className="idea-actions">{row.status === 'queued' && <Button size="small" variant="primary" disabled={!!busyKey} onClick={() => void perform(row, 'start')}>{busyKey === `${row.id}-start` ? <LoaderCircle className="spin" size={14} /> : <Play size={14} />} Start</Button>}
          {row.status === 'paused' && <Button size="small" variant="primary" disabled={!!busyKey} onClick={() => void perform(row, 'resume')}><Play size={14} /> Resume</Button>}
          {['running', 'waiting_for_script_review', 'waiting_for_video_review'].includes(row.status) && row.projectSlug && <Button size="small" onClick={() => void perform(row, 'pause')} disabled={!!busyKey}><Pause size={14} /> Pause</Button>}
          {['blocked', 'failed'].includes(row.status) && <Button size="small" variant="primary" disabled={!!busyKey} onClick={() => void perform(row, 'resume')}><RefreshCw size={14} /> Resume</Button>}
          {!row.projectSlug && row.status === 'queued' && <button className="icon-button danger-hover" onClick={() => setConfirm(row)} aria-label="Remove idea"><MoreHorizontal size={17} /></button>}
          {row.projectSlug && row.status === 'legacy' && <Button size="small" variant="primary" disabled={!!busyKey} onClick={() => void resumeProject(row)}><Play size={14} /> Resume</Button>}
          {row.projectSlug && <Link className="icon-button" to={`/projects/${row.projectSlug}`} aria-label="Open project"><ChevronRight size={17} /></Link>}
        </div>
      </div>)}</div>}
    </Card>
    {confirm && <Modal title="Remove this idea?" description="The queue keeps a history entry. No project or video files will be deleted." onClose={() => setConfirm(null)} footer={<><Button onClick={() => setConfirm(null)}>Cancel</Button><Button variant="danger" onClick={() => void perform(confirm, 'remove')}>Remove idea</Button></>}><div className="confirm-summary"><Sparkles size={18} /><b>{confirm.idea}</b></div></Modal>}
  </div>
}

function QueuePage() {
  const { data, loading, error, refresh } = useApi<AnyRecord[]>('/api/queue')
  const toast = useToast()
  const [confirm, setConfirm] = useState<AnyRecord | null>(null)
  const [busy, setBusy] = useState(false)
  const run = async (endpoint: string, title: string) => {
    setBusy(true)
    try { const job = await postJson(endpoint); toast({ type: 'info', title, message: `Job ${job.id} started. Human gates remain active.` }) }
    catch (e) { toast({ type: 'error', title: 'Could not start factory work', message: (e as Error).message }) } finally { setBusy(false) }
  }
  const action = async (row: AnyRecord, verb: string) => {
    try { await postJson(`/api/queue/${row.id}/${verb}`); toast({ type: 'success', title: `Queue item ${verb}d` }) } catch (e) { toast({ type: 'error', title: 'Queue action failed', message: (e as Error).message }) }
    setConfirm(null)
  }
  const rows = data || [], active = rows.find((x) => ['running', 'waiting_for_script_review', 'waiting_for_video_review'].includes(x.status))
  return <div className="page-stack"><PageTitle eyebrow="PRODUCTION" title="Factory queue" description="Manage order and run the factory one controlled step at a time." action={<Button onClick={refresh}><RefreshCw size={15} /> Refresh</Button>} />
    <Card className="queue-controls"><div className="queue-control-copy"><IconBox tone="lime"><Gauge size={19} /></IconBox><div><b>Factory controls</b><small>{active ? `Current active item: ${active.idea}` : 'The factory is idle and ready for its next queued idea.'}</small></div></div>
      <div className="queue-control-actions"><Button disabled={busy} onClick={() => void run('/api/jobs/run-one-step', 'One factory step is running')}><Play size={15} /> Run One Step</Button><Button variant="primary" disabled={busy} onClick={() => void run('/api/jobs/run-until-human-review', 'Factory is running until a review gate')}><Sparkles size={15} /> Run Until Human Review</Button></div></Card>
    <Card className="table-panel"><SectionTitle title="Queue order" note="Existing order is preserved while work is active." />
      {loading && !data ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : rows.length === 0 ? <Empty title="Nothing in the queue" note="Add a video idea to get started." /> : <div className="queue-list">{rows.map((row, index) => <div className={`queue-row ${row.id === active?.id ? 'is-active' : ''}`} key={row.id}>
        <span className="queue-order">{String(index + 1).padStart(2, '0')}</span><span className="queue-grip"><span /><span /><span /></span><div className="queue-main"><div className="queue-titleline"><b>{row.idea}</b>{row.id === active?.id && <span className="active-label"><span className="green-dot" /> ACTIVE FACTORY PROJECT</span>}</div><small>{row.domain} <i>·</i> {row.stage || 'Waiting to start'}{row.projectSlug && <> <i>·</i> <Link to={`/projects/${row.projectSlug}`}>{row.projectSlug}</Link></>}</small></div><StatusBadge status={row.status} label={row.statusLabel} />
        <div className="queue-actions">{row.status === 'queued' && <Button size="small" variant="primary" disabled={busy} onClick={() => void run(`/api/queue/${row.id}/start`, `Starting ${row.id}`)}><Play size={14} /> Start</Button>}{row.status === 'paused' && <Button size="small" variant="primary" onClick={() => void action(row, 'resume')}><Play size={14} /> Resume</Button>}{['running', 'waiting_for_script_review', 'waiting_for_video_review'].includes(row.status) && <Button size="small" disabled={busy} onClick={() => void action(row, 'pause')}><Pause size={14} /> Pause</Button>}{['blocked', 'failed'].includes(row.status) && <Button size="small" variant="primary" onClick={() => void action(row, 'resume')}><RefreshCw size={14} /> Resume</Button>}{row.status === 'legacy' && row.projectSlug && <Button size="small" variant="primary" disabled={busy} onClick={() => void run(`/api/projects/${row.projectSlug}/resume`, `Resuming ${row.projectSlug}`)}><Play size={14} /> Resume</Button>}{row.projectSlug && <Link to={`/projects/${row.projectSlug}`} className="icon-button"><ArrowRight size={16} /></Link>}</div>
      </div>)}</div>}
    </Card>
    <div className="queue-safety"><ShieldCheck size={16} /><span>Paid stages remain governed by the factory budget. The UI never approves scripts, visuals, or renders during autopilot.</span></div>
    {confirm && <Modal title="Remove queue item?" onClose={() => setConfirm(null)} footer={<><Button onClick={() => setConfirm(null)}>Keep it</Button><Button variant="danger" onClick={() => void action(confirm, 'remove')}>Remove</Button></>}><p className="modal-copy">{confirm.idea}</p></Modal>}
  </div>
}

function ProjectsPage() {
  const { data, loading, error, refresh } = useApi<AnyRecord[]>('/api/projects')
  const [filter, setFilter] = useState('All projects'), [search, setSearch] = useState('')
  const list = data || []
  const shown = list.filter((p) => (filter === 'All projects' || p.statusLabel === filter) && (!search || `${p.title} ${p.slug} ${p.domainLabel}`.toLowerCase().includes(search.toLowerCase())))
  return <div className="page-stack"><PageTitle eyebrow="LIBRARY" title="Projects" description="Every managed project, read from the live factory state." action={<Button onClick={refresh}><RefreshCw size={15} /> Refresh</Button>} />
    <Card className="table-panel"><div className="filter-bar"><div className="filter-pills">{['All projects', 'In Progress', 'Script Review', 'Needs Review', 'Completed'].map((x) => <button key={x} className={filter === x ? 'selected' : ''} onClick={() => setFilter(x)}>{x}</button>)}</div><div className="search-box"><Search size={15} /><input placeholder="Search projects" value={search} onChange={(e) => setSearch(e.target.value)} /></div></div>
      {loading && !data ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : shown.length === 0 ? <Empty title="No projects in this view" note="Try a different status filter." /> : <div className="project-grid">{shown.map((p) => <Link className="project-card" key={p.slug} to={`/projects/${p.slug}`}><div className="project-cover">{p.thumbnail ? <img src={p.thumbnail} /> : <div className="cover-placeholder"><Clapperboard size={25} /><span>{p.domainLabel}</span></div>}<StatusBadge status={p.status} label={p.statusLabel} /></div><div className="project-card-body"><div className="project-card-title"><span>{p.domainLabel}</span><span>{p.wordCount ? `${p.wordCount.toLocaleString()} words` : '—'}</span></div><h3>{p.title}</h3><div className="project-card-foot"><small>{p.stage}</small><small>{p.videoAvailable ? formatDuration(p.durationSeconds) : 'In production'} <ArrowRight size={13} /></small></div></div></Link>)}</div>}
    </Card>
  </div>
}

function ReviewCenterPage() {
  const { data, loading, error, refresh } = useApi<AnyRecord[]>('/api/projects')
  const [tab, setTab] = useState('All reviews')
  const list = (data || []).filter((p) => ['waiting_for_script_review', 'waiting_for_video_review'].includes(p.status))
  const shown = list.filter((p) => tab === 'All reviews' || (tab === 'Scripts' ? p.status === 'waiting_for_script_review' : p.status === 'waiting_for_video_review'))
  return <div className="page-stack"><PageTitle eyebrow="HUMAN GATES" title="Review Center" description="Review the work the factory has stopped for you." action={<Button onClick={refresh}><RefreshCw size={15} /> Refresh</Button>} />
    <div className="review-intro"><div className="review-shield"><ShieldCheck size={22} /></div><div><b>Your review controls the next stage</b><p>Autopilot stops at script review, visual review, and render acceptance.</p></div><span>{list.length} waiting</span></div>
    <Card className="table-panel"><div className="filter-pills review-tabs">{['All reviews', 'Scripts', 'Rendered videos'].map((x) => <button key={x} onClick={() => setTab(x)} className={tab === x ? 'selected' : ''}>{x}</button>)}</div>
      {loading && !data ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : shown.length === 0 ? <Empty title="You’re all caught up" note="Projects will appear here when they reach a human review gate." icon={<CheckCircle2 size={22} />} /> : <div className="review-cards">{shown.map((p) => <Link to={`/projects/${p.slug}?tab=${p.status === 'waiting_for_script_review' ? 'script' : 'render'}`} className="review-card" key={p.slug}><IconBox tone={p.status === 'waiting_for_script_review' ? 'amber' : 'green'}>{p.status === 'waiting_for_script_review' ? <FileText size={18} /> : <Video size={18} />}</IconBox><div><span className="eyebrow">{p.status === 'waiting_for_script_review' ? 'SCRIPT REVIEW' : 'VIDEO REVIEW'}</span><b>{p.title}</b><small>{p.domainLabel} <i>·</i> {p.stage} <i>·</i> {p.note}</small></div><Button size="small" variant="primary">Review <ArrowRight size={14} /></Button></Link>)}</div>}
    </Card>
  </div>
}

function ProjectPage() {
  const { slug = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') || 'overview'
  const setTab = (x: string) => setParams(x === 'overview' ? {} : { tab: x })
  const { data, loading, error, refresh } = useApi<AnyRecord>(`/api/projects/${slug}`)
  const toast = useToast()
  const [dialog, setDialog] = useState('')
  const [reviewer, setReviewer] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const tabs: string[][] = [['overview', 'Overview'], ['research', 'Research'], ['script', 'Script'], ['visuals', 'Visuals'], ['render', 'Render'], ['logs', 'Logs'], ...(data?.accepted ? [['publish', 'Publish']] : [])]
  if (loading && !data) return <Loading label="Opening project" />
  if (error) return <ErrorBox message={error} retry={refresh} />
  const p = data || {}
  const doPost = async (path: string, body: AnyRecord, success: string) => {
    setBusy(true)
    try { await postJson(path, body); toast({ type: 'success', title: success }); setDialog(''); setNote(''); refresh() }
    catch (e) { toast({ type: 'error', title: 'Action could not be completed', message: (e as Error).message }) } finally { setBusy(false) }
  }
  const selectedTab = tabs.find(([id]) => id === tab)?.[1] || 'Overview'
  return <div className="page-stack project-workspace">
    <div className="project-breadcrumb"><Link to="/projects">Projects</Link><ChevronRight size={14} /><span>{p.slug}</span></div>
    <div className="project-heading"><div className="project-heading-art"><Clapperboard size={23} /></div><div className="project-heading-copy"><div className="project-kickers"><span>{p.domainLabel}</span><i>·</i><span>{p.slug}</span></div><h1>{p.title}</h1><div className="project-heading-meta"><StatusBadge status={p.status} label={p.statusLabel} /><span><Clock3 size={14} /> {formatDuration(p.durationSeconds || p.estimatedSeconds)}</span><span><Banknote size={14} /> {money(p.cost?.spent)} spent</span></div></div>
      <div className="project-heading-actions">{p.status === 'waiting_for_script_review' && <Button variant="primary" onClick={() => setTab('script')}><BookOpen size={15} /> Review script</Button>}{p.status === 'waiting_for_video_review' && <Button variant="primary" onClick={() => setTab('render')}><CirclePlay size={15} /> Review render</Button>}{p.publish?.eligible && !p.published && <Button variant="primary" onClick={() => setTab('publish')}><Upload size={15} /> Publish to YouTube</Button>}{['running', 'legacy', 'paused', 'blocked', 'failed'].includes(p.status) && <Button variant="primary" disabled={busy} onClick={() => void doPost(`/api/projects/${slug}/resume`, {}, 'Project resume started')}><Play size={15} /> Resume</Button>}</div>
    </div>
    <div className="pipeline-tracker">{(p.progress || []).map((step: AnyRecord, i: number) => <div className={`pipeline-step ${step.state} ${step.waiting ? 'waiting' : ''}`} key={`${step.label}-${i}`}><span className="pipeline-node">{step.state === 'completed' ? <Check size={12} /> : step.current ? <i /> : null}</span><span className="pipeline-label">{step.label}</span>{i < p.progress.length - 1 && <span className="pipeline-line" />}</div>)}</div>
    <div className="project-tabs">{tabs.map(([id, label]) => <button key={id} className={tab === id ? 'active' : ''} onClick={() => setTab(id)}>{label}{id === 'script' && p.status === 'waiting_for_script_review' && <i className="tab-indicator" />}{id === 'render' && p.status === 'waiting_for_video_review' && <i className="tab-indicator" />}</button>)}</div>
    {tab === 'overview' && <ProjectOverview data={p} onTab={setTab} />}
    {tab === 'research' && <ResearchTab data={p} />}
    {tab === 'script' && <ScriptTab data={p} onDialog={setDialog} />}
    {tab === 'visuals' && <VisualsTab slug={slug} accepted={p.accepted} refreshProject={refresh} />}
    {tab === 'render' && <RenderTab slug={slug} project={p} onDialog={setDialog} />}
    {tab === 'logs' && <LogsTab slug={slug} activity={p.activity || []} />}
    {tab === 'publish' && <PublishTab slug={slug} project={p} />}
    {dialog === 'approve-script' && <Modal title="Approve this script?" description="This records your human approval in the existing factory approval system." onClose={() => setDialog('')} footer={<><Button onClick={() => setDialog('')}>Go back</Button><Button variant="primary" disabled={busy} onClick={() => void doPost(`/api/projects/${slug}/approve-script`, { reviewer }, 'Script approved')}><Check size={15} /> I reviewed and approve</Button></>}><div className="approval-checklist"><span><CheckCircle2 size={17} /> Evidence and cited claims reviewed</span><span><CheckCircle2 size={17} /> Script and warnings reviewed</span><label>Reviewer<input value={reviewer} placeholder="Human Operator" title="Leave empty to record the action as Human Operator" onChange={(e) => setReviewer(e.target.value)} /></label></div></Modal>}
    {dialog === 'request-changes' && <Modal title="Request script changes" description="Record specific revision guidance for this project. This does not approve the script." onClose={() => setDialog('')} footer={<><Button onClick={() => setDialog('')}>Cancel</Button><Button variant="primary" disabled={busy || note.trim().length < 4} onClick={() => void doPost(`/api/projects/${slug}/request-script-changes`, { reviewer, note }, 'Change request recorded')}>Save request</Button></>}><div className="form-stack"><label>Reviewer<input value={reviewer} placeholder="Human Operator" title="Leave empty to record the action as Human Operator" onChange={(e) => setReviewer(e.target.value)} /></label><label>What should change?<textarea rows={5} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Describe the change needed and where it applies." /></label><div className="form-hint"><CircleHelp size={15} /> The request is saved with the local UI review record.</div></div></Modal>}
    {dialog === 'accept-render' && <Modal title="Accept this render?" description="Acceptance records your decision in the factory. It does not publish the video." onClose={() => setDialog('')} footer={<><Button onClick={() => setDialog('')}>Keep reviewing</Button><Button variant="primary" disabled={busy} onClick={() => void doPost(`/api/projects/${slug}/accept-render`, { reviewer }, 'Render accepted')}><Check size={15} /> Accept render</Button></>}><div className="accept-summary"><div className="accept-check"><ShieldCheck size={20} /></div><div><b>{p.title}</b><p>{formatDuration(p.durationSeconds)} <i>·</i> QC {p.render?.qcPassed ? 'passed' : 'needs attention'}</p></div></div><label className="form-stack">Reviewer<input value={reviewer} placeholder="Human Operator" title="Leave empty to record the action as Human Operator" onChange={(e) => setReviewer(e.target.value)} /></label></Modal>}
    {dialog === 'reject-render' && <Modal title="Reject render and rerender?" description="The factory archives the current review package and will require a new render." onClose={() => setDialog('')} footer={<><Button onClick={() => setDialog('')}>Cancel</Button><Button variant="danger" disabled={busy || note.trim().length < 4} onClick={() => void doPost(`/api/projects/${slug}/reject-render`, { reviewer, reason: note }, 'Render rejected; the package was archived')}>Reject and rerender</Button></>}><div className="form-stack"><label>Reviewer<input value={reviewer} placeholder="Human Operator" title="Leave empty to record the action as Human Operator" onChange={(e) => setReviewer(e.target.value)} /></label><label>Reason<textarea rows={4} value={note} onChange={(e) => setNote(e.target.value)} placeholder="What needs to change in the next render?" required /></label></div></Modal>}
  </div>
}

function ProjectOverview({ data, onTab }: { data: AnyRecord; onTab: (tab: string) => void }) {
  return <div className="project-tab-grid"><div className="project-main-column"><Card><SectionTitle title="Project overview" note="Live factory state" /><div className="overview-title-grid"><div><span>Title</span><b>{data.title}</b></div><div><span>Domain</span><b>{data.domainLabel}</b></div><div><span>Current stage</span><b>{data.stage}</b></div><div><span>Project status</span><StatusBadge status={data.status} label={data.statusLabel} /></div></div><div className="overview-metrics"><div><span>Word count</span><b>{Number(data.wordCount || 0).toLocaleString()}</b></div><div><span>Estimated runtime</span><b>{formatDuration(data.estimatedSeconds)}</b></div><div><span>Actual runtime</span><b>{formatDuration(data.durationSeconds)}</b></div><div><span>Project spend</span><b>{money(data.cost?.spent)}</b></div></div></Card>
      <Card className="next-action-card"><div className="next-action-mark"><ArrowUpRight size={20} /></div><div><span className="eyebrow">WHAT DO I NEED TO DO NEXT?</span><h2>{data.nextAction}</h2><p>Factory progress follows the existing project state and review gates.</p></div><Button onClick={() => onTab(data.status === 'waiting_for_script_review' ? 'script' : data.status === 'waiting_for_video_review' ? 'render' : 'logs')}>Open next step <ArrowRight size={15} /></Button></Card>
      <Card><SectionTitle title="Warnings and blockers" note={`${(data.review?.blocking || []).length} blockers · ${(data.review?.warnings || []).length} warnings`} />{data.review?.blocking?.length ? <div className="issue-list blocking">{data.review.blocking.map((x: AnyRecord, i: number) => <div key={i}><span>!</span><div><b>{x.where || x.kind || 'Blocking check'}</b><p>{x.message}</p></div></div>)}</div> : <div className="clear-state"><CheckCircle2 size={18} /> No blocking checks are recorded for the current script.</div>}{data.review?.warnings?.length ? <details className="warning-details"><summary>View review warnings <ChevronDown size={15} /></summary><ul>{data.review.warnings.map((x: string, i: number) => <li key={i}>{x}</li>)}</ul></details> : null}</Card></div>
    <div className="project-side-column"><Card className="spend-panel"><SectionTitle title="Project spend" /><div className="spend-amount">{money(data.cost?.spent)}</div><div className="spend-caption">{data.cost?.cap ? `of ${money(data.cost.cap)} project budget` : 'Budget set by the factory'}</div>{data.cost?.cap && <ProgressBar value={data.cost.spent / data.cost.cap * 100} />}{Object.entries(data.cost?.breakdown || {}).map(([k, v]) => <div className="breakdown-row" key={k}><span>{k.replaceAll('_', ' ')}</span><b>{money(Number(v))}</b></div>)}</Card>
      <Card><SectionTitle title="Project details" /><div className="detail-list"><div><span>Project slug</span><code>{data.slug}</code></div><div><span>Created</span><b>{dateLabel(data.topic?.created_at)}</b></div><div><span>Script</span><button onClick={() => onTab('script')}>Open document <ArrowRight size={14} /></button></div><div><span>Visual plan</span><button onClick={() => onTab('visuals')}>Review scenes <ArrowRight size={14} /></button></div><div><span>Render QC</span><b className={data.render?.qcPassed ? 'text-green' : ''}>{data.render?.qcPassed ? 'Passed' : 'Not available'}</b></div></div></Card>
      <Card className="safe-note"><ShieldCheck size={17} /><span>Publishing is disabled in this control center. Accepted videos remain local.</span></Card></div></div>
}

function ResearchTab({ data }: { data: AnyRecord }) {
  return <div className="project-tab-grid research-grid"><Card className="research-report"><SectionTitle title="Research report" note="Existing project evidence and citations" />{data.research?.report ? <pre>{data.research.report}</pre> : <Empty title="No research report yet" note="Research will appear here when the project reaches this stage." icon={<Search size={20} />} />}</Card><Card><SectionTitle title="Evidence status" />{data.research?.evidenceReady ? <div className="clear-state"><CheckCircle2 size={18} /> Evidence coverage is marked ready.</div> : <div className="warning-state"><CircleHelp size={18} /> Evidence coverage still needs attention.</div>}<div className="evidence-stats"><div><span>Verified claims</span><b>{data.research?.matrix?.verified_claims ?? '—'}</b></div><div><span>Coverage ready</span><b>{data.research?.matrix?.ready ? 'Yes' : 'No'}</b></div><div><span>Research questions</span><b>{data.research?.matrix?.rows?.length ?? '—'}</b></div></div><details className="technical-details"><summary>Coverage matrix details</summary><pre>{JSON.stringify(data.research?.matrix || {}, null, 2)}</pre></details></Card></div>
}

function ScriptTab({ data, onDialog }: { data: AnyRecord; onDialog: (x: string) => void }) {
  const script = data.script || {}, waiting = data.status === 'waiting_for_script_review'
  const approved = Boolean(data.topic && data.status !== 'waiting_for_script_review' && data.status !== 'queued')
  return <div className="script-review-layout"><div className="script-doc-column"><Card className="script-toolbar"><div><IconBox tone="blue"><FileText size={18} /></IconBox><div><b>Script document</b><small>{script.wordCount?.toLocaleString?.() || 0} words <i>·</i> about {script.estimatedMinutes || '—'} min</small></div></div><span>{data.review?.evidenceReady ? <><CheckCircle2 size={14} /> Evidence ready</> : <><CircleHelp size={14} /> Evidence review</>}</span></Card>
      <Card className="script-document"><div className="document-topline"><span>{data.domainLabel} <i>·</i> Draft for review</span><span>{script.wordCount?.toLocaleString?.() || 0} words</span></div><h2>{data.title}</h2><div className="document-body">{script.text ? script.text.split(/\n\n+/).map((para: string, i: number) => <p key={i}>{para}</p>) : <Empty title="No script yet" note="The generated script will appear here." />}</div><div className="document-end">END OF SCRIPT <span /></div></Card></div>
    <div className="script-review-side"><Card><SectionTitle title="Review summary" />{waiting ? <div className="review-ready"><span className="review-ready-icon"><Clock3 size={18} /></span><div><b>Your review is needed</b><p>The factory is stopped here until a human makes a decision.</p></div></div> : <div className="clear-state"><CheckCircle2 size={18} /> Script review is complete or not yet available.</div>}<div className="review-metrics"><div><span>Word count</span><b>{Number(script.wordCount || 0).toLocaleString()}</b></div><div><span>Est. runtime</span><b>{formatDuration(data.estimatedSeconds)}</b></div><div><span>Evidence status</span><b>{data.review?.evidenceReady ? 'Ready' : 'Review'}</b></div><div><span>Blocking checks</span><b className={data.review?.blocking?.length ? 'text-amber' : 'text-green'}>{data.review?.blocking?.length || 0}</b></div><div><span>Review warnings</span><b>{data.review?.warnings?.length || 0}</b></div></div>
      {waiting && <div className="review-actions"><Button variant="primary" onClick={() => onDialog('approve-script')}><ThumbsUp size={15} /> Approve Script</Button><Button variant="secondary" onClick={() => onDialog('request-changes')}><ThumbsDown size={15} /> Request Changes</Button></div>}
      <div className="review-side-note"><ShieldCheck size={15} /> Approval uses the factory’s existing script approval check.</div></Card>
      <Card><SectionTitle title="Blocking checks" note={`${data.review?.blocking?.length || 0} blocking`} />{data.review?.blocking?.length ? <div className="compact-issues">{data.review.blocking.map((x: AnyRecord, i: number) => <div key={i}><b>{x.where || x.kind}</b><p>{x.message}</p></div>)}</div> : <div className="clear-state"><CheckCircle2 size={17} /> No blocking script checks.</div>}<details className="technical-details"><summary>Technical details <ChevronDown size={14} /></summary><div className="technical-claims">{(script.sections || []).slice(0, 5).map((s: AnyRecord) => <details key={s.id}><summary>{s.title}</summary>{s.scenes?.map((scene: AnyRecord, i: number) => <p key={i}>{scene.claim_ids?.length ? `Evidence refs: ${scene.claim_ids.join(', ')}` : 'No claim IDs on this scene'}</p>)}</details>)}</div></details></Card>
      {data.changeRequests?.length > 0 && <Card><SectionTitle title="Change requests" />{data.changeRequests.map((x: AnyRecord, i: number) => <div className="change-request" key={i}><small>{x.reviewer} <i>·</i> {dateLabel(x.at)}</small><p>{x.note}</p></div>)}</Card>}
    </div></div>
}

function VisualsTab({ slug, accepted, refreshProject }: { slug: string; accepted: boolean; refreshProject: () => void }) {
  const { data, loading, error, refresh } = useApi<AnyRecord>(`/api/projects/${slug}/visuals`)
  const toast = useToast(), [reviewer, setReviewer] = useState(''), [busy, setBusy] = useState('')
  const decide = async (scene: AnyRecord, action: string) => {
    setBusy(scene.sceneId)
    try { await postJson(`/api/projects/${slug}/visuals/${scene.sceneId}/${action}`, { reviewer }); toast({ type: 'success', title: `Scene ${scene.number} ${action === 'approve' ? 'approved' : 'rejected'}`, message: 'The selected file decision was recorded.' }); await refresh(); refreshProject() }
    catch (e) { toast({ type: 'error', title: 'Visual decision failed', message: (e as Error).message }) } finally { setBusy('') }
  }
  const approvePackage = async () => {
    setBusy('package')
    try { await postJson(`/api/projects/${slug}/approve-visuals`, { reviewer }); toast({ type: 'success', title: 'Visual package approved', message: 'Existing hash and safety checks passed.' }); await refresh(); refreshProject() }
    catch (e) { toast({ type: 'error', title: 'Visual package cannot be approved', message: (e as Error).message }) } finally { setBusy('') }
  }
  const replaceRejected = async () => {
    setBusy('replace')
    try { const job = await postJson(`/api/projects/${slug}/visuals/replace-rejected`); toast({ type: 'info', title: 'Replacement search started', message: `Job ${job.id} will check existing cached assets.` }) }
    catch (e) { toast({ type: 'error', title: 'Could not replace rejected assets', message: (e as Error).message }) } finally { setBusy('') }
  }
  const v = data || {}, counts = v.counts || {}
  return <div className="visual-review-page"><Card className="visual-summary"><div className="visual-summary-left"><IconBox tone="violet"><Layers3 size={18} /></IconBox><div><b>Visual package review</b><small>Each decision is tied to the selected asset’s existing hash.</small></div></div><div className="visual-counts"><span className="count-approved"><CheckCircle2 size={15} /> {counts.approved || 0} approved</span><span className="count-pending"><Clock3 size={15} /> {counts.pending || 0} pending</span><span className="count-rejected"><X size={15} /> {counts.rejected || 0} rejected</span></div>{v.packageApproved && <StatusBadge status="approved" label="Package approved" />}</Card>
    <div className="visual-review-toolbar"><div><b>Scene-by-scene review</b><span>Preview the media that is selected for each scene.</span></div><div className="visual-review-tools"><label>Reviewer<input value={reviewer} placeholder="Human Operator" title="Leave empty to record the action as Human Operator" onChange={(e) => setReviewer(e.target.value)} /></label>{counts.rejected > 0 && <Button disabled={busy !== '' || accepted} onClick={() => void replaceRejected()}>{busy === 'replace' ? <LoaderCircle className="spin" size={15} /> : <RefreshCw size={14} />} Replace rejected</Button>}<Button disabled={!v.allowPackageApproval || busy !== '' || accepted} variant={v.allowPackageApproval ? 'primary' : 'secondary'} onClick={() => void approvePackage()}>{busy === 'package' ? <LoaderCircle className="spin" size={15} /> : <CheckCircle2 size={15} />} Approve Visual Package</Button></div></div>
    {loading && !data ? <Loading label="Loading selected assets" /> : error ? <ErrorBox message={error} retry={refresh} /> : <div className="scene-grid">{(v.scenes || []).map((scene: AnyRecord) => <Card className="scene-card" key={scene.sceneId}><div className="scene-card-head"><div><span className="scene-number">SCENE {String(scene.number).padStart(2, '0')}</span><StatusBadge status={scene.status} /></div><span className={`asset-kind kind-${statusKey(scene.kind)}`}>{scene.kind}</span></div>
      <div className="scene-media">{scene.mediaUrl && scene.mediaType === 'image' ? <img src={scene.mediaUrl} loading="lazy" alt={scene.title} /> : scene.mediaUrl && scene.mediaType === 'video' ? <video src={scene.mediaUrl} controls muted playsInline preload="none" /> : <div className="fallback-visual"><Clapperboard size={22} /><span>Text / motion fallback</span></div>}{scene.duration && <span className="scene-duration">{Number(scene.duration).toFixed(0)}s</span>}</div>
      <div className="scene-card-body"><div className="scene-narration"><small>NARRATION</small><p>{scene.narration || 'No narration assigned to this visual.'}</p></div><div className="scene-goal"><small>VISUAL GOAL</small><p>{scene.visualGoal || '—'}</p></div><div className="selected-asset"><small>SELECTED ASSET</small><b>{scene.title}</b><span>{scene.provider || 'Local'}{scene.creator ? ` · ${scene.creator}` : ''}</span></div>
        {(scene.flags?.length || scene.warnings?.length) ? <div className="asset-warnings">{[...(scene.flags || []), ...(scene.warnings || [])].slice(0, 3).map((x: string, i: number) => <span key={i}><CircleHelp size={13} /> {x}</span>)}</div> : null}
        {scene.source && <a className="source-link" href={scene.source} target="_blank" rel="noreferrer">Source and license details <SquareArrowOutUpRight size={13} /></a>}
      </div>
      {scene.selected && scene.status === 'pending' && !accepted && <div className="scene-actions"><Button size="small" variant="primary" disabled={!!busy} onClick={() => void decide(scene, 'approve')}>{busy === scene.sceneId ? <LoaderCircle className="spin" size={14} /> : <ThumbsUp size={14} />} Approve</Button><Button size="small" variant="danger-quiet" disabled={!!busy} onClick={() => void decide(scene, 'reject')}><ThumbsDown size={14} /> Reject</Button></div>}
    </Card>)}</div>}
    {accepted && <div className="queue-safety"><ShieldCheck size={16} /> This project has been accepted. Visual review is shown as a record and is read-only.</div>}
    {!accepted && !v.allowPackageApproval && !v.packageApproved && <div className="queue-safety"><CircleHelp size={16} /><span>Package approval stays unavailable while any asset is pending or rejected. Approve or replace each selected asset first.</span></div>}
  </div>
}

function RenderTab({ slug, project, onDialog }: { slug: string; project: AnyRecord; onDialog: (x: string) => void }) {
  const { data, loading, error, refresh } = useApi<AnyRecord>(`/api/projects/${slug}/render`)
  const r = data || {}
  return <div className="render-review-grid"><div className="render-player-column"><Card className="render-player-card"><div className="render-player">{r.videoUrl ? <video controls playsInline preload="metadata" poster={r.thumbnail || undefined} src={r.videoUrl} /> : <div className="render-placeholder"><Film size={30} /><span>Rendered video is not available yet.</span></div>}</div><div className="render-player-caption"><div><b>{r.title || project.title}</b><span>{r.renderedAt ? `Rendered ${dateLabel(r.renderedAt)}` : 'Render pending'}</span></div><Link to={`/projects/${slug}`} className="icon-button"><ChevronLeft size={17} /></Link></div></Card>
      {r.warnings?.length > 0 && <Card><SectionTitle title="QC warnings" note={`${r.warnings.length} recorded`} />{r.warnings.map((w: string, i: number) => <div className="warning-row" key={i}><CircleHelp size={15} /><span>{w}</span></div>)}</Card>}</div>
    <div className="render-review-side">{loading && !data ? <Card><Loading /></Card> : error ? <ErrorBox message={error} retry={refresh} /> : <><Card><div className="render-review-heading"><span className="eyebrow">VIDEO REVIEW</span><StatusBadge status={project.accepted ? 'completed' : project.status} label={project.accepted ? 'Accepted' : project.statusLabel} /></div><h2>Review this render</h2><p>Check the full video and quality details before accepting.</p><div className="render-metrics"><div><span>Duration</span><b>{formatDuration(r.durationSeconds)}</b></div><div><span>Resolution</span><b>{r.resolution || '—'}</b></div><div><span>File size</span><b>{r.sizeBytes ? `${(r.sizeBytes / (1024 * 1024)).toFixed(1)} MB` : '—'}</b></div><div><span>Quality check</span><b className={r.qcPassed ? 'text-green' : 'text-amber'}>{r.qcPassed ? 'Passed' : 'Review'}</b></div><div><span>Visual coverage</span><b>{r.visualCoverage != null ? `${Math.round(r.visualCoverage * 100)}%` : '—'}</b></div><div><span>Rendered</span><b>{dateLabel(r.renderedAt)}</b></div></div>
      {!project.accepted && project.status === 'waiting_for_video_review' && <div className="render-review-actions"><Button variant="primary" onClick={() => onDialog('accept-render')}><Check size={15} /> Accept Render</Button><Button variant="danger-quiet" onClick={() => onDialog('reject-render')}><RefreshCw size={15} /> Reject / Rerender</Button></div>}
      {project.accepted && <div className="accepted-note"><CheckCircle2 size={17} /><span>{project.published ? 'Uploaded to YouTube.' : `Accepted by ${project.render?.acceptance?.reviewer || 'a reviewer'} on ${dateLabel(project.render?.acceptance?.accepted_at)}.`}</span>{project.publish?.eligible && !project.published && <Link className="button primary" to={`/projects/${slug}?tab=publish`}><Upload size={14} /> Publish to YouTube</Link>}</div>}
      {project.status !== 'waiting_for_video_review' && !project.accepted && <div className="review-side-note"><CircleHelp size={15} /> Render acceptance becomes available after QC and the existing factory checks pass.</div>}
    </Card><Card className="render-safeguard"><ShieldCheck size={18} /><div><b>{project.publish?.eligible ? 'Ready for a human publishing review' : 'YouTube publishing safeguards'}</b><p>{project.publish?.eligible ? 'Review metadata and confirm the channel before starting the upload.' : project.published ? 'The factory has a completed upload record for this project.' : 'Publishing is available only after acceptance, QC, and the configured profile checks pass.'}</p></div>{project.publish?.eligible && !project.published && <Link className="button secondary" to={`/projects/${slug}?tab=publish`}>Prepare Upload <ArrowRight size={14} /></Link>}</Card></>}</div>
  </div>
}

function LogsTab({ slug, activity }: { slug: string; activity: AnyRecord[] }) {
  const { data: logs, loading, error, refresh } = useApi<AnyRecord[]>(`/api/projects/${slug}/logs`)
  return <div className="logs-layout"><Card><SectionTitle title="Project activity" note="Human readable timeline" />{activity?.length ? <div className="activity-list detailed">{activity.map((x, i) => <div className="activity-row" key={`${x.at}-${i}`}><span className="activity-dot" /><div><b>{x.label}</b>{x.details && <p>{x.details}</p>}<small>{dateLabel(x.at)} <i>·</i> {x.at ? new Date(x.at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : ''}</small></div></div>)}</div> : <Empty title="No project activity yet" />}</Card>
    <Card><SectionTitle title="Technical logs" note="Factory output and diagnostics" action={<Button size="small" onClick={refresh}><RefreshCw size={14} /> Refresh</Button>} />{loading && !logs ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : logs?.length ? logs.map((x) => <details className="log-detail" key={x.name}><summary><TerminalSquare size={14} />{x.name}<ChevronDown size={14} /></summary><pre>{x.text}</pre></details>) : <Empty title="No technical log files" note="Logs will appear here when this project writes them." icon={<TerminalSquare size={20} />} />}</Card></div>
}

function VideosPage() {
  const { data, loading, error, refresh } = useApi<AnyRecord[]>('/api/videos')
  const [layout, setLayout] = useState('grid')
  return <div className="page-stack"><PageTitle eyebrow="LIBRARY" title="Videos" description="Renders and accepted videos from your existing projects." action={<div className="view-toggle"><button className={layout === 'grid' ? 'active' : ''} onClick={() => setLayout('grid')}><Layers3 size={16} /></button><button className={layout === 'list' ? 'active' : ''} onClick={() => setLayout('list')}><ListOrdered size={16} /></button><Button onClick={refresh}><RefreshCw size={15} /> Refresh</Button></div>} />
    {loading && !data ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : !data?.length ? <Card><Empty title="No rendered videos yet" note="Once a project renders, the video appears here for review." icon={<Film size={22} />} /></Card> : layout === 'grid' ? <div className="video-grid">{data.map((v) => <Link key={v.slug} to={`/projects/${v.slug}?tab=render`} className="video-card"><div className="video-card-thumb">{v.thumbnail ? <img src={v.thumbnail} /> : <div><Film size={25} /></div>}<span>{formatDuration(v.durationSeconds)}</span><span className="play-overlay"><Play size={19} fill="currentColor" /></span></div><div className="video-card-content"><div className="video-card-meta"><span>{v.domainLabel}</span><StatusBadge status={v.accepted ? 'completed' : v.status} label={v.videoStatus} /></div><h3>{v.title}</h3><div className="video-card-date"><span>{dateLabel(v.renderedAt)}</span><ArrowRight size={14} /></div></div></Link>)}</div> : <Card className="table-panel"><div className="videos-list">{data.map((v) => <Link key={v.slug} to={`/projects/${v.slug}?tab=render`} className="latest-video-row"><div className="video-thumb">{v.thumbnail ? <img src={v.thumbnail} /> : <Film size={18} />}<span>{formatDuration(v.durationSeconds)}</span></div><div className="latest-video-copy"><b>{v.title}</b><small>{v.domainLabel} <i>·</i> {dateLabel(v.renderedAt)}</small></div><StatusBadge status={v.accepted ? 'completed' : v.status} label={v.videoStatus} /><ChevronRight size={16} /></Link>)}</div></Card>}
    <PublishHistorySection />
  </div>
}

function PublishHistorySection() {
  const { data, loading, error, refresh } = useApi<AnyRecord[]>('/api/publish/history')
  return <Card className="publish-history-card"><SectionTitle title="Publish History" note="Uploads recorded by the factory" action={<Button size="small" onClick={refresh}><RefreshCw size={14} /> Refresh</Button>} />
    {loading && !data ? <Loading label="Loading publish history" /> : error ? <ErrorBox message={error} retry={refresh} /> : !data?.length ? <Empty title="No uploads yet" note="A video appears here after a confirmed upload or a human reconciliation." icon={<History size={20} />} /> : <div className="publish-history-list">{data.map((row) => <div className="publish-history-row" key={`${row.videoId}-${row.uploadedAt}`}><div className="publish-history-mark"><Youtube size={17} /></div><div className="publish-history-main"><b>{row.title}</b><small>{row.slug} <i>·</i> {row.channelTitle || 'Configured channel'}</small></div><div className="publish-history-meta"><StatusBadge status={row.status === 'completed' ? 'completed' : 'paused'} label={row.visibility || row.status} /><span>{dateLabel(row.scheduledAt || row.uploadedAt)}</span></div><div className="publish-history-id"><span>YouTube ID</span><code>{row.videoId}</code></div><a className="icon-button" href={row.watchUrl} target="_blank" rel="noreferrer" aria-label="View on YouTube"><ExternalLink size={15} /></a><details className="publish-history-details"><summary>Metadata</summary><pre>{JSON.stringify(row.metadataUsed || {}, null, 2)}</pre><small>Thumbnail: {row.thumbnailResult || 'Not recorded'}</small></details></div>)}</div>}
  </Card>
}

function ChannelsPage() {
  const { data, loading, error, refresh } = useApi<AnyRecord[]>('/api/channels')
  const channel = data?.[0]
  return <div className="page-stack"><PageTitle eyebrow="PUBLISHING" title="Channels" description="Channel identity comes from the current factory profile." action={<Button onClick={refresh}><RefreshCw size={15} /> Refresh</Button>} />
    <div className="channels-layout">{loading && !data ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : channel ? <Card className="channel-card"><div className="channel-cover"><span className="channel-pattern"><Youtube size={43} /></span><span className="connected-badge"><span className="green-dot" />{channel.status}</span></div><div className="channel-card-body"><div className="channel-avatar"><Youtube size={24} /></div><div className="channel-title-line"><div><h2>{channel.title}</h2><span>{channel.profile} profile</span></div><StatusBadge status={channel.productionReady ? 'completed' : 'paused'} label={channel.productionReady ? 'Production ready' : 'Not production ready'} /></div><div className="channel-info-grid"><div><span>Channel ID</span><code>{channel.id || 'Not configured'}</code></div><div><span>Profile</span><b>{channel.profile}</b></div><div><span>Connection</span><b>{channel.status}</b></div><div><span>Production status</span><b>{channel.productionReady ? 'Ready' : 'Blocked by profile configuration'}</b></div></div><div className="channel-footer"><ShieldCheck size={16} /><span>Publishing is manual and each upload requires explicit final confirmation.</span></div></div></Card> : <Empty title="No channel profile found" note="Connect a channel through the existing publishing configuration." />}</div>
  </div>
}

function AnalyticsPage() {
  const { data, loading, error, refresh } = useApi<AnyRecord>('/api/dashboard')
  if (loading && !data) return <Loading />
  if (error) return <ErrorBox message={error} retry={refresh} />
  const d = data || {}, projects: AnyRecord[] = d.projects || [], complete = projects.filter((x) => x.accepted).length, spend = Number(d.spend || 0)
  const activity = d.recentActivity || []
  return <div className="page-stack"><PageTitle eyebrow="ADVANCED" title="Factory Stats" description="A local view of factory output and AI/API spend. Channel performance is under Analytics." />
    <div className="analytics-stats"><Card className="analytics-stat"><IconBox tone="blue"><Video size={18} /></IconBox><span>Managed projects</span><b>{projects.length}</b><small>Real projects in the factory</small></Card><Card className="analytics-stat"><IconBox tone="green"><CheckCircle2 size={18} /></IconBox><span>Accepted videos</span><b>{complete}</b><small>Human accepted, not necessarily published</small></Card><Card className="analytics-stat"><IconBox tone="amber"><WalletCards size={18} /></IconBox><span>Lifetime spend</span><b>{money(spend)}</b><small>{d.lifetimeCap ? `of ${money(d.lifetimeCap)} configured cap` : 'No lifetime cap configured'}</small></Card><Card className="analytics-stat"><IconBox tone="violet"><Gauge size={18} /></IconBox><span>Spend per accepted video</span><b>{complete ? money(spend / complete) : '—'}</b><small>Lifetime total divided by accepted count</small></Card></div>
    <div className="analytics-grid"><Card><SectionTitle title="Project distribution" note="Current live statuses" />{Object.entries(d.counts || {}).map(([k, v]) => <div className="distribution-row" key={k}><span>{k.replace(/[A-Z]/g, (x) => ` ${x.toLowerCase()}`).replace(/^./, (x) => x.toUpperCase())}</span><b>{String(v)}</b><span className="distribution-bar"><i style={{ width: `${projects.length ? Math.max(5, Number(v) / projects.length * 100) : 0}%` }} /></span></div>)}</Card><Card><SectionTitle title="Recent activity" action={<Link className="text-link" to="/review">Review Center <ArrowRight size={14} /></Link>} />{activity.length ? activity.map((x: AnyRecord, i: number) => <div key={i} className="activity-row"><span className="activity-dot" /><div><b>{x.label}</b><small>{x.title} <i>·</i> {timeAgo(x.at)}</small></div></div>) : <Empty title="No activity yet" />}</Card></div>
  </div>
}

function SettingsPage() {
  const [params, setParams] = useSearchParams()
  const current = params.get('section') || 'general', setCurrent = (x: string) => setParams({ section: x })
  const { data, loading, error, refresh } = useApi<AnyRecord>('/api/settings')
  const nav = [['general', 'General', Settings], ['creator', 'Creator', WandSparkles], ['ai', 'AI', Sparkles], ['visualMedia', 'Visual Media', Film], ['youtube', 'YouTube', Youtube], ['budget', 'Budget', WalletCards], ['advanced', 'Advanced', TerminalSquare]] as const
  const d = data || {}
  return <div className="page-stack"><PageTitle eyebrow="PREFERENCES" title="Settings" description="Current local configuration. Secret values are never sent to the browser." action={<Button onClick={refresh}><RefreshCw size={15} /> Refresh</Button>} />
    <div className="settings-layout"><Card className="settings-nav">{nav.map(([id, label, Icon]) => <button key={id} className={current === id ? 'active' : ''} onClick={() => setCurrent(id)}><Icon size={16} />{label}{current === id && <ChevronRight size={15} />}</button>)}</Card>
      <Card className="settings-content">{loading && !data ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : <>
        {current === 'creator' && <CreatorSettingsSection />}
        {current === 'general' && <><SettingsHeader title="General" description="Local application preferences and installation state." /><SettingRow title="Workspace name" detail="This local creator workspace."><b>YouTubeFactory</b></SettingRow><SettingRow title="Factory root" detail="Current production project directory."><code>{d.general?.root}</code></SettingRow><SettingRow title="Local address" detail="The control center binds to loopback only."><code>http://{d.general?.host}:{d.general?.port}</code></SettingRow><SettingRow title="First-run setup" detail="Setup is voluntary when existing configuration is detected."><Link to="/setup" className="text-link">Open setup wizard <ArrowRight size={14} /></Link></SettingRow></>}
        {current === 'ai' && <><SettingsHeader title="AI configuration" description="Provider and model names from the existing environment configuration." /><SettingRow title="Default provider" detail="Used by factory operations when configured."><b>{d.ai?.provider || 'Not configured'}</b></SettingRow><SettingRow title="Default model"><b>{d.ai?.model || 'Not configured'}</b></SettingRow><SettingRow title="Script provider / model"><b>{d.ai?.scriptProvider || 'Not configured'}{d.ai?.scriptModel ? ` · ${d.ai.scriptModel}` : ''}</b></SettingRow><SettingRow title="Research model"><b>{d.ai?.researchModel || 'Not configured'}</b></SettingRow><SecretRow title="OpenAI API key" value={d.ai?.openAiKey} /><SecretRow title="Anthropic API key" value={d.ai?.anthropicKey} /><SettingRow title="Paid API calls" detail="The UI runs factory jobs with paid permission disabled by default."><StatusBadge status={d.ai?.paidApiEnabled ? 'approved' : 'paused'} label={d.ai?.paidApiEnabled ? 'Enabled in factory config' : 'Disabled'} /></SettingRow><SettingRow title="AI image model" detail="Existing visual policy configuration."><b>{d.ai?.aiImageEnabled ? d.ai?.aiImageModel || 'Enabled' : 'Not enabled'}</b></SettingRow></>}
        {current === 'visualMedia' && <><SettingsHeader title="Visual media" description="Configured providers used by the existing visual pipeline." /><SecretRow title="Pixabay API key" value={d.visualMedia?.pixabayKey} /><SecretRow title="Pexels API key" value={d.visualMedia?.pexelsKey} /><SettingRow title="Configured providers"><div className="tag-list">{(d.visualMedia?.providers || []).map((x: string) => <span key={x}>{x}</span>)}</div></SettingRow><div className="settings-callout"><ShieldCheck size={16} /><span>Visual assets keep their existing per-file human review and safety checks.</span></div></>}
        {current === 'youtube' && <><SettingsHeader title="YouTube" description="Current channel and connection configuration." /><SecretRow title="YouTube Data API key" value={d.youtube?.apiKey} /><SettingRow title="Channel"><b>{d.youtube?.channelTitle || 'Not configured'}</b></SettingRow><SettingRow title="Channel ID"><code>{d.youtube?.channelId || 'Not configured'}</code></SettingRow><SettingRow title="Profile"><b>{d.youtube?.profile}</b></SettingRow><SettingRow title="OAuth token file"><StatusBadge status={d.youtube?.status === 'Connected' ? 'completed' : 'paused'} label={d.youtube?.status} /></SettingRow><SettingRow title="Production status"><StatusBadge status={d.youtube?.productionReady ? 'completed' : 'paused'} label={d.youtube?.productionReady ? 'Production ready' : 'Not production ready'} /></SettingRow><div className="settings-callout"><Youtube size={16} /><span>Uploads require final human confirmation and use the existing factory profile checks.</span></div></>}
        {current === 'budget' && <><SettingsHeader title="Budget" description="Spend totals are read from the factory lifetime ledger." /><div className="budget-settings-hero"><span>LIFETIME SPEND</span><b>{money(d.budget?.lifetimeSpend)}</b><div><span>Configured lifetime cap</span><strong>{d.budget?.lifetimeCap ? money(d.budget.lifetimeCap) : 'No cap configured'}</strong></div>{d.budget?.lifetimeCap > 0 && <ProgressBar value={d.budget.lifetimeSpend / d.budget.lifetimeCap * 100} />}<small>{d.budget?.remaining == null ? 'The factory currently has no configured lifetime spend cap.' : `${money(d.budget.remaining)} remaining`}</small></div><SettingRow title="Per-project budgets" detail="Existing projects retain their own configured caps."><span>Managed by factory</span></SettingRow></>}
        {current === 'advanced' && <><SettingsHeader title="Advanced" description="Factory behavior and local runtime details." /><SettingRow title="Runtime host"><code>127.0.0.1</code></SettingRow><SettingRow title="Research cache"><b>{d.advanced?.researchCacheDays} days</b></SettingRow><SettingRow title="Reasoning effort"><b>{d.advanced?.reasoningEffort}</b></SettingRow><SettingRow title="Paid API permission"><b>{d.advanced?.paidApiEnabled ? 'Enabled in existing config' : 'Disabled in existing config'}</b></SettingRow><div className="settings-callout"><TerminalSquare size={16} /><span>Advanced engine configuration remains in the existing factory environment files.</span></div></>}
      </>}</Card></div>
  </div>
}
function SettingsHeader({ title, description }: { title: string; description: string }) { return <div className="settings-section-head"><h2>{title}</h2><p>{description}</p></div> }
function SettingRow({ title, detail, children }: { title: string; detail?: string; children: ReactNode }) { return <div className="setting-row"><div><b>{title}</b>{detail && <small>{detail}</small>}</div><div className="setting-value">{children}</div></div> }
function SecretRow({ title, value }: { title: string; value?: AnyRecord }) { return <SettingRow title={title} detail="Secret values are not returned to the frontend."><span className={`secret-value ${value?.configured ? 'configured' : ''}`}>{value?.display || 'Not configured'}</span></SettingRow> }

function SetupPage() {
  const { data, loading, error, refresh } = useApi<AnyRecord>('/api/setup')
  const [active, setActive] = useState(0)
  if (loading && !data) return <Loading label="Checking setup" />
  if (error) return <ErrorBox message={error} retry={refresh} />
  const steps = data?.steps || []
  return <div className="page-stack setup-page"><PageTitle eyebrow="FIRST RUN" title="Welcome to YouTubeFactory" description="A quick check of the existing local installation." action={<Link className="button secondary" to="/"><Home size={15} /> Dashboard</Link>} />
    <Card className="setup-card"><div className="setup-progress">{steps.map((s: AnyRecord, i: number) => <button key={s.id} className={`${i === active ? 'active' : ''} ${s.complete ? 'complete' : ''}`} onClick={() => setActive(i)}><span>{s.complete ? <Check size={14} /> : i + 1}</span><small>{s.title}</small></button>)}</div><div className="setup-content"><div className="setup-illustration"><WandSparkles size={28} /></div><span className="eyebrow">STEP {active + 1} OF {steps.length}</span><h2>{steps[active]?.title}</h2><p>{steps[active]?.complete ? 'This step is already configured in the existing factory installation.' : 'This setup item is not fully configured yet. You can continue using the local UI and revisit settings later.'}</p>
      {active === 0 && <div className="setup-detail"><b>Your factory is ready to use</b><span>Existing projects, queue state, and local settings are detected automatically.</span></div>}
      {active === 1 && <div className="setup-detail"><b>AI provider: {data?.settings?.ai?.provider || 'Not configured'}</b><span>Secrets are hidden. API calls remain subject to the current provider and budget settings.</span></div>}
      {active === 2 && <div className="setup-detail"><b>YouTube connection: {data?.settings?.youtube?.status}</b><span>Uploads are manual and require an explicit final confirmation.</span></div>}
      {active === 3 && <div className="setup-detail"><b>{data?.settings?.youtube?.channelTitle || 'No channel configured'}</b><span>{data?.settings?.youtube?.channelId || 'Set a production channel in the factory profile.'}</span></div>}
      {active === 4 && <div className="setup-detail"><b>{data?.settings?.budget?.lifetimeCap ? `${money(data.settings.budget.lifetimeCap)} lifetime cap` : 'No lifetime cap is configured'}</b><span>Current spend: {money(data?.settings?.budget?.lifetimeSpend)}</span></div>}
      {active === 5 && <div className="setup-detail"><b>{data?.complete ? 'Core setup is complete' : 'Review any unfinished setup items'}</b><span>You can inspect and work with existing projects at any time.</span></div>}
      <div className="setup-actions"><Button disabled={active === 0} onClick={() => setActive(Math.max(0, active - 1))}><ChevronLeft size={15} /> Back</Button>{active < steps.length - 1 ? <Button variant="primary" onClick={() => setActive(active + 1)}>Continue <ArrowRight size={15} /></Button> : <Link className="button primary" to="/">Open dashboard <ArrowRight size={15} /></Link>}</div>
      <div className="setup-completion">{steps.filter((x: AnyRecord) => x.complete).length} of {steps.length} setup steps detected</div>
    </div></Card>
  </div>
}

function Toasts({ items, dismiss }: { items: Toast[]; dismiss: (id: number) => void }) {
  return <div className="toast-stack">{items.map((t) => <div className={`toast toast-${t.type}`} key={t.id}><span>{t.type === 'success' ? <CheckCircle2 size={18} /> : t.type === 'error' ? <CircleHelp size={18} /> : <Activity size={18} />}</span><div><b>{t.title}</b>{t.message && <small>{t.message}</small>}</div><button onClick={() => dismiss(t.id)}><X size={15} /></button></div>)}</div>
}

export default function App() {
  const [toasts, setToasts] = useState<Toast[]>([])
  const notify = (toast: Omit<Toast, 'id'>) => {
    const id = Date.now() + Math.round(Math.random() * 1000)
    setToasts((x) => [...x, { ...toast, id }])
    window.setTimeout(() => setToasts((x) => x.filter((t) => t.id !== id)), 6000)
  }
  const dismiss = (id: number) => setToasts((x) => x.filter((t) => t.id !== id))
  return <ToastContext.Provider value={notify}><Routes><Route element={<AppLayout />}>
    {/* Simple Creator Mode (default) */}
    <Route index element={<HomePage />} />
    <Route path="topics" element={<TopicsPage />} />
    <Route path="videos" element={<CreatorVideosPage />} />
    <Route path="videos/:slug" element={<VideoReadyPage />} />
    <Route path="automation" element={<><LearningPanel /><AutomationPage notify={notify} /></>} />
    <Route path="analytics" element={<CreatorAnalyticsPage />} />
    <Route path="analytics/video/:videoId" element={<VideoAnalyticsPage />} />
    <Route path="channels" element={<ChannelsHubPage />} />
    <Route path="channels/setup/:draftId" element={<ChannelSetupWizard />} />
    <Route path="channels/:channelId" element={<ChannelPage />} />
    <Route path="settings" element={<SettingsPage />} />
    {/* Advanced (the existing engineering UI, unchanged) */}
    <Route path="advanced/dashboard" element={<DashboardPage />} />
    <Route path="ideas" element={<IdeasPage />} />
    <Route path="queue" element={<QueuePage />} />
    <Route path="projects" element={<ProjectsPage />} />
    <Route path="projects/:slug" element={<ProjectPage />} />
    <Route path="review" element={<ReviewCenterPage />} />
    <Route path="advanced/videos" element={<VideosPage />} />
    <Route path="advanced/channel-profile" element={<ChannelsPage />} />
    <Route path="advanced/stats" element={<AnalyticsPage />} />
    <Route path="advanced/logs" element={<RawLogsPage />} />
    <Route path="setup" element={<SetupPage />} />
    <Route path="*" element={<HomePage />} />
  </Route></Routes><Toasts items={toasts} dismiss={dismiss} /></ToastContext.Provider>
}
