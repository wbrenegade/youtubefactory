import { createContext, useContext, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { Link, Route, Routes, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { BookCheck, Check, Image as ImageIcon, LoaderCircle, Mic, ShieldCheck } from 'lucide-react'
import { api, type AnyRecord } from './api'
import { CustomerApp } from './app'
import { Guide, GUIDE } from './guide'
import seoPages from '../../public/seo-pages.json'

/** Search landing pages: the same JSON the server reads to put this text into the HTML before JavaScript runs (saas/seo.py). */
type SeoPage = { slug: string; nav: string; title: string; description: string; h1: string; lede: string; points: string[][]; faq: string[][] }
const SEO_PAGES = seoPages.pages as SeoPage[]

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
      <Route path="/use-cases" element={<UseCases />} />
      <Route path="/how-to-use" element={<PublicPage><div className="wrap guide-page"><Guide /></div></PublicPage>} />
      {SEO_PAGES.map((p) => <Route key={p.slug} path={`/${p.slug}`} element={<UseCasePage page={p} />} />)}
      <Route path="/app/*" element={<CustomerApp />} />
      <Route path="*" element={<NotFound />} />
    </Routes></ConfigCtx.Provider>
}

function PublicNav() {
  const cfg = useConfig()
  const selling = (cfg?.plans || []).some((p: AnyRecord) => p.purchasable && p.checkoutAvailable)
  return <header className="pub-nav"><Brand />
    <nav aria-label="Main"><Link to="/how-to-use">How to use</Link><Link to="/use-cases">What you can make</Link>{selling && <Link to="/pricing">Pricing</Link>}<a href="/#faq">FAQ</a>
      <Link className="keep" to="/login">Log in</Link><Link className="button primary small" to="/signup">Start free</Link></nav></header>
}

export function Brand({ to = '/' }: { to?: string }) {
  return <Link to={to} className="brand" aria-label="FaceFree home"><img className="brand-logo" src="/assets/brand/icon-128.png" alt="" /><span className="brand-name">Face<span>Free</span></span></Link>
}

function PublicFooter() {
  const draft = !legalReady(useConfig()) ? ' (draft)' : ''
  return <footer className="pub-footer"><Brand /><nav className="footer-types" aria-label="Video types">{SEO_PAGES.map((p) => <Link key={p.slug} to={`/${p.slug}`}>{p.nav}</Link>)}</nav><Link to="/how-to-use">How to use</Link><Link to="/privacy">Privacy{draft}</Link><Link to="/terms">Terms{draft}</Link><Link to="/data-deletion">Data deletion</Link><Link to="/contact">Contact</Link><span>© {new Date().getFullYear()} FaceFree</span></footer>
}

function PublicPage({ children }: { children: ReactNode }) {
  usePageMeta()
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
        {cfg?.flags?.analytics && <li><Check size={15} /> {p.features.advanced_analytics ? 'Advanced analytics' : 'Analytics'}</li>}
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
    <div className="wrap"><section className="hero"><div><h1>Faceless YouTube videos, researched and ready to post.</h1>
      <p className="hero-lede">Type a topic. FaceFree researches it, writes a sourced script, adds narration and visuals, and renders a finished video with its thumbnail, title and description. You watch it, approve it, and {yt ? 'post it to your channel' : 'upload it to your channel'}.</p>
      <div className="hero-actions"><Link className="button primary large" to="/signup">{cta}</Link><Link className="button large" to="/login">Log in</Link></div>
      <p className="hero-note">Your first video is free. No card needed. We make no promises about views, subscribers or revenue.</p></div>
      <Viewfinder /></section></div>

    <section id="how" className="pub-section"><div className="wrap"><div className="section-head"><h2>From a question to a finished video</h2><p>You bring the topic and the final say. FaceFree does the work in between. <Link className="text-link" to="/how-to-use">See the full guide</Link></p></div>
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

    {yt && <section id="youtube" className="pub-section"><div className="wrap"><div className="section-head"><h2>Your YouTube channel</h2>
      <p>Connecting YouTube is optional: it lets FaceFree post your finished videos to your own channel for you, so you don’t have to download and upload them yourself. If you do, FaceFree uses Google’s YouTube API only to see which channel you signed in with and to upload the videos you approve, with the title, description, thumbnail and visibility you choose. It never edits or deletes your existing videos and never shares your YouTube data. Disconnect any time in the app or in your Google account. Details are in our <Link className="text-link" to="/privacy">Privacy Policy</Link>.</p></div></div></section>}

    <section id="plans" className="pub-section"><div className="wrap"><div className="section-head"><h2>Pricing</h2><p>{selling ? 'Start with one free video. Upgrade when you want more.' : 'Paid plans are coming soon. New accounts start with one free video.'}</p></div>{selling && <PlanCards />}</div></section>

    <section id="faq" className="pub-section"><div className="wrap"><div className="section-head"><h2>Questions</h2></div><div className="faq">
      <details><summary>Do I need to install anything?</summary><p>No. Everything runs in your browser and in our cloud.</p></details>
      {yt ? <details><summary>Will it post videos without asking me?</summary><p>No. Posting always needs your approval. Posting schedules are optional and off until you switch them on.</p></details>
        : <details><summary>Do I have to connect my YouTube account?</summary><p>No. You download each finished video and upload it yourself in YouTube Studio, so FaceFree never needs access to your channel.</p></details>}
      <details><summary>How long does a video take?</summary><p>Usually under an hour from topic to finished video. You get an email when it is ready.</p></details>
      <details><summary>Is the background music safe to use on YouTube?</summary><p>Yes. FaceFree writes the music itself, note by note, so it comes from no stock library and there is nothing for Content ID to match. Pick a mood for each video or turn the music off.</p></details>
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

type LegalDoc = { title: string; updated?: string; sections: [string, string][] }

const UPDATED = '8 November 2026'

function legalReady(cfg: AnyRecord | null): boolean { return !!(cfg?.legal?.operatorName && cfg?.legal?.supportEmail) }

function legalDocs(cfg: AnyRecord | null): Record<string, LegalDoc> {
  const op = cfg?.legal?.operatorName || '[operator name to be provided]', mail = cfg?.legal?.supportEmail || '[support email to be provided]'
  const yt = cfg?.flags?.youtube_connect !== false
  return {
    privacy: { title: 'Privacy Policy', updated: UPDATED, sections: [
      ['Who we are', `FaceFree (facefree.studio) is operated by ${op}. This policy explains what we collect when you use FaceFree, why, who we share it with and the choices you have. Questions: ${mail}.`],
      ['What we collect', `Account details: your email address, a hashed password (we never see or store it in readable form), your workspace or channel name and your referral code.

What you create: the topics, notes and descriptions you type, cartoon shows and characters you describe, images you upload (such as custom thumbnails), and the scripts, narration, images, clips and videos FaceFree makes from them.

Billing: your plan, add-ons, extra-video purchases and payment status, and the Stripe customer id. Card details are entered on Stripe’s pages and never reach us.

Connected YouTube channels: see the YouTube and Google section below.

Technical and usage data: IP address, browser and device information, the pages and features you use, error and security logs, and a record of videos made and credits used, to keep the service secure, enforce plan limits and fix problems.

Messages: support requests you send us and the emails we send you.`],
      ['How we use it', 'To make your videos and run the features you use; to post to YouTube when you ask us to; to bill you and apply your plan limits, extra videos and referral rewards; to send account, video-ready and billing emails (you can turn the non-essential ones off in Settings); to keep FaceFree secure and prevent abuse; to fix problems and improve the service; and to meet legal obligations. We do not sell your data, use it for advertising, or use your content to train AI models.'],
      ['AI and media providers', `To make a video, the topic, notes and script text are sent to the AI providers we use: OpenAI (research, scripts, images and characters), Anthropic (scripts, when used) and fal.ai (short AI video clips on plans that include them). Keywords from the script are used to search stock libraries (Pexels, Pixabay and Wikimedia Commons), and FaceFree reads public web pages to research your topic.

These providers receive only the content needed to make your video. We do not send them your email address, password, payment details or any YouTube data. Narration voices and Cartoon Studio episodes are made on our own servers.`],
      ['YouTube and Google', yt ? `Connecting a YouTube channel is optional. FaceFree uses YouTube API Services. By connecting a channel you agree to the YouTube Terms of Service (https://www.youtube.com/t/terms), and Google’s Privacy Policy (https://policies.google.com/privacy) applies to Google’s handling of your data.

Why you would connect it: so FaceFree can post your finished videos to your own channel for you, now or at a time you schedule, instead of you downloading and uploading them by hand.

What we access: with your permission, FaceFree reads which channel you signed in with and uploads the videos you approve, with the title, description, thumbnail, audience and visibility you choose. We also read the status of those uploads. FaceFree never edits or deletes videos already on your channel and never reads anyone else’s channel.

What we store and why: your channel’s id, name, handle and profile-picture link (to show you which channel is connected and to check before every upload that it is still the same channel, so a video never goes to the wrong one); a refresh token from Google (so FaceFree can post the videos you approve without asking you to sign in to Google each time); and the YouTube ids and status of the videos we uploaded for you (to show you the result and never post the same video twice). If analytics is switched on and you allow it, we also store your channel’s view and watch-time numbers to show them to you; these are deleted after 30 days.

How the token is protected: the refresh token is encrypted before it is saved, with a key kept outside the database. It is used only on our servers and is never sent to your browser, shown to anyone or shared.

Who sees it: only the members of your FaceFree workspace. We do not share YouTube data with anyone, do not use it for advertising and do not send it to AI providers.

How long we keep it: while the channel stays connected. When you disconnect it, remove FaceFree in your Google account, or delete your workspace (after its 7-day grace period), the token and any analytics for that channel are deleted. Videos already on YouTube are never changed.

Removing access: disconnect the channel in FaceFree (Channels → Disconnect). We then revoke the token at Google, delete it and any analytics for that channel, and cancel uploads that have not started yet. You can also remove FaceFree at any time from your Google account at https://myaccount.google.com/permissions. We check stored tokens at least weekly and delete any that you removed there.

FaceFree’s use and transfer of information received from Google APIs adheres to the Google API Services User Data Policy (https://developers.google.com/terms/api-services-user-data-policy), including the Limited Use requirements.`
        : 'FaceFree does not connect to your YouTube or Google account. You download your videos and upload them yourself, so we never receive any YouTube data.'],
      ['Who we share it with', 'Only the service providers that run FaceFree for us, each for its own part of the work: Hostinger (our server), Stripe (payments), Resend (email delivery), Google (YouTube, if you connect it) and the AI and stock-media providers above. We may also share information when the law requires it, to protect people or the service from harm, or with a buyer if FaceFree is ever sold (this policy would keep applying). We never sell or rent personal data.'],
      ['Cookies and browser storage', 'We use two first-party cookies to keep you logged in and protect your forms (session and CSRF cookies), and a little browser storage to remember a friend’s referral code and the tips you have dismissed. We do not use advertising or third-party tracking cookies. Stripe’s checkout pages use their own cookies, under Stripe’s privacy policy.'],
      ['How long we keep it', 'We keep your account and videos while your account is open. When you delete a video it is removed; when you delete your workspace, everything in it is deleted after a 7-day grace period in which you can change your mind. Database backups roll off after about 7 days. Billing and security records (with ids, not your content) are kept as long as tax and accounting law requires.'],
      ['Security', 'Connections are encrypted (HTTPS), passwords are hashed, YouTube tokens are encrypted at rest and never sent to your browser, the database is not reachable from the internet, and your files are only served through private links that expire after a few minutes. No system is perfectly secure; if we learn of a breach that affects you, we will tell you.'],
      ['Your rights and choices', `You can see and change your details in Settings, download a copy of your data (Settings → Account → Export), turn off optional emails, disconnect YouTube, and delete your workspace at any time. Depending on where you live you may also have the right to ask what we hold about you, correct it, delete it, restrict or object to how it is used, or receive it in a portable format. Email ${mail} and we will reply within 30 days. You can also complain to your local data protection authority.`],
      ['Where your data is processed', 'FaceFree and its providers may process data in the United States and other countries. Where the law requires it, we rely on our providers’ standard data-protection terms for these transfers.'],
      ['Children', 'FaceFree is for adults. You must be at least 18 to create an account, and we do not knowingly collect data from children. Marking a video as “made for kids” on YouTube is a setting for your audience, not a way for children to use FaceFree.'],
      ['Changes', 'If this policy changes, we post the new version here with a new date. If a change is important, we email account holders before it takes effect.']] },
    terms: { title: 'Terms of Service', updated: UPDATED, sections: [
      ['Agreement', `These terms are an agreement between you and ${op}, who operates FaceFree (facefree.studio). By creating an account or using FaceFree you accept them. If you use FaceFree for a business, you accept them on its behalf.`],
      ['The service', 'FaceFree turns topics you choose into finished videos: research, script, narration, visuals, thumbnail, title and description. Optional features include posting to your YouTube channel, posting schedules, AI characters, AI video clips and the Cartoon Studio add-on. Features, limits and providers can change, and the service may sometimes be slow or unavailable.'],
      ['Who can use it', 'You must be at least 18 and able to enter a contract. Give accurate details, keep your password safe, and tell us straight away if you think someone else is using your account. You are responsible for what happens in your workspace, including what its members do.'],
      ['Free trial and plans', 'New accounts get one free video. Paid plans (Starter, Creator, Pro) are billed monthly or yearly in advance through Stripe and renew automatically until you cancel. Each plan includes a monthly number of videos, a monthly number of AI clips where included, and a monthly usage limit that protects against runaway costs; on yearly plans these allowances still reset every month. Unused monthly videos do not roll over. Prices and taxes are shown before you pay. We will give you at least 30 days’ notice of a price increase on an existing subscription.'],
      ['Add-ons and extra videos', 'Add-ons such as Cartoon Studio are separate subscriptions that renew monthly until you cancel them, and need an active paid plan. Extra-video packs are one-time purchases. Extra videos are used only after your monthly videos run out, do not expire while your account is open, have no cash value, cannot be transferred, and are removed if your account is deleted.'],
      ['Cancelling and refunds', `You can cancel a plan or add-on at any time in Settings → Billing (Manage billing). It stays active until the end of the period you paid for and is not charged again. Payments are not refundable except where the law requires or we agree otherwise. If a video stops or fails before it is finished, its credit is returned automatically; a credit is only used when a video is finished. If you think a charge is wrong, email ${mail} and we will look into it.`],
      ['Referrals', 'You can invite friends with your referral link. When a friend who signed up with your link makes their first paid plan payment, you and your friend each get the number of extra videos shown in the app. Rewards are limited per person, apply only to genuine new customers, and may be withheld or removed for self-referrals, fake or duplicate accounts, refunds or other abuse. We can change or end the referral program at any time; rewards already earned stay.'],
      ['Your content and your responsibility', 'You choose the topics and decide what to publish. AI-written scripts and AI images can contain mistakes, so watch and check every video before you post it. You are responsible for what you publish and for following the rules of the platforms you post to, including YouTube’s Terms of Service and Community Guidelines, telling viewers when content is altered or synthetic, and setting the “made for kids” audience correctly. Do not present FaceFree videos as professional medical, legal or financial advice.'],
      ['YouTube', 'If you connect a YouTube channel, FaceFree uses YouTube API Services and you agree to the YouTube Terms of Service (https://www.youtube.com/t/terms). FaceFree posts only what you approve or schedule, to the channel you connected. YouTube decides what it accepts and may limit uploads from apps; we cannot control that. You can disconnect at any time. FaceFree is not affiliated with or endorsed by YouTube or Google.'],
      ['Acceptable use', 'Do not use FaceFree for anything illegal; for harassment, hate or threats; to impersonate real people or make deceptive deepfakes; to spread content you know is false or misleading; for spam or mass-produced misleading channels; to infringe anyone’s copyright, trademark or privacy; or for sexual content involving minors. Do not try to break, overload, scrape or get around the limits or security of the service, or resell it without our permission.'],
      ['Ownership and licenses', 'Between you and us, you own what you type and the videos FaceFree makes for you, as far as the law allows, and you may use them on your own channels, sites and social accounts. Stock footage, images and music stay under their own licenses, which allow this use. You give us permission to process your content only to run FaceFree for you. FaceFree itself, its software, design and brand belong to us.'],
      ['Third-party services', 'FaceFree relies on other companies, such as Stripe, Google and YouTube, and AI and stock-media providers. Their own terms apply to your use of their services, and we are not responsible for their availability or actions.'],
      ['Suspension and ending', 'You can delete your account at any time in Settings. We may suspend or close accounts that break these terms, put the service or other people at risk, or do not pay, and we will tell you why where we can. If we stop offering FaceFree, we will give reasonable notice so you can download your videos.'],
      ['No guarantees', 'We do not promise views, subscribers, revenue, monetization, search ranking, or that any platform will accept your videos. FaceFree is provided “as is” and “as available”, without warranties of any kind, to the extent the law allows.'],
      ['Liability', 'To the extent the law allows, we are not liable for indirect, incidental or consequential damages or lost profits, revenue, data or opportunities, and our total liability for any claim is limited to the amount you paid us in the three months before it. Nothing in these terms limits rights you have under consumer law that cannot be waived.'],
      ['Indemnity', 'If someone makes a claim against us because of content you published or your breach of these terms, you agree to cover our reasonable costs of dealing with it, to the extent the law allows.'],
      ['Changes to these terms', 'We may update these terms. We post the new version here with a new date and email account holders about important changes before they take effect. If you keep using FaceFree after that, the new terms apply.'],
      ['Contact', `Questions about these terms: ${mail}.`]] },
    'data-deletion': { title: 'Data deletion', sections: [
      ['Delete your workspace', 'Settings → Account → Delete workspace. You confirm with your password; deletion is scheduled after a short grace period during which you can cancel.'],
      ['What is deleted', 'Topics, generated videos and files, any connected-channel credentials, automation settings, sessions and memberships.'],
      ['What is not deleted', 'Videos you uploaded to YouTube stay on YouTube; we never delete them. Database backups roll off after about 7 days. Billing and security records (ids, not your content) are kept where the law requires.'],
      ['YouTube access', 'Disconnecting a channel, or removing FaceFree at https://myaccount.google.com/permissions, deletes the stored access token and any analytics for that channel.'],
      ['Need help?', `Email ${mail}.`]] },
    contact: { title: 'Contact', sections: [['Support', `Email ${mail}. We usually reply within two working days.`], ['Security reports', `Email ${mail} with “Security” in the subject.`]] },
  }
}

function linkify(text: string): ReactNode[] {
  return text.split(/(https:\/\/[^\s)]+|[\w.+-]+@[\w-]+\.[\w.]+)/g).map((part, i) => {
    const t = part.replace(/[.,;]+$/, ''), tail = part.slice(t.length)
    if (/^https:\/\//.test(t)) return <span key={i}><a className="text-link" href={t} target="_blank" rel="noreferrer">{t}</a>{tail}</span>
    if (/^[\w.+-]+@[\w-]+\.[\w.]+$/.test(t)) return <span key={i}><a className="text-link" href={`mailto:${t}`}>{t}</a>{tail}</span>
    return <span key={i}>{part}</span>
  })
}

function Legal({ kind }: { kind: string }) {
  const cfg = useConfig()
  const doc = legalDocs(cfg)[kind]
  // Until the config arrives the operator name and email are unknown: show the title only, never the "Draft"/placeholder text
  // (crawlers and app reviewers often capture the first paint).
  if (!cfg) return <PublicPage><article className="legal" aria-busy="true"><h1>{doc.title}</h1><p className="muted">Loading…</p></article></PublicPage>
  return <PublicPage><article className="legal">{!legalReady(cfg) && <div className="draft-flag"><ShieldCheck size={15} /> Draft: the operator name and contact email are not set yet.</div>}<h1>{doc.title}</h1>
    {doc.updated && <p className="muted">Last updated {doc.updated}</p>}
    {doc.sections.map(([h, p]) => <section key={h}><h2>{h}</h2>{p.split('\n\n').map((para, i) => <p key={i}>{linkify(para)}</p>)}</section>)}</article></PublicPage>
}

/** Titles and descriptions for client-side navigation (the server sets them on a full page load; keep in step with saas/seo.py STATIC). */
const META: Record<string, [string, string]> = {
  '/': ['FaceFree: AI Faceless YouTube Video Maker', 'Type a topic and get a finished faceless YouTube video: a researched script, AI narration, visuals, thumbnail, captions and Shorts. Your first video is free.'],
  '/pricing': ['FaceFree Pricing: Plans from $19 a Month, First Video Free', 'Compare FaceFree plans for faceless YouTube videos: Starter, Creator and Pro, monthly or yearly. Your first video is free with no card needed.'],
  '/use-cases': ['What You Can Make with FaceFree: Video Types', 'Faceless explainers, top-10 lists, news recaps, narrated stories, gameplay commentary, Shorts and cartoon episodes: everything FaceFree can make.'],
  '/how-to-use': [GUIDE.title, GUIDE.description],
  '/signup': ['Make Your First Faceless Video Free | FaceFree', 'Create a FaceFree account and make your first faceless YouTube video free. No card needed.'],
  '/login': ['Log in | FaceFree', 'Log in to your FaceFree studio.'],
  '/privacy': ['Privacy Policy | FaceFree', ''], '/terms': ['Terms of Service | FaceFree', ''], '/data-deletion': ['Data Deletion | FaceFree', ''], '/contact': ['Contact FaceFree', ''],
  ...Object.fromEntries(SEO_PAGES.map((p) => [`/${p.slug}`, [p.title, p.description]])),
}

function usePageMeta() {
  const { pathname } = useLocation()
  useEffect(() => {
    const [title, desc] = META[pathname] || ['Page not found | FaceFree', '']
    document.title = title
    if (desc) document.querySelector('meta[name="description"]')?.setAttribute('content', desc)
    const canonical = document.querySelector('link[rel="canonical"]')
    if (canonical && META[pathname]) canonical.setAttribute('href', `${window.location.origin}${pathname}`)
  }, [pathname])
}

function UseCasePage({ page }: { page: SeoPage }) {
  const cfg = useConfig()
  const cta = cfg?.signupMode === 'invite_only' ? 'Sign up with an invite' : 'Make your first video free'
  useEffect(() => { window.scrollTo(0, 0) }, [page.slug])
  return <PublicPage>
    <div className="wrap"><section className="hero hero-single"><div><p className="kicker"><Link to="/use-cases">What you can make</Link></p><h1>{page.h1}</h1><p className="hero-lede">{page.lede}</p>
      <div className="hero-actions"><Link className="button primary large" to="/signup">{cta}</Link><Link className="button large" to="/pricing">See pricing</Link></div>
      <p className="hero-note">Your first video is free. No card needed.</p></div></section></div>
    <section className="pub-section"><div className="wrap"><div className="feature-grid">{page.points.map(([h, p]) => <div key={h} className="feature"><span className="feature-icon"><Check size={22} /></span><div><b>{h}</b><p>{p}</p></div></div>)}</div></div></section>
    <section className="pub-section"><div className="wrap"><div className="section-head"><h2>Questions</h2></div><div className="faq">{page.faq.map(([q, a]) => <details key={q}><summary>{q}</summary><p>{a}</p></details>)}</div>
      <div className="section-head"><h2>More you can make</h2></div><div className="usecase-links">{SEO_PAGES.filter((p) => p.slug !== page.slug).map((p) => <Link key={p.slug} className="chip" to={`/${p.slug}`}>{p.nav}</Link>)}</div>
      <div className="cta-band"><div><h2>Your first video is on us.</h2><p>Type a topic and see what comes back.</p></div><Link className="button large" to="/signup">{cta}</Link></div></div></section>
  </PublicPage>
}

function UseCases() {
  return <PublicPage><div className="wrap"><section className="pub-section"><div className="section-head"><h1>What you can make with FaceFree</h1><p>Every video comes with narration, background music, visuals, a thumbnail, title, description, captions and three Shorts.</p></div>
    <div className="feature-grid">{SEO_PAGES.map((p) => <Link key={p.slug} to={`/${p.slug}`} className="feature usecase-card"><div><b>{p.nav}</b><p>{p.description}</p></div></Link>)}</div></section></div></PublicPage>
}

function NotFound() {
  return <PublicPage><div className="auth-wrap"><div className="auth-card"><h1>Page not found</h1><p className="sub">This page doesn’t exist.</p><Link className="button primary large block" to="/">Go to the homepage</Link></div></div></PublicPage>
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
