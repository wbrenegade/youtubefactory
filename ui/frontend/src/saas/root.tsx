import { createContext, useContext, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { Link, Route, Routes, useNavigate, useSearchParams } from 'react-router-dom'
import { BookCheck, Check, Image as ImageIcon, LoaderCircle, Mic, ShieldCheck } from 'lucide-react'
import { api, type AnyRecord } from './api'
import { CustomerApp } from './app'

const ConfigCtx = createContext<AnyRecord | null>(null)
export const useConfig = () => useContext(ConfigCtx)

export function EnvBanner() {
  const cfg = useConfig()
  if (!cfg) return null
  const b = cfg.banner || {}
  if (b.isProduction) return null   // the environment banner is for staging/local only
  return <div className="env-banner" role="status"><b>{b.environment}</b><span>Stripe: {b.stripe}</span><span>YouTube: {b.youtube}</span><span>Signup: {b.signup}</span>
    {cfg.maintenance?.enabled && <span className="env-maint">MAINTENANCE: {cfg.maintenance.message || 'new videos paused'}</span>}</div>
}

const REF_KEY = 'ff_ref'
export function savedReferral(): string { try { return localStorage.getItem(REF_KEY) || '' } catch { return '' } }

export function SaasRoot() {
  const [cfg, setCfg] = useState<AnyRecord | null>(null)
  useEffect(() => { const ref = new URLSearchParams(window.location.search).get('ref'); if (ref && /^[A-Za-z0-9]{4,16}$/.test(ref)) { try { localStorage.setItem(REF_KEY, ref.toUpperCase()) } catch { /* private mode */ } } }, [])
  useEffect(() => { api('/api/public/config').then(setCfg).catch(() => setCfg({ banner: { environment: 'UNKNOWN', stripe: '?', youtube: '?' }, plans: [] })) }, [])
  return <ConfigCtx.Provider value={cfg}><EnvBanner />
    <Routes>
      <Route path="/" element={<Landing />} />
      <Route path="/pricing" element={<Landing focus="plans" />} />
      <Route path="/login" element={<AuthPage mode="login" />} />
      <Route path="/signup" element={<AuthPage mode="signup" />} />
      <Route path="/verify-email" element={<VerifyEmail />} />
      <Route path="/reset-password" element={<ResetPassword />} />
      <Route path="/privacy" element={<Legal kind="privacy" />} />
      <Route path="/terms" element={<Legal kind="terms" />} />
      <Route path="/data-deletion" element={<Legal kind="data-deletion" />} />
      <Route path="/contact" element={<Legal kind="contact" />} />
      <Route path="/app/*" element={<CustomerApp />} />
      <Route path="*" element={<Landing />} />
    </Routes></ConfigCtx.Provider>
}

function PublicNav() {
  const cfg = useConfig()
  const selling = (cfg?.plans || []).some((p: AnyRecord) => p.purchasable && p.checkoutAvailable)
  return <header className="pub-nav"><Brand />
    <nav aria-label="Main"><a href="/#how">How it works</a><a href="/#features">Features</a>{selling && <Link to="/pricing">Pricing</Link>}<a href="/#faq">FAQ</a>
      <Link className="keep" to="/login">Log in</Link><Link className="button primary small" to="/signup">Start free</Link></nav></header>
}

export function Brand({ to = '/' }: { to?: string }) {
  return <Link to={to} className="brand" aria-label="FaceFree home"><img className="brand-logo" src="/assets/brand/icon-128.png" alt="" /><span className="brand-name">Face<span>Free</span></span></Link>
}

function PublicFooter() {
  const draft = !legalReady(useConfig()) ? ' (draft)' : ''
  return <footer className="pub-footer"><Brand /><Link to="/privacy">Privacy{draft}</Link><Link to="/terms">Terms{draft}</Link><Link to="/data-deletion">Data deletion</Link><Link to="/contact">Contact</Link><span>© {new Date().getFullYear()} FaceFree</span></footer>
}

function PublicPage({ children }: { children: ReactNode }) {
  return <div className="pub"><PublicNav /><main className="pub-main">{children}</main><PublicFooter /></div>
}

export function PlanCards({ onChoose, current, currentInterval = 'month' }: { onChoose?: (key: string, interval: 'month' | 'year') => void; current?: string; currentInterval?: string }) {
  const cfg = useConfig()
  const plans = (cfg?.plans || []).filter((p: AnyRecord) => p.purchasable)
  const featured = plans.length >= 3 ? plans[Math.floor(plans.length / 2)].key : ''
  const annualOffered = plans.some((p: AnyRecord) => p.annualCheckoutAvailable)
  const [interval, setInterval] = useState<'month' | 'year'>(currentInterval === 'year' ? 'year' : 'month')
  const yearly = annualOffered && interval === 'year'
  return <div className="form-stack">{annualOffered && <div className="interval-switch" role="group" aria-label="Billing period">
      <button className={`chip ${!yearly ? 'on' : ''}`} aria-pressed={!yearly} onClick={() => setInterval('month')}>Monthly</button>
      <button className={`chip ${yearly ? 'on' : ''}`} aria-pressed={yearly} onClick={() => setInterval('year')}>Yearly <span className="tag">2 months free</span></button></div>}
    <div className="plan-grid">{plans.map((p: AnyRecord) => {
    const isFeatured = !current && p.key === featured
    const isCurrent = current === p.key && (currentInterval === 'year') === yearly
    const available = yearly ? p.annualCheckoutAvailable : p.checkoutAvailable
    return <div key={p.key} className={`plan-card ${isCurrent ? 'current' : ''} ${isFeatured ? 'featured' : ''}`}>
      {isCurrent ? <span className="plan-badge">Your plan</span> : isFeatured && <span className="plan-badge">Most popular</span>}
      <div><div className="plan-name">{p.name}</div><div className="plan-price">{yearly && p.annualDisplayPrice ? p.annualDisplayPrice : p.displayPrice}</div></div><p>{p.tagline}</p>
      <ul><li><Check size={15} /> {p.limits.videos_per_month} videos a month</li>
        <li><Check size={15} /> {p.features.ai_characters ? 'Stock, AI images and your own AI characters' : p.features.ai_visuals_allowed ? 'Stock photos, clips and AI images' : 'Stock photos and video clips'}</li>
        <li><Check size={15} /> {p.limits.connected_channels} YouTube channel{p.limits.connected_channels === 1 ? '' : 's'}</li>
        {cfg?.flags?.ai_clips && p.features.ai_clips && <li><Check size={15} /> {p.limits.ai_clip_units_per_month} AI video clips a month</li>}
        <li><Check size={15} /> {p.features.automation_enabled ? `Posting schedules (${p.limits.automation_profiles})` : 'Make videos when you want'}</li>
        <li><Check size={15} /> {p.features.advanced_analytics ? 'Advanced analytics' : 'Analytics'}</li>
        <li><Check size={15} /> {p.limits.concurrent_jobs} video{p.limits.concurrent_jobs === 1 ? '' : 's'} in the works at once</li></ul>
      {onChoose ? <button className={`button ${isFeatured || !isCurrent ? 'primary' : ''}`} disabled={isCurrent || !available} onClick={() => onChoose(p.key, yearly ? 'year' : 'month')}>{isCurrent ? 'Current plan' : available ? (current === p.key ? `Switch to ${yearly ? 'yearly' : 'monthly'}` : `Switch to ${p.name}`) : 'Not available yet'}</button>
        : <Link className={`button ${isFeatured ? 'primary' : ''}`} to="/signup">Start free</Link>}
    </div>
  })}</div></div>
}

const DEMO_TOPICS = ['Why do cats knead blankets?', 'How did the pyramids get built?', 'What makes a car shake at 60 mph?']
const DEMO_STEPS = ['Research', 'Script', 'Voice', 'Visuals', 'Render', 'Check']

/** The landing page's one moving part: a topic gets typed, then each production step fills in. Static when reduced motion is on. */
function Viewfinder() {
  const reduced = typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  const [topic, setTopic] = useState(0), [chars, setChars] = useState(reduced ? DEMO_TOPICS[0].length : 0), [step, setStep] = useState(reduced ? DEMO_STEPS.length : -1)
  const text = DEMO_TOPICS[topic]
  useEffect(() => {
    if (reduced) return
    let t: number
    if (chars < text.length) t = window.setTimeout(() => setChars(chars + 1), 45)
    else if (step < DEMO_STEPS.length) t = window.setTimeout(() => setStep(step + 1), step < 0 ? 500 : 700)
    else t = window.setTimeout(() => { setTopic((topic + 1) % DEMO_TOPICS.length); setChars(0); setStep(-1) }, 2600)
    return () => window.clearTimeout(t)
  }, [chars, step, topic, reduced, text.length])
  const done = step >= DEMO_STEPS.length
  return <div className="viewfinder" aria-hidden="true"><div className="vf-screen"><span className="vf-rec"><i /> {done ? 'Ready' : 'Making'}</span>
    <div className="vf-prompt">{text.slice(0, chars)}{!done && <span className="vf-caret" />}</div>
    <div className="vf-track">{DEMO_STEPS.map((s, i) => <div key={s} className={`vf-seg ${i < step ? 'done' : i === step ? 'active' : ''}`}><i /><span>{s}</span></div>)}</div></div>
    <div className="vf-foot"><span>About 10 minutes long, with sources</span>{done ? <b>Ready to review</b> : <span>{step >= 0 ? `${DEMO_STEPS[step]}…` : 'Typing a topic…'}</span>}</div></div>
}

function Landing({ focus }: { focus?: string }) {
  const cfg = useConfig()
  useEffect(() => { if (focus) document.getElementById(focus)?.scrollIntoView() }, [focus, cfg])
  const yt = cfg?.flags?.youtube_connect !== false, mode = cfg?.signupMode
  const cta = mode === 'invite_only' ? 'Sign up with an invite' : 'Make your first video free'
  const selling = (cfg?.plans || []).some((p: AnyRecord) => p.purchasable && p.checkoutAvailable)
  return <PublicPage>
    <div className="wrap"><section className="hero"><div><h1>Faceless explainer videos, researched and ready to post.</h1>
      <p className="hero-lede">Type a topic. FaceFree researches it, writes a sourced script, adds narration and visuals, and renders a finished video with its thumbnail, title and description. You watch it, approve it, and {yt ? 'post it to your channel' : 'upload it to your channel'}.</p>
      <div className="hero-actions"><Link className="button primary large" to="/signup">{cta}</Link><Link className="button large" to="/login">Log in</Link></div>
      <p className="hero-note">Your first video is free. No card needed. We make no promises about views, subscribers or revenue.</p></div>
      <Viewfinder /></section></div>

    <section id="how" className="pub-section"><div className="wrap"><div className="section-head"><h2>From a question to a finished video</h2><p>You bring the topic and the final say. FaceFree does the work in between.</p></div>
      <ol className="steps"><li><b>Type a topic</b><span>Any question your audience searches for.</span></li>
        <li><b>FaceFree makes it</b><span>Research, script, narration, visuals and rendering run in the cloud while you do something else.</span></li>
        <li><b>You review it</b><span>Watch the whole thing. Nothing goes anywhere without your approval.</span></li>
        {yt ? <li><b>Post it</b><span>Send it to your YouTube channel, or download it and upload it yourself.</span></li>
          : <li><b>Upload it</b><span>Download the MP4, thumbnail, title and description with chapters, ready for YouTube Studio.</span></li>}</ol></div></section>

    <section id="features" className="pub-section"><div className="wrap"><div className="section-head"><h2>Built for channels that explain things</h2></div>
      <div className="feature-grid">
        <div className="feature"><span className="feature-icon"><BookCheck size={22} /></span><div><b>Scripts checked against sources</b><p>Every claim is tied to a source it collected. When the evidence is thin, it stops and asks instead of making something up.</p></div></div>
        <div className="feature"><span className="feature-icon"><Mic size={22} /></span><div><b>No face, no voice, no editing</b><p>AI narration, licensed stock footage, AI images and steady pacing, rendered for you.</p></div></div>
        <div className="feature"><span className="feature-icon"><ImageIcon size={22} /></span><div><b>Everything YouTube asks for</b><p>A thumbnail you can swap, a title, a description with chapters and sources, and a reminder to label AI content.</p></div></div>
        <div className="feature"><span className="feature-icon"><ShieldCheck size={22} /></span><div><b>You stay in charge</b><p>{yt ? 'Every upload waits for your approval. Posting schedules are optional and start switched off.' : 'FaceFree never touches your YouTube account. You decide what goes up and when.'}</p></div></div></div></div></section>

    <section id="plans" className="pub-section"><div className="wrap"><div className="section-head"><h2>Pricing</h2><p>{selling ? 'Start with one free video. Upgrade when you want more.' : 'Paid plans are coming soon. New accounts start with one free video.'}</p></div>{selling && <PlanCards />}</div></section>

    <section id="faq" className="pub-section"><div className="wrap"><div className="section-head"><h2>Questions</h2></div><div className="faq">
      <details><summary>Do I need to install anything?</summary><p>No. Everything runs in your browser and in our cloud.</p></details>
      {yt ? <details><summary>Will it post videos without asking me?</summary><p>No. Posting always needs your approval. Posting schedules are optional and off until you switch them on.</p></details>
        : <details><summary>Do I have to connect my YouTube account?</summary><p>No. You download each finished video and upload it yourself in YouTube Studio, so FaceFree never needs access to your channel.</p></details>}
      <details><summary>How long does a video take?</summary><p>Usually under an hour from topic to finished video. You get an email when it is ready.</p></details>
      <details><summary>Is the content AI-generated?</summary><p>The narration and some visuals are made with AI, and scripts are written with AI from collected sources. YouTube asks you to mark this kind of video as altered or synthetic content when you upload; we remind you how.</p></details>
      <details><summary>Should I fact-check the videos?</summary><p>Yes. Scripts are checked against their sources, but AI can still get things wrong. Watch every video before you post it.</p></details>
      <details><summary>Does it guarantee views or subscribers?</summary><p>No. Performance depends on many things outside our control.</p></details>
      <details><summary>Can I delete my data?</summary><p>Yes, from Settings at any time. See the data deletion page.</p></details></div>
      <div className="cta-band"><div><h2>Your first video is on us.</h2><p>Type a topic and see what comes back.</p></div><Link className="button large" to="/signup">{cta}</Link></div></div></section>
  </PublicPage>
}

function AuthPage({ mode }: { mode: 'login' | 'signup' }) {
  const cfg = useConfig(), navigate = useNavigate()
  const [params] = useSearchParams()
  const [email, setEmail] = useState(''), [password, setPassword] = useState(''), [ws, setWs] = useState(''), [invite, setInvite] = useState(params.get('invite') || '')
  const [busy, setBusy] = useState(false), [msg, setMsg] = useState(''), [err, setErr] = useState('')
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setBusy(true); setErr(''); setMsg('')
    try {
      if (mode === 'login') { await api('/api/auth/login', { body: { email, password } }); navigate(safeNext(params.get('next'))) }
      else {
        const r = await api('/api/auth/signup', { body: { email, password, workspaceName: ws, inviteCode: invite, referralCode: params.get('ref') || savedReferral() } })
        if (r.status === 'active') navigate('/app'); else setMsg(r.message)
      }
    } catch (e2) { setErr((e2 as Error).message) } finally { setBusy(false) }
  }
  const draft = legalReady(cfg) ? '' : ' (draft)'
  return <PublicPage><div className="auth-wrap"><div className="auth-card"><h1>{mode === 'login' ? 'Welcome back' : 'Make your first video free'}</h1>
    <p className="sub">{mode === 'login' ? 'Log in to your studio.' : 'Create an account. No card needed.'}</p>
    {mode === 'signup' && (params.get("ref") || savedReferral()) && (cfg?.referralBonusVideos ?? 0) > 0 && cfg && <div className="ok-box">A friend invited you: you both get {cfg.referralBonusVideos} extra videos when you subscribe.</div>}
    <form onSubmit={submit} className="form-stack">
      <label>Email<input type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
      <label>Password{mode === 'signup' && <span className="optional">At least 10 characters</span>}<input type="password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} minLength={mode === 'signup' ? 10 : undefined} value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
      {mode === 'signup' && <label>Channel or studio name <span className="optional">Optional</span><input value={ws} placeholder="e.g. Curious Minds" onChange={(e) => setWs(e.target.value)} /></label>}
      {mode === 'signup' && cfg?.signupMode === 'invite_only' && <label>Invite code<input value={invite} onChange={(e) => setInvite(e.target.value)} required /></label>}
      {mode === 'signup' && cfg?.signupMode === 'approval' && <p className="hint">New accounts are reviewed before they can log in.</p>}
      {err && <div className="error-box" role="alert">{err}</div>}{msg && <div className="ok-box">{msg}</div>}
      <button className="button primary large block" disabled={busy}>{busy && <LoaderCircle className="spin" size={16} />}{mode === 'login' ? 'Log in' : 'Create account'}</button>
    </form>
    {mode === 'login' ? <p className="auth-alt"><Link to="/reset-password">Forgot your password?</Link><br />New here? <Link to="/signup">Create an account</Link></p>
      : <p className="auth-alt">Already have an account? <Link to="/login">Log in</Link><br /><small>By creating an account you agree to the <Link to="/terms">Terms{draft}</Link> and <Link to="/privacy">Privacy Policy{draft}</Link>.</small></p>}
  </div></div></PublicPage>
}

function VerifyEmail() {
  const [params] = useSearchParams()
  const [state, setState] = useState('Checking your link…')
  useEffect(() => { api('/api/auth/verify-email', { body: { token: params.get('token') || '' } }).then(() => setState('Your email is verified.')).catch((e) => setState((e as Error).message)) }, [])
  return <PublicPage><div className="auth-wrap"><div className="auth-card"><h1>Email verification</h1><p>{state}</p><Link className="button primary large block" to="/app">Go to my studio</Link></div></div></PublicPage>
}

function ResetPassword() {
  const [params] = useSearchParams()
  const token = params.get('token')
  const [email, setEmail] = useState(''), [password, setPassword] = useState(''), [msg, setMsg] = useState(''), [err, setErr] = useState('')
  const submit = async (e: FormEvent) => {
    e.preventDefault(); setErr('')
    try {
      if (token) { await api('/api/auth/password-reset/confirm', { body: { token, password } }); setMsg('Password changed. Log in with your new password.') }
      else { await api('/api/auth/password-reset/request', { body: { email } }); setMsg('If an account exists for that email, a reset link is on its way.') }
    } catch (e2) { setErr((e2 as Error).message) }
  }
  return <PublicPage><div className="auth-wrap"><div className="auth-card"><h1>Reset your password</h1><p className="sub">{token ? 'Choose a new password.' : 'We’ll email you a link to set a new one.'}</p><form onSubmit={submit} className="form-stack">
    {token ? <label>New password<input type="password" minLength={10} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
      : <label>Email<input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>}
    {err && <div className="error-box" role="alert">{err}</div>}{msg && <div className="ok-box">{msg}</div>}<button className="button primary large block">{token ? 'Set new password' : 'Send reset link'}</button></form>
    <p className="auth-alt"><Link to="/login">Back to log in</Link></p></div></div></PublicPage>
}

type LegalDoc = { title: string; sections: [string, string][] }

function legalReady(cfg: AnyRecord | null): boolean { return !!(cfg?.legal?.operatorName && cfg?.legal?.supportEmail) }

function legalDocs(cfg: AnyRecord | null): Record<string, LegalDoc> {
  const op = cfg?.legal?.operatorName || '[operator name to be provided]', mail = cfg?.legal?.supportEmail || '[support email to be provided]'
  const yt = cfg?.flags?.youtube_connect !== false
  return {
    privacy: { title: 'Privacy Policy', sections: [
      ['Who we are', `FaceFree is operated by ${op}. Questions about this policy: ${mail}.`],
      ['What we collect', 'Your account email and a hashed password; the topics and notes you enter and the scripts, narration, images and videos made from them; your plan and payment status from Stripe (card details stay with Stripe and never reach us); and technical logs such as IP address, browser and timestamps, used for security and to fix problems.'],
      ['How your videos are made', 'To research and write a script and make narration, the topic and notes you enter are sent to the AI providers we use (currently OpenAI and Anthropic), and keywords from the script are used to search stock-media libraries such as Pexels and Pixabay. These providers get only what is needed to produce your video, never your password, and we do not send your email address to them.'],
      ['YouTube', yt ? 'If you connect a YouTube channel, we use Google’s APIs only to upload videos you approve, confirm they reached the right channel and, if you allow it, show that channel’s analytics to you. FaceFree’s use and transfer of information received from Google APIs adheres to the Google API Services User Data Policy, including the Limited Use requirements. You can revoke access at https://myaccount.google.com/permissions.'
        : 'FaceFree does not connect to your YouTube or Google account. You download your videos and upload them yourself, so we never receive any YouTube data.'],
      ['Who we share it with', 'We do not sell or rent your data and we do not use it for advertising. We share it only with the service providers that run FaceFree for us (hosting and storage, email delivery, Stripe for payments, and the AI and stock-media providers above), and when the law requires it.'],
      ['How long we keep it', 'We keep your account and videos while your account is open. When you delete a video or your workspace, the files are removed after a short grace period. Billing and security records can be kept longer where the law requires.'],
      ['Your choices', `Export your data or delete your workspace from Settings at any time, or email ${mail} and we will help within 30 days.`],
      ['Changes', 'If this policy changes, we post the new version here and tell account holders by email about important changes.']] },
    terms: { title: 'Terms of Service', sections: [
      ['The service', `FaceFree, operated by ${op}, turns topics you choose into finished explainer videos. Features and limits can change and the service may sometimes be unavailable.`],
      ['Your account', 'Give accurate details, keep your password safe, and tell us if you think someone else is using your account. You must be old enough to agree to these terms where you live.'],
      ['Your responsibility', 'You choose the topics and decide what to publish. Watch and check every video before you post it: AI-written scripts can contain mistakes. You are responsible for what you upload, including following YouTube’s rules and marking AI-generated content as altered or synthetic.'],
      ['Acceptable use', 'Do not use FaceFree for anything illegal, for harassment or hate, to impersonate real people, to spread content you know is false, for medical, legal or financial claims you cannot back up, or to infringe anyone’s rights. Do not try to break, overload or get around the limits of the service.'],
      ['Your videos', 'You may use the videos you make with FaceFree on your own channels and sites. Stock footage and images stay under their own licenses, which allow this use. We use your content only to run the service for you.'],
      ['Plans and billing', 'Paid plans renew monthly through Stripe until you cancel. You can cancel at any time in Settings; access continues until the end of the paid period. Each plan has a monthly video allowance and a usage limit. If something went wrong with a charge, email us.'],
      ['No guarantees', 'We do not promise views, subscribers, revenue, monetization or that any platform will accept your videos. The service is provided as is.'],
      ['Ending', 'You can delete your account at any time. We may suspend accounts that break these terms or put the service or other people at risk, and we will tell you why where we can.'],
      ['Liability', 'To the extent the law allows, we are not liable for indirect or lost-profit damages, and our total liability is limited to what you paid us in the three months before the claim.'],
      ['Contact', `Questions about these terms: ${mail}.`]] },
    'data-deletion': { title: 'Data deletion', sections: [
      ['Delete your workspace', 'Settings → Account → Delete workspace. You confirm with your password; deletion is scheduled after a short grace period during which you can cancel.'],
      ['What is deleted', 'Topics, generated videos and files, any connected-channel credentials, automation settings, sessions and memberships.'],
      ['What is not deleted', 'Videos you uploaded to YouTube stay on YouTube; we never delete them. Billing and security records can be kept where the law requires.'],
      ['Need help?', `Email ${mail}.`]] },
    contact: { title: 'Contact', sections: [['Support', `Email ${mail}. We usually reply within two working days.`], ['Security reports', `Email ${mail} with “Security” in the subject.`]] },
  }
}

function Legal({ kind }: { kind: string }) {
  const cfg = useConfig()
  const doc = legalDocs(cfg)[kind]
  return <PublicPage><article className="legal">{!legalReady(cfg) && <div className="draft-flag"><ShieldCheck size={15} /> Draft: the operator name and contact email are not set yet.</div>}<h1>{doc.title}</h1>
    {doc.sections.map(([h, p]) => <section key={h}><h2>{h}</h2><p>{p}</p></section>)}</article></PublicPage>
}

export function Field({ label, children }: { label: string; children: ReactNode }) { return <label>{label}{children}</label> }

// Only same-site app paths may follow login (blocks //host, backslash hosts, scheme URLs and encoded variants: open-redirect fix, Phase 17).
export function safeNext(next: string | null): string {
  if (!next) return '/app'
  let decoded = next
  try { decoded = decodeURIComponent(next) } catch { return '/app' }
  // the character class has no backslash, colon or '%', so /\host, javascript: and double-encoded forms never match
  return /^\/app(\/[A-Za-z0-9/_?=&.-]*)?$/.test(decoded) && !decoded.includes('//') ? decoded : '/app'
}
