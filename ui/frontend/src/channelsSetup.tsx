import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import {
  AlertTriangle, ArrowLeft, ArrowRight, BarChart3, CalendarClock, Check, CheckCircle2, ChevronRight, CircleHelp, ExternalLink, Film,
  ImagePlus, Link2, LoaderCircle, Palette, Plus, RefreshCw, Settings2, ShieldCheck, Sparkles, Trash2, Wand2, X, Youtube,
} from 'lucide-react'
import { type AnyRecord, Button, Card, Empty, ErrorBox, Loading, Modal, PageTitle, SectionTitle, dateLabel, getJson, money, useApi, useToast } from './shared'
import { AnalyticsBody, compact } from './creator'

async function send(path: string, method: 'POST' | 'PATCH' | 'DELETE' = 'POST', body: AnyRecord = {}) {
  const res = await fetch(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : data.detail?.message || `Request failed (${res.status})`)
  window.dispatchEvent(new Event('factory-refresh'))
  return data
}
const STATUS_LABEL: Record<string, string> = {
  draft: 'Draft', waiting_for_youtube: 'Waiting for YouTube Creation', authorizing: 'Waiting for Google sign-in', detected: 'Detected',
  connected: 'Connected', configured: 'Configured', ready: 'Ready',
}
const CATEGORIES: [string, string][] = [['27', 'Education'], ['26', 'Howto & Style'], ['28', 'Science & Technology'], ['2', 'Autos & Vehicles'], ['22', 'People & Blogs'], ['24', 'Entertainment'], ['25', 'News & Politics']]
const COUNTRIES: [string, string][] = [['US', 'United States'], ['CA', 'Canada'], ['GB', 'United Kingdom'], ['AU', 'Australia'], ['IE', 'Ireland'], ['NZ', 'New Zealand'], ['NL', 'Netherlands'], ['DE', 'Germany'], ['FR', 'France'], ['IN', 'India']]
const LANGUAGES: [string, string][] = [['en', 'English'], ['es', 'Spanish'], ['fr', 'French'], ['de', 'German'], ['nl', 'Dutch'], ['pt', 'Portuguese']]
const STRATEGIES: [string, string][] = [['MANUAL_QUEUE', 'Manual — my topic list'], ['AUTO_DISCOVERY', 'Discovery — topics the factory finds'], ['MIXED', 'Mixed — my topics first, then discovered']]
const STYLES = ['Troubleshooting', 'How-To', 'Explainers', 'News/Trends', 'Educational']
const CREATE_STEPS = ['Channel Idea', 'Identity', 'Content Strategy', 'Branding', 'Create on YouTube', 'Connect', 'Configure Factory', 'Ready']
const CONNECT_STEPS = ['Connect', 'Configure Factory', 'Ready']

// ---------------------------------------------------------------- Channels hub

export function ChannelsHubPage() {
  const navigate = useNavigate(), toast = useToast()
  const { data: channels, loading, error, refresh } = useApi<AnyRecord[]>('/api/creator/channels')
  const { data: drafts, refresh: refreshDrafts } = useApi<AnyRecord[]>('/api/channel-setup/drafts')
  const [busy, setBusy] = useState(false), [confirmDelete, setConfirmDelete] = useState<AnyRecord | null>(null)
  const start = async (mode: 'create' | 'connect') => {
    setBusy(true)
    try { const d = await send('/api/channel-setup/drafts', 'POST', { mode }); navigate(`/channels/setup/${d.id}`) }
    catch (e) { toast({ type: 'error', title: 'Could not start setup', message: (e as Error).message }) } finally { setBusy(false) }
  }
  const remove = async (d: AnyRecord) => {
    try { const r = await send(`/api/channel-setup/drafts/${d.id}`, 'DELETE'); toast({ type: 'success', title: 'Setup removed', message: r.message }); setConfirmDelete(null); void refreshDrafts() }
    catch (e) { toast({ type: 'error', title: 'Could not remove setup', message: (e as Error).message }) }
  }
  const open = (drafts || []).filter((d) => d.status !== 'ready')
  return <div className="page-stack">
    <PageTitle eyebrow="CHANNELS" title="Your Channels" description="Every YouTube channel this factory makes videos for." action={<div className="page-title-action"><Button disabled={busy} onClick={() => void start('connect')}><Link2 size={15} /> Connect Existing Channel</Button><Button variant="primary" disabled={busy} onClick={() => void start('create')}><Plus size={16} /> Create New Channel</Button></div>} />
    {open.length > 0 && <Card><SectionTitle title="Setups in progress" note="Saved on this computer — resume any time" />
      <div className="draft-rows">{open.map((d) => <div key={d.id} className="draft-row"><div className="draft-icon"><Youtube size={16} /></div><div><b>{d.connected?.title || d.identity?.name || d.idea?.name || (d.mode === 'connect' ? 'Connect existing channel' : 'New channel')}</b><small>{d.mode === 'connect' ? 'Connect existing' : 'Create new'} · {STATUS_LABEL[d.status] || d.status} · started {dateLabel(d.createdAt)}</small></div>
        <Link className="button small primary" to={`/channels/setup/${d.id}`}>Resume <ArrowRight size={13} /></Link>{!['configured', 'ready'].includes(d.status) && <button className="icon-button danger-hover" aria-label="Delete draft" onClick={() => setConfirmDelete(d)}><Trash2 size={15} /></button>}</div>)}</div></Card>}
    {loading && !channels ? <Loading /> : error ? <ErrorBox message={error} retry={refresh} /> : !channels?.length ? <Card><Empty title="No channel connected yet" note="Create a new channel or connect one you already have." icon={<Youtube size={22} />} /></Card> :
      <div className="channel-cards">{channels.map((c) => <ChannelHubCard key={c.channelId} c={c} />)}</div>}
    {confirmDelete && <Modal title="Delete this unfinished setup?" description="This removes only YouTubeFactory’s local setup draft. It never deletes or changes a YouTube channel." onClose={() => setConfirmDelete(null)}
      footer={<><Button onClick={() => setConfirmDelete(null)}>Keep it</Button><Button variant="danger" onClick={() => void remove(confirmDelete)}><Trash2 size={14} /> Delete draft</Button></>}><p className="modal-copy">{confirmDelete.identity?.name || confirmDelete.idea?.name || 'Unnamed setup'}</p></Modal>}
  </div>
}

function ChannelHubCard({ c }: { c: AnyRecord }) {
  return <div className="channel-tile hub">
    <Link to={`/channels/${c.channelId}`} className="ct-head">{c.thumbnail ? <img className="ch-thumb" src={c.thumbnail} alt="" /> : <span className="channel-avatar"><Youtube size={20} /></span>}<div><b>{c.title}</b><small>{c.handle || 'Handle shown after sync'}</small><code>{c.channelId}</code></div><ChevronRight size={16} /></Link>
    <div className="ct-flags"><span className="neutral">{(c.domainLabels || []).join(', ')}</span><span className={c.connected ? 'ok' : 'off'}>{c.connected ? <Check size={12} /> : <X size={12} />} Connected</span><span className={c.publishingReady ? 'ok' : 'off'}>{c.publishingReady ? <Check size={12} /> : <X size={12} />} Publishing {c.publishingReady ? 'ready' : 'blocked'}</span><span className={c.analytics?.authorized ? 'ok' : 'off'}><BarChart3 size={12} /> Analytics {c.analytics?.authorized ? 'connected' : 'not connected'}</span><span className={c.automationOn ? 'ok' : 'off'}><CalendarClock size={12} /> Automation {c.automationOn ? 'on' : 'off'}</span></div>
    <div className="ct-stats"><div><span>Subscribers</span><b>{compact(c.analytics?.subscribers)}</b></div><div><span>Views (28 days)</span><b>{compact(c.analytics?.views28d)}</b></div><div><span>Next scheduled upload</span><b>{c.nextScheduled ? new Date(c.nextScheduled.publishAt).toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '—'}</b></div><div><span>Videos published</span><b>{c.videosPublished ?? 0}</b></div></div>
    <div className="ct-actions"><Link className="button small" to={`/channels/${c.channelId}`}>Open Channel</Link><Link className="button small primary" to={`/?channel=${c.channelId}`}><Wand2 size={13} /> Create Video</Link><Link className="button small" to={`/automation?channel=${c.channelId}`}>Automation</Link><Link className="button small" to={`/analytics?channel=${c.channelId}`}>Analytics</Link><Link className="button small" to={`/channels/${c.channelId}?tab=settings`}><Settings2 size={13} /> Settings</Link></div>
  </div>
}

// ---------------------------------------------------------------- Setup wizard

export function ChannelSetupWizard() {
  const { draftId = '' } = useParams()
  const toast = useToast(), navigate = useNavigate()
  const [d, setD] = useState<AnyRecord | null>(null), [err, setErr] = useState(''), [busy, setBusy] = useState(false)
  const load = async () => { try { setD(await getJson(`/api/channel-setup/drafts/${draftId}`)); setErr('') } catch (e) { setErr((e as Error).message) } }
  useEffect(() => { void load() }, [draftId])
  useEffect(() => { if (d?.detection?.status !== 'authorizing') return; const t = window.setInterval(load, 2000); return () => window.clearInterval(t) }, [d?.detection?.status])
  const steps = d?.mode === 'connect' ? CONNECT_STEPS : CREATE_STEPS
  const offset = d?.mode === 'connect' ? 5 : 0
  const idx = Math.max(0, Math.min(steps.length - 1, (d?.step ?? offset) - offset))
  const key = steps[idx]
  const patch = async (body: AnyRecord) => { const r = await send(`/api/channel-setup/drafts/${draftId}`, 'PATCH', body); setD(r); return r }
  const go = async (to: number, body: AnyRecord = {}) => {
    setBusy(true)
    try { await patch({ ...body, step: to + offset }) } catch (e) { toast({ type: 'error', title: 'Could not save', message: (e as Error).message }) } finally { setBusy(false) }
  }
  if (err) return <ErrorBox message={err} retry={load} />
  if (!d) return <Loading label="Opening setup" />
  return <div className="page-stack setup-wizard">
    <div className="project-breadcrumb"><Link to="/channels">Channels</Link><ChevronRight size={14} /><span>{d.mode === 'connect' ? 'Connect existing channel' : 'Create new channel'}</span></div>
    <div className="wizard-head"><div><span className="eyebrow">{STATUS_LABEL[d.status] || d.status} · saved automatically</span><h1>{d.mode === 'connect' ? 'Connect an Existing Channel' : 'Create a New Channel'}</h1></div>
      <Button onClick={() => navigate('/channels')}><X size={14} /> Close (resume later)</Button></div>
    <div className="wizard-steps">{steps.map((s, i) => <div key={s} className={`ws ${i === idx ? 'current' : i < idx ? 'done' : ''}`}><span>{i < idx ? <Check size={12} /> : i + 1}</span><small>{s}</small></div>)}</div>
    <Card className="wizard-card">
      {key === 'Channel Idea' && <IdeaStep d={d} busy={busy} onNext={(b) => void go(1, b)} onSuggest={setD} />}
      {key === 'Identity' && <IdentityStep d={d} busy={busy} onBack={() => void go(0)} onNext={(b) => void go(2, b)} />}
      {key === 'Content Strategy' && <StrategyStep d={d} busy={busy} onBack={() => void go(1)} onNext={(b) => void go(3, b)} />}
      {key === 'Branding' && <BrandingStep d={d} busy={busy} setD={setD} onBack={() => void go(2)} onNext={(b) => void go(4, b)} />}
      {key === 'Create on YouTube' && <CreateOnYouTubeStep d={d} onBack={() => void go(3)} onCreated={async () => { await go(5); await detect(draftId, setD, toast) }} />}
      {key === 'Connect' && <ConnectStep d={d} setD={setD} onBack={d.mode === 'create' ? () => void go(4) : undefined} onConnected={() => void go(d.mode === 'connect' ? 1 : 6)} />}
      {key === 'Configure Factory' && <ConfigureStep d={d} setD={setD} onDone={() => void go(d.mode === 'connect' ? 2 : 7)} />}
      {key === 'Ready' && <ReadyStep d={d} setD={setD} />}
    </Card>
  </div>
}

async function detect(draftId: string, setD: (d: AnyRecord) => void, toast: ReturnType<typeof useToast>) {
  try { setD(await send(`/api/channel-setup/drafts/${draftId}/detect`)) }
  catch (e) { toast({ type: 'error', title: 'Could not start detection', message: (e as Error).message }) }
}

function StepNav({ onBack, onNext, nextLabel = 'Continue', disabled = false, busy = false }: { onBack?: () => void; onNext?: () => void; nextLabel?: string; disabled?: boolean; busy?: boolean }) {
  return <div className="wizard-nav">{onBack ? <Button onClick={onBack}><ArrowLeft size={14} /> Back</Button> : <span />}{onNext && <Button variant="primary" disabled={disabled || busy} onClick={onNext}>{busy ? <LoaderCircle className="spin" size={14} /> : null}{nextLabel} <ArrowRight size={14} /></Button>}</div>
}

function IdeaStep({ d, busy, onNext, onSuggest }: { d: AnyRecord; busy: boolean; onNext: (b: AnyRecord) => void; onSuggest: (d: AnyRecord) => void }) {
  const [name, setName] = useState(d.idea.name || ''), [niche, setNiche] = useState(d.idea.niche || ''), [desc, setDesc] = useState(d.idea.description || '')
  const toast = useToast()
  const suggest = async () => {
    try {
      const saved = await send(`/api/channel-setup/drafts/${d.id}`, 'PATCH', { idea: { name, niche, description: desc }, identity: { name } })
      onSuggest(saved)
      const s = await send(`/api/channel-setup/drafts/${d.id}/suggest`)
      if (!desc) setDesc(s.description)
      toast({ type: 'info', title: 'Suggestions added', message: `${s.note} Handles: ${s.handles.join(', ')}` })
    } catch (e) { toast({ type: 'error', title: 'Could not suggest', message: (e as Error).message }) }
  }
  return <div className="wizard-body"><h2>What is this channel about?</h2><p className="wizard-lead">Plan the channel here first. Nothing is created on YouTube until you open YouTube yourself in step 5.</p>
    <div className="form-stack"><label>Channel name<input value={name} maxLength={100} placeholder="Fix It Before You Replace It" onChange={(e) => setName(e.target.value)} /></label>
      <label>Channel purpose / niche<input value={niche} maxLength={200} placeholder="Home repair troubleshooting" onChange={(e) => setNiche(e.target.value)} /></label>
      <label>Description <span className="optional">Optional</span><textarea rows={4} value={desc} maxLength={1000} placeholder="Practical troubleshooting videos that help homeowners diagnose problems before replacing expensive parts." onChange={(e) => setDesc(e.target.value)} /></label>
      <div className="suggest-row"><Button disabled={name.trim().length < 3} onClick={() => void suggest()}><Sparkles size={14} /> Suggest handles &amp; description</Button><small>Instant suggestions from your own words. No AI, no cost.</small></div></div>
    <StepNav busy={busy} disabled={name.trim().length < 3 || niche.trim().length < 3} onNext={() => onNext({ idea: { name, niche, description: desc }, identity: d.identity.name ? {} : { name } })} /></div>
}

function IdentityStep({ d, busy, onBack, onNext }: { d: AnyRecord; busy: boolean; onBack: () => void; onNext: (b: AnyRecord) => void }) {
  const i = d.identity
  const [name, setName] = useState(i.name || d.idea.name || ''), [handle, setHandle] = useState(i.handle || ''), [fb, setFb] = useState<string[]>([...(i.fallbackHandles || []), '', ''].slice(0, 2))
  const [country, setCountry] = useState(i.country || 'US'), [language, setLanguage] = useState(i.language || 'en'), [audience, setAudience] = useState(i.audience || 'not_made_for_kids')
  const valid = (h: string) => !h || /^@?[A-Za-z0-9._-]{3,30}$/.test(h)
  return <div className="wizard-body"><h2>Identity</h2>
    <div className="form-grid">
      <label>Channel name<input value={name} maxLength={100} onChange={(e) => setName(e.target.value)} /></label>
      <label>Desired handle<input value={handle} maxLength={31} placeholder="@FixItBeforeYouReplaceIt" onChange={(e) => setHandle(e.target.value)} /><small className={valid(handle) ? 'hint' : 'hint bad'}>{valid(handle) ? 'Status: will be confirmed by YouTube during channel creation.' : '3–30 letters, numbers, periods, underscores or hyphens.'}</small></label>
      {fb.map((h, k) => <label key={k}>Fallback handle {k + 1} <span className="optional">Optional</span><input value={h} maxLength={31} onChange={(e) => setFb(fb.map((x, j) => j === k ? e.target.value : x))} /></label>)}
      <label>Country<select value={country} onChange={(e) => setCountry(e.target.value)}>{COUNTRIES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
      <label>Language<select value={language} onChange={(e) => setLanguage(e.target.value)}>{LANGUAGES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
    </div>
    <fieldset className="audience-choice"><legend>Audience</legend>
      <label className={audience === 'not_made_for_kids' ? 'selected' : ''}><input type="radio" checked={audience === 'not_made_for_kids'} onChange={() => setAudience('not_made_for_kids')} /><div><b>Not specifically made for kids</b><small>Default. Uploads from this channel will be marked “not made for kids”.</small></div></label>
      <label className={audience === 'made_for_kids' ? 'selected' : ''}><input type="radio" checked={audience === 'made_for_kids'} onChange={() => setAudience('made_for_kids')} /><div><b>Made for kids</b><small>Uploads will be marked “made for kids”, which limits comments and some features on YouTube.</small></div></label>
    </fieldset>
    <p className="muted-note"><CircleHelp size={13} /> YouTubeFactory cannot check handle availability. YouTube confirms it when you create the channel.</p>
    <StepNav busy={busy} onBack={onBack} disabled={name.trim().length < 3 || !valid(handle) || !fb.every(valid)} onNext={() => onNext({ identity: { name, handle, fallbackHandles: fb.filter(Boolean), country, language, audience } })} /></div>
}

function StrategyStep({ d, busy, onBack, onNext }: { d: AnyRecord; busy: boolean; onBack: () => void; onNext: (b: AnyRecord) => void }) {
  const s = d.strategy
  const { data: domains } = useApi<AnyRecord[]>('/api/domains')
  const { data: bound } = useApi<AnyRecord[]>('/api/channels')
  const [domain, setDomain] = useState(s.domain || ''), [strategy, setStrategy] = useState(s.topicStrategy || 'MANUAL_QUEUE')
  const [length, setLength] = useState(s.videoLength || '6–10 minutes'), [perWeek, setPerWeek] = useState(String(s.videosPerWeek ?? 2)), [style, setStyle] = useState(s.contentStyle || 'Troubleshooting')
  const boundTo = (id: string) => (bound || []).find((b) => b.profileId === id)
  return <div className="wizard-body"><h2>How should YouTubeFactory treat this channel?</h2><p className="wizard-lead">Saved as a draft. Automation stays off; you can set it up at the end if you want it.</p>
    <div className="form-grid">
      <label>Factory domain / profile<select value={domain} onChange={(e) => setDomain(e.target.value)}><option value="">Choose…</option>{(domains || []).map((p) => { const b = boundTo(p.id); return <option key={p.id} value={p.id} disabled={Boolean(b)}>{p.label}{b ? ` — already publishes to ${b.title}` : ''}</option> })}</select><small className="hint">Only projects from this profile can publish to this channel.</small></label>
      <label>Topic strategy<select value={strategy} onChange={(e) => setStrategy(e.target.value)}>{STRATEGIES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
      <label>Typical video length<select value={length} onChange={(e) => setLength(e.target.value)}>{['3–6 minutes', '6–10 minutes', '10–15 minutes', '15+ minutes'].map((x) => <option key={x}>{x}</option>)}</select></label>
      <label>Videos per week<input type="number" min={0} max={14} value={perWeek} onChange={(e) => setPerWeek(e.target.value)} /></label>
      <label>Primary content style<select value={style} onChange={(e) => setStyle(e.target.value)}>{STYLES.map((x) => <option key={x}>{x}</option>)}</select></label>
    </div>
    <StepNav busy={busy} onBack={onBack} disabled={!domain} onNext={() => onNext({ strategy: { domain, topicStrategy: strategy, videoLength: length, videosPerWeek: Number(perWeek) || 0, contentStyle: style } })} /></div>
}

function readFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => { const r = new FileReader(); r.onload = () => resolve(String(r.result)); r.onerror = () => reject(r.error); r.readAsDataURL(file) })
}

function BrandingStep({ d, busy, setD, onBack, onNext }: { d: AnyRecord; busy: boolean; setD: (d: AnyRecord) => void; onBack: () => void; onNext: (b: AnyRecord) => void }) {
  const b = d.branding, toast = useToast()
  const { data: themes } = useApi<AnyRecord>('/api/creator/themes')
  const [desc, setDesc] = useState(b.description || d.idea.description || ''), [keywords, setKeywords] = useState((b.keywords || []).join(', '))
  const [colors, setColors] = useState<string[]>([...(b.colors || []), '#c9f27a', '#101114', '#86b7ff'].slice(0, 3)), [theme, setTheme] = useState(b.theme || '')
  const [estimate, setEstimate] = useState<AnyRecord | null>(null), [genKind, setGenKind] = useState(''), [genBusy, setGenBusy] = useState(false)
  const upload = async (kind: string, file?: File | null) => {
    if (!file) return
    try { setD(await send(`/api/channel-setup/drafts/${d.id}/branding/upload`, 'POST', { kind, filename: file.name, dataBase64: await readFile(file) })) }
    catch (e) { toast({ type: 'error', title: 'Image not saved', message: (e as Error).message }) }
  }
  const askGenerate = async (kind: string) => { setGenKind(kind); try { setEstimate(await getJson(`/api/channel-setup/drafts/${d.id}/branding/generate/estimate`)) } catch (e) { toast({ type: 'error', title: 'Could not check image generation', message: (e as Error).message }) } }
  const generate = async () => {
    setGenBusy(true)
    try { setD(await send(`/api/channel-setup/drafts/${d.id}/branding/generate`, 'POST', { kind: genKind, confirmCost: true, estimatedCost: estimate?.estimatedCostPerImage })); setEstimate(null); toast({ type: 'success', title: 'Image generated', message: 'Saved locally for this setup.' }) }
    catch (e) { toast({ type: 'error', title: 'Not generated', message: (e as Error).message }) } finally { setGenBusy(false) }
  }
  const img = (kind: 'profile' | 'banner') => { const item = kind === 'profile' ? b.profileImage : b.banner; return item ? <img src={`${item.url}?t=${encodeURIComponent(item.at)}`} alt="" className={`brand-preview ${kind}`} /> : <div className={`brand-preview empty ${kind}`}><ImagePlus size={18} /></div> }
  return <div className="wizard-body"><h2>Branding <span className="optional">Optional</span></h2><p className="wizard-lead">Plan your branding now. Everything stays on this computer until the channel exists; you apply it in YouTube Studio.</p>
    <div className="form-grid">
      <label className="span-2">Channel description<textarea rows={3} value={desc} maxLength={1000} onChange={(e) => setDesc(e.target.value)} /></label>
      <label className="span-2">Channel keywords<input value={keywords} placeholder="home repair, troubleshooting, diy" onChange={(e) => setKeywords(e.target.value)} /></label>
      <label>Brand colors<div className="color-row">{colors.map((c, k) => <input key={k} type="color" value={c} onChange={(e) => setColors(colors.map((x, j) => j === k ? e.target.value : x))} />)}</div></label>
      <label>Video visual theme<select value={theme} onChange={(e) => setTheme(e.target.value)}><option value="">Keep the profile’s theme</option>{(themes?.themes || []).map((t: string) => <option key={t} value={t}>{t.replace(/_/g, ' ')}</option>)}</select></label>
    </div>
    <div className="brand-images">{(['profile', 'banner'] as const).map((kind) => <div key={kind} className="brand-image"><span>{kind === 'profile' ? 'Profile image' : 'Banner'}</span>{img(kind)}
      <div className="brand-image-actions"><label className="button small"><ImagePlus size={13} /> Upload<input type="file" accept="image/png,image/jpeg" hidden onChange={(e) => void upload(kind, e.target.files?.[0])} /></label><Button size="small" onClick={() => void askGenerate(kind)}><Wand2 size={13} /> Generate…</Button></div></div>)}</div>
    <StepNav busy={busy} onBack={onBack} onNext={() => onNext({ branding: { description: desc, keywords: keywords.split(',').map((k: string) => k.trim()).filter(Boolean), colors, theme } })} />
    {estimate && <Modal title={`Generate a ${genKind === 'profile' ? 'profile image' : 'banner'}?`} description="This uses the factory’s AI image provider and is charged to your lifetime AI budget." onClose={() => setEstimate(null)}
      footer={<><Button onClick={() => setEstimate(null)}>Cancel</Button>{estimate.available && <Button variant="primary" disabled={genBusy} onClick={() => void generate()}>{genBusy ? <LoaderCircle className="spin" size={14} /> : <Wand2 size={14} />} Generate for about {money(estimate.estimatedCostPerImage)}</Button>}</>}>
      {estimate.available ? <p className="modal-copy">Estimated cost: <b>{money(estimate.estimatedCostPerImage)}</b> (a reservation checked against your budget caps). The image stays local.</p> : <div className="cr-warning"><AlertTriangle size={15} /><div><b>AI image generation is not available</b><p>{estimate.reason}</p></div></div>}
    </Modal>}
  </div>
}

function CreateOnYouTubeStep({ d, onBack, onCreated }: { d: AnyRecord; onBack: () => void; onCreated: () => void }) {
  const toast = useToast()
  const [opened, setOpened] = useState(Boolean(d.handoffAt))
  const open = async () => {
    try { const r = await send(`/api/channel-setup/drafts/${d.id}/youtube-handoff`); window.open(r.url, '_blank', 'noopener,noreferrer'); setOpened(true) }
    catch (e) { toast({ type: 'error', title: 'Could not open YouTube', message: (e as Error).message }) }
  }
  return <div className="wizard-body"><h2>Create the channel on YouTube</h2>
    <div className="handoff-note"><Youtube size={20} /><p>YouTube requires channel creation to be completed on YouTube. We'll open the official creation page, then automatically detect and configure the new channel when you return.</p></div>
    <div className="plan-summary"><div><span>Channel name</span><b>{d.identity.name || d.idea.name}</b></div><div><span>Desired handle</span><b>{d.identity.handle || '—'}</b><small>Will be confirmed by YouTube.</small></div>{d.identity.fallbackHandles?.length ? <div><span>Fallbacks</span><b>{d.identity.fallbackHandles.join(', ')}</b></div> : null}<div><span>Audience</span><b>{d.identity.audience === 'made_for_kids' ? 'Made for kids' : 'Not specifically made for kids'}</b></div></div>
    <ol className="handoff-steps"><li>Sign into the Google account you want to manage the channel.</li><li>Choose <b>Create a new channel</b>.</li><li>Enter the channel name and handle.</li><li>Complete any verification YouTube requests.</li><li>Return to YouTubeFactory.</li></ol>
    <p className="muted-note"><CircleHelp size={13} /> A channel created with a business or other name may use a Brand Account, so it can have a different name from your Google Account. Either way works.</p>
    <div className="handoff-actions"><Button variant="primary" onClick={() => void open()}><ExternalLink size={15} /> OPEN YOUTUBE CHANNEL CREATION</Button><Button variant={opened ? 'primary' : 'secondary'} onClick={onCreated}><Check size={15} /> I CREATED THE CHANNEL — DETECT IT</Button></div>
    <p className="muted-note"><ShieldCheck size={13} /> YouTubeFactory never asks for your Google password. Sign-in happens on Google’s own pages.</p>
    <StepNav onBack={onBack} /></div>
}

function ConnectStep({ d, setD, onBack, onConnected }: { d: AnyRecord; setD: (d: AnyRecord) => void; onBack?: () => void; onConnected: () => void }) {
  const toast = useToast()
  const det = d.detection || {}
  const [choice, setChoice] = useState(det.candidates?.length === 1 ? det.candidates[0].id : ''), [busy, setBusy] = useState(false)
  useEffect(() => { if (det.candidates?.length === 1) setChoice(det.candidates[0].id) }, [det.candidates?.length])
  const connect = async () => {
    setBusy(true)
    try { setD(await send(`/api/channel-setup/drafts/${d.id}/connect`, 'POST', { channelId: choice })); toast({ type: 'success', title: 'Channel connected', message: 'Its authorization is stored separately from your other channels.' }); onConnected() }
    catch (e) { toast({ type: 'error', title: 'Could not connect', message: (e as Error).message }) } finally { setBusy(false) }
  }
  if (d.connected) return <div className="wizard-body"><h2>Channel connected</h2><ChannelChip c={d.connected} /><StepNav onNext={onConnected} /></div>
  return <div className="wizard-body"><h2>{d.mode === 'connect' ? 'Connect your channel' : 'Detect your new channel'}</h2>
    <p className="wizard-lead">A Google window opens in your browser. Sign in, and when Google asks which account or channel to use, pick the {d.mode === 'connect' ? 'channel you want to connect' : 'channel you just created'}. YouTubeFactory then asks YouTube which channels that sign-in manages.</p>
    {det.status === 'authorizing' && <div className="detect-wait"><LoaderCircle className="spin" size={18} /><div><b>Waiting for Google sign-in…</b><small>{det.message}</small></div></div>}
    {det.status === 'failed' && <div className="cr-warning"><AlertTriangle size={15} /><div><b>Detection did not finish</b><p>{det.message}</p></div></div>}
    {det.status === 'none' && <div className="cr-warning"><CircleHelp size={15} /><div><b>No new channel found</b><p>{det.message} {det.known?.length ? `(Already connected: ${det.known.map((k: AnyRecord) => k.title).join(', ')}.)` : ''} Try again and choose the other account or channel in Google’s chooser.</p></div></div>}
    {det.status === 'found' && <><div className="found-banner"><CheckCircle2 size={18} /> {det.candidates.length === 1 ? 'NEW CHANNEL FOUND' : `${det.candidates.length} NEW CHANNELS FOUND — choose one`}</div>
      <div className="candidate-list">{det.candidates.map((c: AnyRecord) => <label key={c.id} className={`candidate ${choice === c.id ? 'selected' : ''}`}><input type="radio" name="cand" checked={choice === c.id} onChange={() => setChoice(c.id)} /><ChannelChip c={c} /></label>)}</div>
      <p className="muted-note"><ShieldCheck size={13} /> The Channel ID comes from YouTube’s API, never from a name or URL.</p></>}
    <div className="handoff-actions">{det.status !== 'authorizing' && <Button onClick={() => void detect(d.id, setD, toast)}>{det.status === 'found' ? <RefreshCw size={14} /> : <Youtube size={14} />} {det.status === 'idle' || !det.status ? (d.mode === 'connect' ? 'Sign in with Google' : 'Detect my new channel') : 'Detect again'}</Button>}
      {det.status === 'found' && <Button variant="primary" disabled={!choice || busy} onClick={() => void connect()}>{busy ? <LoaderCircle className="spin" size={14} /> : <Link2 size={14} />} CONNECT THIS CHANNEL</Button>}</div>
    <StepNav onBack={onBack} /></div>
}

function ChannelChip({ c }: { c: AnyRecord }) {
  return <div className="channel-chip">{c.thumbnail ? <img src={c.thumbnail} alt="" /> : <span className="channel-avatar"><Youtube size={16} /></span>}<div><b>{c.title}</b><small>{c.handle || 'No handle yet'}</small><code>{c.channelId || c.id}</code></div></div>
}

function ConfigureStep({ d, setD, onDone }: { d: AnyRecord; setD: (d: AnyRecord) => void; onDone: () => void }) {
  const toast = useToast()
  const { data: domains } = useApi<AnyRecord[]>('/api/domains')
  const { data: bound } = useApi<AnyRecord[]>('/api/channels')
  const [domain, setDomain] = useState(d.config?.domain || d.strategy?.domain || ''), [category, setCategory] = useState(d.config?.categoryId || '27')
  const [visibility, setVisibility] = useState(d.config?.visibility || 'private'), [branding, setBranding] = useState(true), [busy, setBusy] = useState(false)
  const boundTo = (id: string) => (bound || []).find((b) => b.profileId === id && b.id !== d.connected?.channelId)
  const save = async () => {
    setBusy(true)
    try { setD(await send(`/api/channel-setup/drafts/${d.id}/configure`, 'POST', { domain, categoryId: category, visibility, applyBranding: branding })); toast({ type: 'success', title: 'Publishing profile created', message: 'Only projects from this profile can publish to this channel.' }); onDone() }
    catch (e) { toast({ type: 'error', title: 'Could not configure', message: (e as Error).message }) } finally { setBusy(false) }
  }
  if (!d.connected) return <div className="wizard-body"><Empty title="Connect the channel first" /></div>
  return <div className="wizard-body"><h2>Configure the factory for this channel</h2><ChannelChip c={d.connected} />
    <div className="form-grid">
      <label>Domain / profile<select value={domain} onChange={(e) => setDomain(e.target.value)}><option value="">Choose…</option>{(domains || []).map((p) => { const b = boundTo(p.id); return <option key={p.id} value={p.id} disabled={Boolean(b)}>{p.label}{b ? ` — publishes to ${b.title}` : ''}</option> })}</select><small className="hint">This channel only receives videos from this profile.</small></label>
      <label>Publishing category<select value={category} onChange={(e) => setCategory(e.target.value)}>{CATEGORIES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
      <label>Default visibility<select value={visibility} onChange={(e) => setVisibility(e.target.value)}><option value="private">Private</option><option value="unlisted">Unlisted</option><option value="public">Public</option></select></label>
      <label>Automation<input value="Off (set up later if you want it)" readOnly /></label>
    </div>
    <label className="check-line"><input type="checkbox" checked={branding} onChange={(e) => setBranding(e.target.checked)} /> Use “{d.connected.title}” as the channel name in this profile’s video branding{d.branding?.theme ? ` and the ${d.branding.theme.replace(/_/g, ' ')} theme` : ''}.</label>
    <p className="muted-note"><ShieldCheck size={13} /> Saving backs up the profile first, and is undone automatically if the profile fails validation. Projects from other profiles can never publish here.</p>
    <StepNav busy={busy} disabled={!domain} nextLabel="Create publishing profile" onNext={() => void save()} /></div>
}

function ReadyStep({ d, setD }: { d: AnyRecord; setD: (d: AnyRecord) => void }) {
  const toast = useToast(), navigate = useNavigate()
  const id = d.connected?.channelId
  const { data: st, refresh } = useApi<AnyRecord>(id ? `/api/analytics/status?channel=${id}` : '')
  useEffect(() => { if (d.status === 'configured') void send(`/api/channel-setup/drafts/${d.id}/finish`, 'POST', { analyticsChoice: 'later' }).then(setD).catch(() => undefined) }, [d.status])
  useEffect(() => { if (st?.connect?.status !== 'waiting_for_browser') return; const t = window.setInterval(refresh, 2500); return () => window.clearInterval(t) }, [st?.connect?.status])
  const connectAnalytics = async () => { try { await send('/api/analytics/connect', 'POST', { channelId: id }); void refresh() } catch (e) { toast({ type: 'error', title: 'Could not connect analytics', message: (e as Error).message }) } }
  return <div className="wizard-body"><div className="ready-hero"><CheckCircle2 size={30} /><div><h2>{d.connected?.title} is ready</h2><p>Publishing profile: <b>{d.config?.domain?.replace(/_/g, ' ')}</b> · default visibility <b>{d.config?.visibility}</b> · automation <b>off</b></p></div></div>
    <div className="ready-grid">
      <div className="ready-box"><BarChart3 size={18} /><b>Analytics</b>{st?.auth?.analyticsAuthorized ? <p className="text-green">Connected for this channel.</p> : st?.connect?.status === 'waiting_for_browser' ? <p><LoaderCircle className="spin" size={13} /> Finish in the Google window…</p> : <><p>Connect this channel’s own read-only analytics. Other channels’ statistics are never mixed in.</p>{st?.connect?.status === 'failed' && <p className="text-red">{st.connect.message}</p>}<Button size="small" onClick={() => void connectAnalytics()}>Connect Now</Button></>}</div>
      <div className="ready-box"><CalendarClock size={18} /><b>Automation (optional)</b><p>Schedule regular videos for this channel. It stays off until you enable it.</p><Button size="small" onClick={() => navigate(`/automation?channel=${id}`)}>SET UP AUTOMATION</Button></div>
      <div className="ready-box"><Wand2 size={18} /><b>First video</b><p>Pick a topic and generate a video for this channel.</p><Button size="small" variant="primary" onClick={() => navigate(`/?channel=${id}`)}>Create Video</Button></div>
      <div className="ready-box"><Palette size={18} /><b>Branding</b><p>Profile picture, banner, description and keywords are applied in YouTube Studio.</p><a className="button small" href={d.handoff?.studioUrl} target="_blank" rel="noreferrer"><ExternalLink size={13} /> OPEN YOUTUBE STUDIO</a></div>
    </div>
    <div className="wizard-nav"><span /><Link className="button primary" to={`/channels/${id}`}>Open channel page <ArrowRight size={14} /></Link></div></div>
}

// ---------------------------------------------------------------- Channel page

export function ChannelPage() {
  const { channelId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') || 'overview'
  const toast = useToast()
  const { data: c, loading, error, refresh } = useApi<AnyRecord>(`/api/creator/channels/${channelId}`)
  const { data: topics } = useApi<AnyRecord[]>('/api/creator/topics')
  const myTopics = useMemo(() => (topics || []).filter((t) => (c?.domains || []).includes(t.domain)), [topics, c])
  if (loading && !c) return <Loading />
  if (error || !c) return <ErrorBox message={error || 'Channel not found'} retry={refresh} />
  const allVideos: AnyRecord[] = Object.values(c.videos || {}).flat() as AnyRecord[]
  const setVisibility = async (v: string) => { try { await send(`/api/channel-setup/channels/${channelId}/settings`, 'POST', { visibility: v }); toast({ type: 'success', title: 'Default visibility saved' }); void refresh() } catch (e) { toast({ type: 'error', title: 'Not saved', message: (e as Error).message }) } }
  return <div className="page-stack"><div className="project-breadcrumb"><Link to="/channels">Channels</Link><ChevronRight size={14} /><span>{c.title}</span></div>
    <div className="channel-hero">{c.thumbnail ? <img className="ch-thumb big" src={c.thumbnail} alt="" /> : <span className="channel-avatar big"><Youtube size={26} /></span>}<div><h1>{c.title}</h1><small>{c.handle || ''}</small><code>{c.channelId}</code></div>
      <div className="hero-actions"><Link className="button primary" to={`/?channel=${c.channelId}`}><Wand2 size={15} /> CREATE VIDEO</Link><a className="button" href={c.youtubeUrl} target="_blank" rel="noreferrer"><ExternalLink size={15} /> OPEN ON YOUTUBE</a></div></div>
    <div className="cr-tabs">{[['overview', 'Overview'], ['videos', 'Videos'], ['topics', 'Topics'], ['automation', 'Automation'], ['analytics', 'Analytics'], ['settings', 'Settings']].map(([id, l]) => <button key={id} className={tab === id ? 'active' : ''} onClick={() => setParams({ tab: id })}>{l}</button>)}</div>
    {tab === 'overview' && <div className="kpi-row channel-kpis"><div className="kpi"><span>Subscribers</span><b>{compact(c.analytics?.subscribers)}</b></div><div className="kpi"><span>Views — 28 days</span><b>{compact(c.analytics?.views28d)}</b></div><div className="kpi"><span>Watch time — 28 days</span><b>{c.analytics?.watchHours28d == null ? '—' : `${Number(c.analytics.watchHours28d).toFixed(1)} h`}</b></div><div className="kpi"><span>Videos published</span><b>{c.videosPublished ?? 0}</b></div><div className="kpi"><span>Next scheduled upload</span><b className="kpi-small">{c.nextScheduled ? new Date(c.nextScheduled.publishAt).toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '—'}</b></div><div className="kpi"><span>Automation</span><b className="kpi-small">{c.automationOn ? 'On' : 'Off'}</b></div>
      {!c.analytics?.authorized && <p className="muted-note span-all">Subscribers, views and watch time appear after you connect analytics for this channel (Analytics tab).</p>}</div>}
    {tab === 'videos' && (allVideos.length ? <div className="video-tiles">{allVideos.map((v) => <Link key={v.slug} className="video-tile" to={`/videos/${v.slug}`}><div className="vc-body"><b>{v.title}</b><small>{v.statusLabel}</small></div></Link>)}</div> : <Card><Empty title="No videos for this channel yet" icon={<Film size={20} />} /></Card>)}
    {tab === 'topics' && <Card><SectionTitle title="Topics for this channel" note={(c.domainLabels || []).join(', ')} />{myTopics.length ? <div className="topic-grid">{myTopics.map((t) => <Link key={t.id} to={`/?topic=${encodeURIComponent(t.id)}&channel=${c.channelId}`} className="topic-card"><div className="topic-card-top"><span className="topic-domain">{t.domainLabel}</span><span className="topic-status">{t.statusLabel}</span></div><b>{t.title}</b><div className="topic-card-foot"><span>{t.sourceLabel}</span></div></Link>)}</div> : <Empty title="No topics for this profile yet" note="Create a topic from Home or Topics." />}</Card>}
    {tab === 'automation' && <Card><SectionTitle title="Automation for this channel" action={<Link className="text-link" to={`/automation?channel=${c.channelId}`}>Set up / manage <ArrowRight size={13} /></Link>} />{c.automationProfiles?.length ? c.automationProfiles.map((p: AnyRecord) => <div className="auto-row" key={p.id}><CalendarClock size={16} /><div><b>{p.name}</b><small>{p.enabled ? (p.paused ? 'Paused' : 'On') : 'Off'} · {p.statusReason}</small></div></div>) : <Empty title="No automation for this channel" note="Automation is optional and starts disabled." />}</Card>}
    {tab === 'analytics' && <AnalyticsBody channelId={c.channelId} />}
    {tab === 'settings' && <div className="settings-split">
      <Card><SectionTitle title="From YouTube" note="Read-only — change these on YouTube" /><div className="ready-facts"><div><span>Channel name</span><b>{c.title}</b></div><div><span>Handle</span><b>{c.handle || '—'}</b></div><div><span>Channel ID</span><code>{c.channelId}</code></div><div><span>Subscribers</span><b>{compact(c.analytics?.subscribers)}</b></div></div>
        <a className="button small" href={c.studioUrl} target="_blank" rel="noreferrer"><ExternalLink size={13} /> OPEN YOUTUBE STUDIO</a></Card>
      <Card><SectionTitle title="YouTubeFactory settings" note="Local to this computer" /><div className="ready-facts"><div><span>Domain</span><b>{(c.domainLabels || []).join(', ')}</b></div><div><span>Publishing profile</span><b>{(c.domains || []).join(', ')}</b></div><div><span>OAuth connection</span><b>{c.connected ? `Connected (${c.credentialsProfile})` : 'Needs authorization'}</b></div><div><span>Analytics connection</span><b>{c.analytics?.authorized ? 'Connected' : 'Not connected'}</b></div><div><span>Publishing</span><b>{c.publishingReady ? 'Ready' : `Blocked: ${(c.publishBlockers || []).join('; ')}`}</b></div><div><span>Automation</span><b>{c.automationOn ? 'On' : 'Off'}</b></div></div>
        <label className="inline-setting">Default visibility<select value={c.defaultVisibility || 'private'} onChange={(e) => void setVisibility(e.target.value)}><option value="private">Private</option><option value="unlisted">Unlisted</option><option value="public">Public</option></select></label>
        <p className="muted-note"><ShieldCheck size={13} /> Tokens are stored on this computer and never shown in the app.</p></Card></div>}
  </div>
}
