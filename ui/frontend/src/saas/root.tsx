import { createContext, useContext, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { Link, Route, Routes, useNavigate, useSearchParams } from 'react-router-dom'
import { Check, LoaderCircle, ShieldCheck } from 'lucide-react'
import { api, type AnyRecord } from './api'
import { CustomerApp } from './app'

const ConfigCtx = createContext<AnyRecord | null>(null)
export const useConfig = () => useContext(ConfigCtx)

export function EnvBanner() {
  const cfg = useConfig()
  if (!cfg) return null
  const b = cfg.banner || {}
  if (b.isProduction && b.stripe === 'LIVE MODE') return null
  return <div className="env-banner" role="status"><b>{b.environment}</b><span>Stripe: {b.stripe}</span><span>YouTube: {b.youtube}</span><span>Signup: {b.signup}</span>
    {cfg.maintenance?.enabled && <span className="env-maint">MAINTENANCE: {cfg.maintenance.message || 'new videos paused'}</span>}</div>
}

export function SaasRoot() {
  const [cfg, setCfg] = useState<AnyRecord | null>(null)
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
  return <header className="pub-nav"><Link to="/" className="brand"><img className="brand-logo" src="/assets/brand/icon-128.png" alt="" /><span className="brand-name">Face<span>Free</span></span></Link>
    <nav><a href="/#how">How it works</a><a href="/#features">Features</a><Link to="/pricing">Plans</Link><a href="/#faq">FAQ</a><Link to="/login">Log in</Link><Link className="button primary" to="/signup">Sign up</Link></nav></header>
}

function PublicFooter() {
  const draft = !legalReady(useConfig()) ? ' (draft)' : ''
  return <footer className="pub-footer"><span>© FaceFree</span><Link to="/privacy">Privacy{draft}</Link><Link to="/terms">Terms{draft}</Link><Link to="/data-deletion">Data deletion</Link><Link to="/contact">Contact</Link></footer>
}

export function PlanCards({ onChoose, current }: { onChoose?: (key: string) => void; current?: string }) {
  const cfg = useConfig()
  const plans = (cfg?.plans || []).filter((p: AnyRecord) => p.purchasable)
  return <div className="plan-grid">{plans.map((p: AnyRecord) => <div key={p.key} className={`plan-card ${current === p.key ? 'current' : ''}`}>
    <span className="eyebrow">{p.name.toUpperCase()}</span><b className="plan-price">{p.displayPrice}</b><p>{p.tagline}</p>
    <ul><li><Check size={13} /> {p.limits.videos_per_month} videos / month</li>
      <li><Check size={13} /> {p.features.ai_characters ? 'Stock + AI images + your own AI characters' : p.features.ai_visuals_allowed ? 'Stock photos & clips + AI-generated images' : 'Stock photos & video clips'}</li><li><Check size={13} /> {p.limits.connected_channels} channel{p.limits.connected_channels === 1 ? '' : 's'}</li>
      {cfg?.flags?.ai_clips && p.features.ai_clips && <li><Check size={13} /> {p.limits.ai_clip_units_per_month} AI video clips / month</li>}
      <li><Check size={13} /> {p.features.automation_enabled ? `Automation (beta), ${p.limits.automation_profiles} schedule${p.limits.automation_profiles === 1 ? '' : 's'}` : 'Manual generation (no automation)'}</li>
      <li><Check size={13} /> {p.features.advanced_analytics ? 'Advanced analytics' : 'Analytics'}</li><li><Check size={13} /> {p.limits.concurrent_jobs} video{p.limits.concurrent_jobs === 1 ? '' : 's'} generating at once</li></ul>
    {onChoose && <button className="button primary" disabled={current === p.key || !p.checkoutAvailable} onClick={() => onChoose(p.key)}>{current === p.key ? 'Current plan' : p.checkoutAvailable ? 'Choose' : 'Not available yet'}</button>}
  </div>)}</div>
}

function Landing({ focus }: { focus?: string }) {
  const cfg = useConfig()
  useEffect(() => { if (focus) document.getElementById(focus)?.scrollIntoView() }, [focus, cfg])
  const yt = cfg?.flags?.youtube_connect !== false, mode = cfg?.signupMode
  const cta = mode === 'approval' ? 'Join the waitlist' : mode === 'invite_only' ? 'Sign up with an invite' : 'Start free'
  const selling = (cfg?.plans || []).some((p: AnyRecord) => p.purchasable && p.checkoutAvailable)
  return <div className="pub"><PublicNav />
    <section className="hero"><h1>Faceless explainer videos, researched and ready to post.</h1>
      <p>Pick a topic. FaceFree researches it, writes a sourced script, adds AI narration and visuals, and renders a finished video with a thumbnail, title and description. You watch it, approve it, and post it to your own channel.</p>
      <div className="hero-actions"><Link className="button primary" to="/signup">{cta}</Link><Link className="button" to="/login">Log in</Link></div>
      <small>{mode === 'approval' ? 'Early access: sign up and we’ll email you when your account is approved. ' : ''}Your first video is free. Results depend on your topics and audience; we make no promises about views, subscribers or revenue.</small></section>
    <section id="how" className="pub-section"><h2>How it works</h2><ol className="how">
      <li><b>Pick a topic</b><span>Any question your audience searches for.</span></li><li><b>Generate</b><span>Research, script, narration, visuals and rendering run in the cloud.</span></li>
      <li><b>Review</b><span>Watch the result. Nothing is posted for you.</span></li>
      {yt ? <li><b>Post to your channel</b><span>Private, unlisted, public or scheduled.</span></li>
        : <li><b>Download and upload</b><span>Get the MP4, thumbnail, title and description with chapters, ready to paste into YouTube Studio.</span></li>}
      {yt && <li><b>Monitor</b><span>Views, watch time and retention from the official YouTube APIs.</span></li>}</ol></section>
    <section id="features" className="pub-section"><h2>Features</h2><div className="feature-grid">
      <div><b>Evidence-checked scripts</b><p>Claims are tied to collected sources; weak evidence stops for review instead of being made up.</p></div>
      <div><b>No face, no voice, no editing</b><p>AI narration, licensed stock footage and images, captions-ready pacing, rendered for you.</p></div>
      <div><b>Ready for YouTube</b><p>A thumbnail, title, description with chapters and sources, and a reminder to mark AI content when you upload.</p></div>
      <div><b>You stay in control</b><p>{yt ? 'Every upload needs your approval. Optional automation is off unless you turn it on.' : 'FaceFree never touches your YouTube account. You decide what goes up and when.'}</p></div></div></section>
    <section id="plans" className="pub-section"><h2>Plans</h2>{selling ? <PlanCards /> : <p className="muted">Paid plans are coming soon. Early-access accounts start with one free video.</p>}</section>
    <section id="faq" className="pub-section faq"><h2>FAQ</h2>
      <details><summary>Do I need to install anything?</summary><p>No. Everything runs in your browser and in our cloud.</p></details>
      {yt ? <details><summary>Will it post videos without asking me?</summary><p>No. Posting always requires your approval. Optional automation is off by default.</p></details>
        : <details><summary>Do I have to connect my YouTube account?</summary><p>No. You download each finished video and upload it yourself in YouTube Studio, so FaceFree never needs access to your channel.</p></details>}
      <details><summary>Is the content AI-generated?</summary><p>The narration and some visuals are made with AI, and scripts are written with AI from collected sources. YouTube asks you to mark this kind of video as altered or synthetic content when you upload; we remind you how.</p></details>
      <details><summary>Should I fact-check the videos?</summary><p>Yes. Scripts are checked against their sources, but AI can still get things wrong. Watch every video before you post it.</p></details>
      <details><summary>Does it guarantee views or subscribers?</summary><p>No. Performance depends on many factors outside our control.</p></details>
      <details><summary>Can I delete my data?</summary><p>Yes, from Settings at any time. See the data deletion page.</p></details></section>
    <PublicFooter /></div>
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
        const r = await api('/api/auth/signup', { body: { email, password, workspaceName: ws, inviteCode: invite } })
        if (r.status === 'active') navigate('/app'); else setMsg(r.message)
      }
    } catch (e2) { setErr((e2 as Error).message) } finally { setBusy(false) }
  }
  return <div className="pub"><PublicNav /><div className="auth-card"><h1>{mode === 'login' ? 'Log in' : 'Create your account'}</h1>
    <form onSubmit={submit} className="form-stack">
      <label>Email<input type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
      <label>Password<input type="password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} minLength={mode === 'signup' ? 10 : undefined} value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
      {mode === 'signup' && <label>Workspace name<input value={ws} placeholder="e.g. Example Creator" onChange={(e) => setWs(e.target.value)} /></label>}
      {mode === 'signup' && cfg?.signupMode === 'invite_only' && <label>Invite code<input value={invite} onChange={(e) => setInvite(e.target.value)} required /></label>}
      {mode === 'signup' && cfg?.signupMode === 'approval' && <p className="muted">New accounts are reviewed before they can log in.</p>}
      {err && <div className="error-box">{err}</div>}{msg && <div className="ok-box">{msg}</div>}
      <button className="button primary" disabled={busy}>{busy && <LoaderCircle className="spin" size={14} />}{mode === 'login' ? 'Log in' : 'Create account'}</button>
    </form>
    {mode === 'login' ? <p className="muted"><Link to="/reset-password">Forgot password?</Link> · <Link to="/signup">Create an account</Link></p> : <p className="muted">By creating an account you agree to the <Link to="/terms">Terms (draft)</Link> and <Link to="/privacy">Privacy Policy (draft)</Link>.</p>}
  </div></div>
}

function VerifyEmail() {
  const [params] = useSearchParams()
  const [state, setState] = useState('Verifying…')
  useEffect(() => { api('/api/auth/verify-email', { body: { token: params.get('token') || '' } }).then(() => setState('Email verified. You can continue.')).catch((e) => setState((e as Error).message)) }, [])
  return <div className="pub"><PublicNav /><div className="auth-card"><h1>Email verification</h1><p>{state}</p><Link className="button primary" to="/app">Continue</Link></div></div>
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
  return <div className="pub"><PublicNav /><div className="auth-card"><h1>Reset password</h1><form onSubmit={submit} className="form-stack">
    {token ? <label>New password<input type="password" minLength={10} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
      : <label>Email<input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>}
    {err && <div className="error-box">{err}</div>}{msg && <div className="ok-box">{msg}</div>}<button className="button primary">{token ? 'Set new password' : 'Send reset link'}</button></form></div></div>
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
      ['The service', `FaceFree, operated by ${op}, turns topics you choose into finished explainer videos. During early access, features and limits can change and the service may sometimes be unavailable.`],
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
  return <div className="pub"><PublicNav /><article className="legal">{!legalReady(cfg) && <div className="draft-flag"><ShieldCheck size={15} /> DRAFT: operator name and contact email are not configured yet.</div>}<h1>{doc.title}</h1>
    {doc.sections.map(([h, p]) => <section key={h}><h2>{h}</h2><p>{p}</p></section>)}</article><PublicFooter /></div>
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
