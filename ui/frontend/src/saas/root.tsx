import { createContext, useContext, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { Link, Route, Routes, useNavigate, useSearchParams } from 'react-router-dom'
import { Check, Clapperboard, LoaderCircle, ShieldCheck } from 'lucide-react'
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
  return <header className="pub-nav"><Link to="/" className="brand"><span className="brand-mark"><Clapperboard size={18} /></span><span className="brand-name">YouTube<span>Factory</span></span></Link>
    <nav><a href="/#how">How it works</a><a href="/#features">Features</a><Link to="/pricing">Plans</Link><a href="/#faq">FAQ</a><Link to="/login">Log in</Link><Link className="button primary" to="/signup">Start / Sign up</Link></nav></header>
}

function PublicFooter() {
  return <footer className="pub-footer"><span>© YouTubeFactory</span><Link to="/privacy">Privacy (draft)</Link><Link to="/terms">Terms (draft)</Link><Link to="/data-deletion">Data deletion (draft)</Link><Link to="/contact">Contact</Link></footer>
}

export function PlanCards({ onChoose, current }: { onChoose?: (key: string) => void; current?: string }) {
  const cfg = useConfig()
  const plans = (cfg?.plans || []).filter((p: AnyRecord) => p.purchasable)
  return <div className="plan-grid">{plans.map((p: AnyRecord) => <div key={p.key} className={`plan-card ${current === p.key ? 'current' : ''}`}>
    <span className="eyebrow">{p.name.toUpperCase()}</span><b className="plan-price">{p.displayPrice}</b><p>{p.tagline}</p>
    <ul><li><Check size={13} /> {p.limits.videos_per_month} videos / month</li><li><Check size={13} /> {p.limits.connected_channels} channel{p.limits.connected_channels === 1 ? '' : 's'}</li>
      <li><Check size={13} /> {p.features.automation_enabled ? `Automation (beta), ${p.limits.automation_profiles} schedule${p.limits.automation_profiles === 1 ? '' : 's'}` : 'Manual generation (no automation)'}</li>
      <li><Check size={13} /> {p.features.advanced_analytics ? 'Advanced analytics' : 'Analytics'}</li><li><Check size={13} /> {p.limits.concurrent_jobs} video{p.limits.concurrent_jobs === 1 ? '' : 's'} generating at once</li></ul>
    {onChoose && <button className="button primary" disabled={current === p.key || !p.checkoutAvailable} onClick={() => onChoose(p.key)}>{current === p.key ? 'Current plan' : p.checkoutAvailable ? 'Choose' : 'Not available yet'}</button>}
  </div>)}</div>
}

function Landing({ focus }: { focus?: string }) {
  useEffect(() => { if (focus) document.getElementById(focus)?.scrollIntoView() }, [focus])
  return <div className="pub"><PublicNav />
    <section className="hero"><h1>Research-backed explainer videos, with you in control.</h1>
      <p>Pick a topic. YouTubeFactory researches it, writes a sourced script, adds narration and visuals, and renders the video. You review everything before anything is posted to your channel.</p>
      <div className="hero-actions"><Link className="button primary" to="/signup">Start / Sign up</Link><Link className="button" to="/login">Log in</Link></div>
      <small>Invite-only beta. Results depend on your topics and audience; we make no promises about views, subscribers or revenue.</small></section>
    <section id="how" className="pub-section"><h2>How it works</h2><ol className="how">
      <li><b>Pick or create a topic</b><span>Use your own ideas.</span></li><li><b>Generate</b><span>Research, script, narration, visuals and rendering run in the cloud.</span></li>
      <li><b>Review</b><span>Watch the result. Nothing posts automatically.</span></li><li><b>Post to your channel</b><span>Private, unlisted, public or scheduled.</span></li>
      <li><b>Monitor</b><span>Views, watch time and retention from the official YouTube APIs.</span></li></ol></section>
    <section id="features" className="pub-section"><h2>Features</h2><div className="feature-grid">
      <div><b>Evidence-checked scripts</b><p>Claims are tied to collected sources; weak evidence stops for your review.</p></div>
      <div><b>Your channel, your decision</b><p>Every upload needs your approval. Optional automation is off unless you turn it on.</p></div>
      <div><b>Multiple channels</b><p>Each channel keeps its own connection, settings and history.</p></div>
      <div><b>Analytics that explain</b><p>Observed patterns across your videos, with clear data-delay labels.</p></div></div></section>
    <section id="plans" className="pub-section"><h2>Plans</h2><p className="muted">Placeholder TEST pricing. Final prices are not decided.</p><PlanCards /></section>
    <section id="faq" className="pub-section faq"><h2>FAQ</h2>
      <details><summary>Do I need to install anything?</summary><p>No. Everything runs in your browser and in our cloud.</p></details>
      <details><summary>Will it post videos without asking me?</summary><p>No. Posting always requires your approval. Optional automation is off by default.</p></details>
      <details><summary>Does it guarantee views or subscribers?</summary><p>No. Performance depends on many factors outside our control.</p></details>
      <details><summary>Can I delete my data?</summary><p>Yes, from Settings. See the data deletion page (draft) for details.</p></details></section>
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

const LEGAL: Record<string, { title: string; sections: [string, string][] }> = {
  privacy: { title: 'Privacy Policy', sections: [
    ['What we collect', 'Account data (email, hashed password), workspace content you create (topics, scripts, videos), YouTube data obtained with your permission through Google APIs, billing status from Stripe (we do not store card numbers), and technical logs.'],
    ['How YouTube data is used', 'To publish videos you approve and to show analytics for your own channels. TO BE REVIEWED: alignment with the Google API Services User Data Policy, Limited Use requirements and YouTube API Services Terms.'],
    ['Retention', 'API-derived analytics are refreshed and deleted on a configurable schedule. Retention periods are TO BE DECIDED with legal review.'],
    ['Your choices', 'Disconnect YouTube or delete your workspace from Settings at any time.'],
    ['Contact', 'Support contact TO BE PROVIDED.']] },
  terms: { title: 'Terms of Service', sections: [
    ['Service', 'YouTubeFactory helps you create videos. You are responsible for reviewing and approving everything that is posted to your channels.'],
    ['No guarantees', 'We do not guarantee views, subscribers, revenue, monetization or platform approval.'],
    ['Acceptable use', 'TO BE DRAFTED with counsel (content policies, prohibited uses, YouTube Terms compliance).'],
    ['Billing', 'Subscriptions renew through Stripe until canceled. Refund policy TO BE DECIDED.'],
    ['Liability', 'TO BE DRAFTED with counsel.']] },
  'data-deletion': { title: 'Data deletion', sections: [
    ['Delete your workspace', 'Settings → Account → Delete workspace. You confirm with your password; deletion is scheduled after a short grace period during which you can cancel.'],
    ['What is deleted', 'Topics, generated videos and files, connected-channel credentials, analytics copies, automation settings, sessions and memberships.'],
    ['What is not deleted', 'Your YouTube channels and videos on YouTube are never deleted by us. Billing and audit records may be retained as required by law (TO BE CONFIRMED).'],
    ['Revoke Google access', 'You can also remove access at https://myaccount.google.com/permissions.']] },
  contact: { title: 'Contact', sections: [['Support', 'Support email TO BE PROVIDED before launch.'], ['Security reports', 'Security contact TO BE PROVIDED.']] },
}

function Legal({ kind }: { kind: string }) {
  const doc = LEGAL[kind]
  return <div className="pub"><PublicNav /><article className="legal"><div className="draft-flag"><ShieldCheck size={15} /> DRAFT: not reviewed by counsel; not in effect.</div><h1>{doc.title}</h1>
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
