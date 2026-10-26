import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Activity, AlertTriangle, ArrowRight, CalendarClock, Check, CheckCircle2, ChevronLeft, ChevronRight,
  Clock3, ExternalLink, Film, Gauge, History, Laptop, Layers3, LoaderCircle, Pause, Play, Plus,
  Power, RefreshCw, Settings2, ShieldAlert, ShieldCheck, SkipForward, Sparkles, Square, TerminalSquare,
  Upload, Video, WalletCards, WandSparkles, X, Youtube,
} from 'lucide-react'

type AnyRecord = Record<string, any>

const AUTO_PUBLISH_CONFIRM_TEXT =
  'I understand that eligible videos may be uploaded to YouTube without another manual confirmation.'

const WEEKDAYS = [
  { id: 'MON', label: 'Mon', full: 'Monday' },
  { id: 'TUE', label: 'Tue', full: 'Tuesday' },
  { id: 'WED', label: 'Wed', full: 'Wednesday' },
  { id: 'THU', label: 'Thu', full: 'Thursday' },
  { id: 'FRI', label: 'Fri', full: 'Friday' },
  { id: 'SAT', label: 'Sat', full: 'Saturday' },
  { id: 'SUN', label: 'Sun', full: 'Sunday' },
]

const TIMEZONES = [
  'America/Los_Angeles',
  'America/Denver',
  'America/Chicago',
  'America/New_York',
  'UTC',
  'Europe/London',
  'Europe/Berlin',
  'Europe/Amsterdam',
  'Asia/Tokyo',
  'Australia/Sydney',
]

// Phase 14: plain-language names; internal enum values appear only under Advanced.
export const MODE_LABELS: Record<string, string> = { MANUAL: 'Manual', ASSISTED: 'Assisted', FULL_AUTOMATION: 'Full Automation' }
export const STRATEGY_LABELS: Record<string, string> = {
  MANUAL_QUEUE: 'My topic list only', AUTO_DISCOVERY: 'Discovered topics', MIXED: 'Mixed (my topics first, then discovered)',
}

const WIZARD_STEPS = [
  'Choose Channel',
  'Automation Mode',
  'Schedule & Buffer',
  'Topic Source',
  'Approval Policy',
  'Budget Limits',
  'Publishing Behavior',
  'Review & Save',
]

async function apiGet(path: string) {
  const res = await fetch(path)
  const body = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`)
  return body
}

async function apiSend(path: string, method: 'POST' | 'PATCH' | 'DELETE', body: AnyRecord = {}) {
  const res = await fetch(path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`)
  window.dispatchEvent(new Event('factory-refresh'))
  return data
}

function money(val?: number | null) {
  return `$${Number(val || 0).toFixed(2)}`
}

function formatDateTime(value?: string | null) {
  if (!value) return '—'
  const d = new Date(value)
  if (Number.isNaN(d.valueOf())) return value
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  })
}

export function formatScheduleSummary(profile: AnyRecord): string {
  const sched = profile?.schedule || {}
  const domainLabel = (profile?.domain || 'automotive').replace(/_/g, ' ').replace(/\b\w/g, (c: string) => c.toUpperCase())
  const freq = sched.frequency_type || 'weekdays'
  let freqText = 'Every day'
  if (freq === 'weekdays') {
    const days = (sched.weekdays || ['MON', 'WED', 'FRI']).map(
      (d: string) => WEEKDAYS.find((w) => w.id === d)?.full || d,
    )
    freqText = `Every ${days.join(', ')}`
  } else if (freq === 'every_n_days') {
    freqText = `Every ${sched.every_n_days || 2} days`
  }
  const timeStr = sched.publish_time || '09:00'
  const tz = sched.timezone || 'America/Los_Angeles'
  const lead = sched.production_lead_hours ?? 24
  const buf = profile?.ready_buffer ?? 0
  return `${domainLabel} — ${freqText} at ${timeStr} ${tz} — Production starts ${lead}h before publish — Ready buffer: ${buf} video${buf === 1 ? '' : 's'}`
}

function defaultDraftProfile(channel?: AnyRecord): AnyRecord {
  return {
    name: channel?.title || 'Before You Replace It',
    channel_id: channel?.id || 'UCWlvSA0Pl8dR5vcouJv0l0g',
    channel_title: channel?.title || 'Before You Replace It',
    domain: (channel?.profileId || 'automotive').toLowerCase(),
    mode: 'ASSISTED',
    topic_strategy: 'MANUAL_QUEUE',
    schedule: {
      frequency_type: 'weekdays',
      weekdays: ['MON', 'WED', 'FRI'],
      every_n_days: 2,
      publish_time: '09:00',
      timezone: 'America/Los_Angeles',
      start_date: '',
      end_date: '',
      production_lead_hours: 24,
    },
    ready_buffer: 2,
    budgets: {
      max_spend_per_video: 1.0,
      max_spend_per_day: 2.0,
      max_spend_per_week: 5.0,
      min_remaining_lifetime_budget: 0.5,
    },
    visual_permissions: {
      allow_web_visuals: true,
      allow_ai_visuals: false,
    },
    gates: {
      auto_resolve_research_conflicts: false,
      auto_script_approval: false,
      stop_on_warning: true,
      auto_visual_approval: false,
      auto_ai_visual_approval: false,
      auto_render_acceptance: false,
      auto_publish: false,
      auto_publish_confirmation: '',
    },
    publishing: {
      publish_mode: 'EXACT_SCHEDULE',
      visibility: 'private',
      title_template: '{generated_title}',
      description_behavior: 'generated',
      description_template: '',
      default_tags: [],
    },
    missed_slot_policy: 'HOLD_FOR_NEXT_SLOT',
    failure_policy: 'STOP_ON_FAILURE',
    enabled: false,
  }
}

function AutomationStatusPill({ status }: { status: string }) {
  const norm = (status || 'OFF').toUpperCase()
  let tone = 'muted'
  if (norm === 'RUNNING' || norm === 'PUBLISHED' || norm === 'READY' || norm === 'INSTALLED' || norm === 'PROTECTED' || norm === 'ON') tone = 'green'
  else if (norm === 'WAITING' || norm === 'PLANNED' || norm === 'PRODUCTION_QUEUED' || norm === 'WAITING_FOR_PUBLISH') tone = 'blue'
  else if (norm.includes('REVIEW') || norm.includes('PAUSED') || norm === 'PREVIEW') tone = 'amber'
  else if (norm === 'BLOCKED' || norm === 'FAILED' || norm === 'MISSED' || norm === 'ERROR' || norm === 'NOT PROTECTED') tone = 'red'
  return (
    <span className={`auto-status-pill tone-${tone}`}>
      <i />
      {norm}
    </span>
  )
}

export function AutomationPage({ notify }: { notify: (t: { title: string; message?: string; type: 'success' | 'error' | 'info' }) => void }) {
  const [data, setData] = useState<AnyRecord | null>(null)
  const [channels, setChannels] = useState<AnyRecord[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [tab, setTab] = useState<'overview' | 'calendar' | 'log' | 'startup'>('overview')
  useEffect(() => {
    if (tab === 'startup') void loadStartup()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab])
  const [selectedProfileId, setSelectedProfileId] = useState<string>('')
  const [busyAction, setBusyAction] = useState<string>('')
  const [startup, setStartup] = useState<AnyRecord | null>(null)
  const [startupOpts, setStartupOpts] = useState({ runMinimized: true, wakeForAutomation: false, wakeTime: '07:30' })

  // Wizard state
  const [wizardOpen, setWizardOpen] = useState(false)
  const [wizardStep, setWizardStep] = useState(0)
  const [editingProfileId, setEditingProfileId] = useState<string | null>(null)
  const [draft, setDraft] = useState<AnyRecord>(() => defaultDraftProfile())
  const [confirmAutoPublishChecked, setConfirmAutoPublishChecked] = useState(false)

  const refresh = async () => {
    try {
      const [ov, chs] = await Promise.all([apiGet('/api/automation'), apiGet('/api/channels').catch(() => [])])
      setData(ov)
      setChannels(chs || [])
      if (!selectedProfileId && ov?.profiles?.length) {
        setSelectedProfileId(ov.profiles[0].id)
      }
      setError('')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void refresh()
    const handler = () => void refresh()
    window.addEventListener('factory-refresh', handler)
    const timer = window.setInterval(refresh, 15000)
    return () => {
      window.removeEventListener('factory-refresh', handler)
      window.clearInterval(timer)
    }
  }, [])

  const profiles: AnyRecord[] = data?.profiles || []
  const activeProfile = profiles.find((p) => p.id === selectedProfileId) || profiles[0] || null

  const openCreateWizard = (channel?: AnyRecord) => {
    const base = defaultDraftProfile(channel || channels[0])
    if (channel) base.ready_buffer = 0  // new-channel handoff: wait for the normal production time unless the user changes it
    setDraft(base)
    setEditingProfileId(null)
    setConfirmAutoPublishChecked(false)
    setWizardStep(0)
    setWizardOpen(true)
  }

  // Phase 15: /automation?channel=<id> opens the create wizard with that channel preselected (never enables anything).
  const [handoffDone, setHandoffDone] = useState(false)
  useEffect(() => {
    const wanted = new URLSearchParams(window.location.search).get('channel')
    if (!wanted || handoffDone || loading) return
    const ch = channels.find((c) => c.id === wanted)
    setHandoffDone(true)
    if (!ch) return
    const existing = profiles.find((p) => p.channel_id === wanted)
    if (existing) setSelectedProfileId(existing.id)
    else openCreateWizard(ch)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [channels, loading, handoffDone])

  const openEditWizard = (prof: AnyRecord) => {
    const copy = JSON.parse(JSON.stringify(prof))
    setDraft(copy)
    setEditingProfileId(prof.id)
    setConfirmAutoPublishChecked(
      Boolean(prof.gates?.auto_publish && prof.gates?.auto_publish_confirmation === AUTO_PUBLISH_CONFIRM_TEXT),
    )
    setWizardStep(0)
    setWizardOpen(true)
  }

  const runProfileControl = async (action: string, label: string) => {
    if (!activeProfile) return
    setBusyAction(action)
    try {
      await apiSend(`/api/automation/profiles/${activeProfile.id}/${action}`, 'POST')
      notify({ type: 'success', title: label, message: `Profile: ${activeProfile.name}` })
      await refresh()
    } catch (e) {
      notify({ type: 'error', title: `Could not ${label.toLowerCase()}`, message: (e as Error).message })
    } finally {
      setBusyAction('')
    }
  }

  const archiveProfile = async () => {
    if (!activeProfile) return
    const ok = window.confirm(
      `Delete / archive the automation profile "${activeProfile.name}"?\n\n` +
        'The profile is disabled and hidden. Its slot and event history is kept for audit. ' +
        'Projects, videos, publish history and queue items are NOT deleted.',
    )
    if (!ok) return
    setBusyAction('archive')
    try {
      await apiSend(`/api/automation/profiles/${activeProfile.id}`, 'DELETE')
      notify({ type: 'success', title: 'Automation archived', message: `Profile: ${activeProfile.name}` })
      setSelectedProfileId('')
      await refresh()
    } catch (e) {
      notify({ type: 'error', title: 'Could not archive automation', message: (e as Error).message })
    } finally {
      setBusyAction('')
    }
  }

  const saveWizardProfile = async () => {
    setBusyAction('save_profile')
    try {
      const payload = {
        ...draft,
        schedule: {
          ...draft.schedule,
          start_date: draft.schedule.start_date || null,
          end_date: draft.schedule.end_date || null,
        },
        gates: {
          ...draft.gates,
          auto_publish_confirmation:
            draft.gates.auto_publish && confirmAutoPublishChecked ? AUTO_PUBLISH_CONFIRM_TEXT : '',
        },
      }
      if (editingProfileId) {
        const saved = await apiSend(`/api/automation/profiles/${editingProfileId}`, 'PATCH', payload)
        setSelectedProfileId(saved.id)
        notify({ type: 'success', title: 'Automation profile updated', message: saved.name })
      } else {
        const saved = await apiSend('/api/automation/profiles', 'POST', payload)
        setSelectedProfileId(saved.id)
        notify({ type: 'success', title: 'Automation profile created', message: saved.name })
      }
      setWizardOpen(false)
      await refresh()
    } catch (e) {
      notify({ type: 'error', title: 'Could not save automation profile', message: (e as Error).message })
    } finally {
      setBusyAction('')
    }
  }

  const loadStartup = async () => {
    try {
      const res = await fetch('/api/automation/windows-startup')
      const body = await res.json().catch(() => ({}))
      if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`)
      setStartup(body)
      setStartupOpts({
        runMinimized: body.taskInstalled ? Boolean(body.taskRunMinimized) : Boolean(body.runMinimized ?? true),
        wakeForAutomation: Boolean(body.wakeForAutomation),
        wakeTime: body.wakeTime || '07:30',
      })
    } catch (e) {
      setStartup({ error: (e as Error).message })
    }
  }

  const applyStartup = async (enable: boolean) => {
    const question = enable
      ? `Install the Windows task "${startup?.taskName || 'YouTubeFactory Control Center'}" so YouTubeFactory starts after you log on?` +
        `\n\nRun minimized: ${startupOpts.runMinimized ? 'ON (no window)' : 'OFF (opens the Control Center)'}` +
        `\nWake PC for scheduled automation: ${startupOpts.wakeForAutomation ? `ON (daily at ${startupOpts.wakeTime})` : 'OFF'}` +
        '\n\nThe task contains no API keys or tokens.'
      : 'Remove the YouTubeFactory Windows startup task? YouTubeFactory will no longer start automatically after log on.'
    if (!window.confirm(question)) return
    setBusyAction('windows_startup')
    try {
      const body = await apiSend('/api/automation/windows-startup', 'POST', {
        startWithWindows: enable,
        runMinimized: startupOpts.runMinimized,
        wakeForAutomation: enable && startupOpts.wakeForAutomation,
        wakeTime: startupOpts.wakeTime,
        applyOsTask: true,
      })
      setStartup(body)
      const ok = enable ? body.taskStatus === 'Installed' : body.taskStatus === 'Not Installed'
      notify({
        type: ok ? 'success' : 'error',
        title: enable ? (ok ? 'Start With Windows enabled' : 'Windows task not verified') : ok ? 'Start With Windows disabled' : 'Windows task still present',
        message: `Windows task: ${body.taskStatus}${body.problems?.length ? ` (${body.problems.join(' ')})` : ''}`,
      })
    } catch (e) {
      notify({ type: 'error', title: 'Could not change Start With Windows', message: (e as Error).message })
    } finally {
      setBusyAction('')
    }
  }

  if (loading && !data) {
    return (
      <div className="loading">
        <LoaderCircle className="spin" size={18} /> Loading Automation…
      </div>
    )
  }

  const ov = data || {}
  const nextSlot = ov.nextPublishSlot
  const winStartup = ov.runtime?.windowsStartup || {}
  const lockInfo = startup?.runtime?.production_runtime_lock || {}
  const lockProtected = Boolean(lockInfo.held && lockInfo.scope === 'Production')

  return (
    <div className="page-stack">
      <div className="page-title-row">
        <div>
          <div className="eyebrow">SCHEDULED FULL AUTOMATION</div>
          <h1>Automation</h1>
          <p>Persistent schedule-driven production, policy gates, ready-video buffer, and publishing control.</p>
        </div>
        <div className="page-title-action">
          <button className="button secondary" onClick={refresh}>
            <RefreshCw size={15} /> Refresh
          </button>
          <button className="button primary" onClick={() => openCreateWizard()}>
            <Plus size={16} /> Create Automation
          </button>
        </div>
      </div>

      {error && (
        <div className="error-box">
          <AlertTriangle size={18} />
          <span>{error}</span>
          <button className="button secondary small" onClick={refresh}>
            Retry
          </button>
        </div>
      )}

      {/* Top Status Hero */}
      <section className="panel auto-hero-card">
        <div className="auto-hero-top">
          <div className="auto-hero-status">
            <span className="eyebrow">AUTOMATION STATUS</span>
            <div className="auto-hero-title-row">
              <AutomationStatusPill status={ov.status || 'OFF'} />
              {activeProfile && (
                <span className="auto-profile-badge">
                  <Youtube size={15} /> {activeProfile.channel_title} · <b>{MODE_LABELS[activeProfile.mode] || activeProfile.mode}</b>
                </span>
              )}
            </div>
            <p className="auto-next-action">{ov.nextAction}</p>
          </div>

          {activeProfile && (
            <div className="auto-controls-bar">
              {!activeProfile.enabled ? (
                <button
                  className="button primary"
                  disabled={Boolean(busyAction)}
                  onClick={() => runProfileControl('enable', 'Automation Enabled')}
                >
                  <Play size={15} /> Enable Automation
                </button>
              ) : activeProfile.paused ? (
                <button
                  className="button primary"
                  disabled={Boolean(busyAction)}
                  onClick={() => runProfileControl('resume', 'Automation Resumed')}
                >
                  <Play size={15} /> Resume
                </button>
              ) : (
                <button
                  className="button secondary"
                  disabled={Boolean(busyAction)}
                  onClick={() => runProfileControl('pause', 'Automation Paused')}
                >
                  <Pause size={15} /> Pause
                </button>
              )}

              <button
                className="button secondary"
                disabled={Boolean(busyAction) || !activeProfile.enabled || activeProfile.paused}
                onClick={() => runProfileControl('run-now', 'Immediate Run Triggered')}
                title={
                  !activeProfile.enabled
                    ? 'Profile is disabled. Enable it first.'
                    : activeProfile.paused
                      ? 'Profile is paused. Resume it first.'
                      : 'Evaluate the active profile and run the next due stage now'
                }
              >
                < Sparkles size={15} /> Run Now
              </button>
              <button
                className="button secondary"
                disabled={Boolean(busyAction) || !activeProfile.enabled}
                onClick={() => runProfileControl('skip-next', 'Skipped Next Slot')}
                title={!activeProfile.enabled ? 'Profile is disabled. Enable it first.' : 'Skip the next scheduled slot'}
              >
                <SkipForward size={15} /> Skip Next Slot
              </button>
              <button
                className="button secondary"
                disabled={Boolean(busyAction) || !activeProfile.enabled || activeProfile.pause_after_current}
                onClick={() => runProfileControl('pause-after-current', 'Set Pause After Current Job')}
              >
                <Clock3 size={15} /> {activeProfile.pause_after_current ? 'Pausing After Job…' : 'Pause After Current Job'}
              </button>
              {activeProfile.enabled && (
                <button
                  className="button secondary danger-text"
                  disabled={Boolean(busyAction)}
                  onClick={() => runProfileControl('stop', 'Automation Stopped')}
                >
                  <Square size={14} /> Stop Automation
                </button>
              )}
              <button className="button secondary" onClick={() => openEditWizard(activeProfile)}>
                <Settings2 size={15} /> Edit Schedule & Policy
              </button>
              <button className="button secondary danger-text" disabled={Boolean(busyAction)} onClick={archiveProfile}>
                <Square size={14} /> Delete / Archive Automation
              </button>
            </div>
          )}
        </div>

        {/* 10 Key Metrics Grid required by Section 1 */}
        <div className="auto-metrics-grid">
          <div className="auto-metric-box">
            <span>Next production run</span>
            <b>{formatDateTime(ov.nextProductionRun)}</b>
            <small>{activeProfile ? `Lead time: ${activeProfile.schedule?.production_lead_hours ?? 24}h` : 'No schedule active'}</small>
          </div>
          <div className="auto-metric-box">
            <span>Next publish slot</span>
            <b>{nextSlot ? nextSlot.scheduled_publish_local.slice(0, 16).replace('T', ' ') : '—'}</b>
            <small>{nextSlot ? `${nextSlot.timezone} (${nextSlot.status})` : 'No upcoming slot'}</small>
          </div>
          <div className="auto-metric-box">
            <span>Current automation project</span>
            <b>
              {ov.currentProject ? (
                <Link to={`/projects/${ov.currentProject}`} className="text-link">
                  {ov.currentProject}
                </Link>
              ) : (
                'Idle'
              )}
            </b>
            <small title={ov.runtime?.heavyJobReason || ''}>
              {ov.runtime?.heavyJobActive ? ov.runtime?.heavyJobReason || 'Heavy job running' : 'Single-heavy-job lock clear'}
            </small>
          </div>
          <div className="auto-metric-box">
            <span>Ready-video inventory</span>
            <b>{ov.readyInventoryCount ?? 0} ready</b>
            <small>Target buffer: {activeProfile?.ready_buffer ?? 0} ahead of schedule</small>
          </div>
          <div className="auto-metric-box">
            <span>Scheduled / Completed this week</span>
            <b>
              {ov.videosScheduledThisWeek ?? 0} scheduled · {ov.videosCompletedThisWeek ?? 0} published
            </b>
            <small>Current Monday–Sunday window</small>
          </div>
          <div className="auto-metric-box">
            <span>Weekly / Lifetime spend</span>
            <b>
              {money(ov.weeklySpend)} wk · {money(ov.lifetimeSpend)} total
            </b>
            <small>{ov.lifetimeCap ? `${money(ov.remainingLifetimeBudget)} left of ${money(ov.lifetimeCap)} cap` : 'Authoritative ledger'}</small>
          </div>
        </div>

        <div className="auto-last-action-bar">
          <div>
            <span>Last action:</span> <b>{ov.lastAction}</b>{' '}
            {ov.lastActionAt && <small>({formatDateTime(ov.lastActionAt)})</small>}
          </div>
          <div>
            <span>Runtime:</span>{' '}
            <small>
              Backend {ov.runtime?.backendRunning ? 'Online' : 'Offline'} · Scheduler{' '}
              {ov.runtime?.schedulerActive ? 'Active' : 'Stopped'} · Automation DB: {ov.runtime?.automationDb || 'Unknown'} · Start With
              Windows:{' '}
              {winStartup.startWithWindows ? 'On (preference)' : 'Off'}
            </small>
          </div>
        </div>
      </section>

      {/* Navigation Tabs */}
      <div className="auto-tabs">
        <button className={tab === 'overview' ? 'active' : ''} onClick={() => setTab('overview')}>
          <Layers3 size={15} /> Profiles & Buffer ({profiles.length})
        </button>
        <button className={tab === 'calendar' ? 'active' : ''} onClick={() => setTab('calendar')}>
          <CalendarClock size={15} /> Schedule Calendar ({(ov.upcomingSlots || []).length})
        </button>
        <button className={tab === 'log' ? 'active' : ''} onClick={() => setTab('log')}>
          <History size={15} /> Automation Audit Log ({(ov.recentEvents || []).length})
        </button>
        <button className={tab === 'startup' ? 'active' : ''} onClick={() => setTab('startup')}>
          <Laptop size={15} /> Windows Startup & Runtime
        </button>
      </div>

      {/* TAB 1: OVERVIEW & PROFILES */}
      {tab === 'overview' && (
        <div className="auto-overview-grid">
          <section className="panel">
            <div className="section-title">
              <div>
                <h2>Channel Automation Profiles</h2>
                <span>Each channel has its own schedule, topic strategy, approval policy, and budget caps.</span>
              </div>
              <button className="button secondary small" onClick={() => openCreateWizard()}>
                <Plus size={14} /> New Profile
              </button>
            </div>

            {profiles.length === 0 ? (
              <div className="empty-state">
                <CalendarClock size={26} />
                <b>No automation profiles configured yet</b>
                <p>
                  Create a schedule for <b>Before You Replace It</b> (or another channel) to automate production while
                  keeping full control over approvals and budgets.
                </p>
                <button className="button primary" onClick={() => openCreateWizard()}>
                  <Plus size={16} /> Create Automation Profile
                </button>
              </div>
            ) : (
              <div className="auto-profile-list">
                {profiles.map((prof) => {
                  const isSelected = prof.id === activeProfile?.id
                  return (
                    <div
                      key={prof.id}
                      className={`auto-profile-card ${isSelected ? 'selected' : ''}`}
                      onClick={() => setSelectedProfileId(prof.id)}
                    >
                      <div className="auto-profile-card-head">
                        <div>
                          <h3>{prof.name}</h3>
                          <span className="auto-sub">
                            {prof.channel_title} (<code>{prof.channel_id}</code>) · Domain: <b>{prof.domain}</b>
                          </span>
                        </div>
                        <div className="auto-badges">
                          <AutomationStatusPill
                            status={!prof.enabled ? 'OFF' : prof.paused ? 'PAUSED' : 'WAITING'}
                          />
                          <span className="pill-tag">{prof.mode.replace(/_/g, ' ')}</span>
                        </div>
                      </div>

                      <div className="auto-schedule-summary-banner">
                        <CalendarClock size={15} />
                        <span>{formatScheduleSummary(prof)}</span>
                      </div>

                      <div className="auto-policy-chips">
                        <span className={prof.gates?.auto_resolve_research_conflicts ? 'chip-on' : 'chip-off'}>
                          Research Conflicts: {prof.gates?.auto_resolve_research_conflicts ? 'AUTO (Exclude)' : 'OFF (Human)'}
                        </span>
                        <span className={prof.gates?.auto_script_approval ? 'chip-on' : 'chip-off'}>
                          Script Auto-Approve: {prof.gates?.auto_script_approval ? 'ON' : 'OFF (Human)'}
                        </span>
                        <span className={prof.gates?.auto_visual_approval ? 'chip-on' : 'chip-off'}>
                          Web Visual Auto-Approve: {prof.gates?.auto_visual_approval ? 'ON' : 'OFF (Human)'}
                        </span>
                        <span className={prof.gates?.auto_ai_visual_approval ? 'chip-on' : 'chip-off'}>
                          AI Image Auto-Approve: {prof.gates?.auto_ai_visual_approval ? 'ON' : 'OFF (Human)'}
                        </span>
                        <span className={prof.gates?.auto_render_acceptance ? 'chip-on' : 'chip-off'}>
                          Render Auto-Accept: {prof.gates?.auto_render_acceptance ? 'ON' : 'OFF (Human)'}
                        </span>
                        <span className={prof.gates?.auto_publish ? 'chip-warn' : 'chip-off'}>
                          Auto Publish: {prof.gates?.auto_publish ? `ON (${prof.publishing?.visibility})` : 'OFF (Manual)'}
                        </span>
                      </div>

                      <div className="auto-profile-card-foot">
                        <small>{prof.status_reason}</small>
                        <div className="auto-card-actions" onClick={(e) => e.stopPropagation()}>
                          <button className="button secondary small" onClick={() => openEditWizard(prof)}>
                            Configure
                          </button>
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </section>

          <section className="panel">
            <div className="section-title">
              <div>
                <h2>Ready-Video Buffer Inventory</h2>
                <span>Accepted, unpublished automation videos ready for upcoming publish slots.</span>
              </div>
            </div>
            {(ov.readyInventory || []).length === 0 ? (
              <div className="empty-state compact">
                <Film size={20} />
                <b>No automation buffer videos queued</b>
                <p>
                  Existing manual projects (such as the accepted brake video) remain untouched unless explicitly assigned.
                </p>
              </div>
            ) : (
              <div className="auto-inventory-list">
                {(ov.readyInventory || []).map((item: AnyRecord) => (
                  <div key={item.slug} className="auto-inventory-row">
                    <div>
                      <Link to={`/projects/${item.slug}`} className="text-link">
                        <b>{item.title}</b>
                      </Link>
                      <small>Accepted {formatDateTime(item.acceptedAt)}</small>
                    </div>
                    <AutomationStatusPill status={item.eligible ? 'READY' : 'BLOCKED'} />
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>
      )}

      {/* TAB 2: CALENDAR & UPCOMING SLOTS */}
      {tab === 'calendar' && (
        <section className="panel">
          <div className="section-title">
            <div>
              <h2>Upcoming Scheduled Slots</h2>
              <span>Deterministic timezone-aware production & publish schedule stored in SQLite.</span>
            </div>
          </div>

          {(ov.previewSlots || []).length > 0 && (
            <p className="auto-sub">
              PREVIEW rows show when a disabled or paused profile would run. They are calculated on the fly and are not scheduled or
              stored. Only an enabled profile has real slots.
            </p>
          )}
          {[...(ov.upcomingSlots || []), ...(ov.previewSlots || [])].length === 0 ? (
            <div className="empty-state">
              <CalendarClock size={24} />
              <b>No upcoming slots materialized</b>
              <p>Enable an automation profile to generate its upcoming production and publish slots.</p>
            </div>
          ) : (
            <div className="auto-slots-table-wrap">
              <table className="auto-table">
                <thead>
                  <tr>
                    <th>Slot ID</th>
                    <th>Publish Slot (Local)</th>
                    <th>Production Start (UTC)</th>
                    <th>Assigned Project</th>
                    <th>Status</th>
                    <th>Notes / Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {[...(ov.upcomingSlots || []), ...(ov.previewSlots || [])].map((slot: AnyRecord) => (
                    <tr key={`${slot.preview ? 'preview-' : ''}${slot.id}`} className={slot.preview ? 'auto-preview-row' : undefined}>
                      <td>
                        <code>{slot.id}</code>
                      </td>
                      <td>
                        <b>{slot.scheduled_publish_local.slice(0, 16).replace('T', ' ')}</b>
                        <div className="auto-sub">{slot.timezone}</div>
                      </td>
                      <td>{formatDateTime(slot.production_start_utc)}</td>
                      <td>
                        {slot.assigned_project ? (
                          <Link to={`/projects/${slot.assigned_project}`} className="text-link">
                            {slot.assigned_project}
                          </Link>
                        ) : slot.queue_item_id ? (
                          <span>Queue #{slot.queue_item_id}</span>
                        ) : (
                          <span className="auto-sub">Unassigned</span>
                        )}
                      </td>
                      <td>
                        <AutomationStatusPill status={slot.status} />
                      </td>
                      <td>
                        <small>{slot.reason || '—'}</small>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {/* TAB 3: AUDIT LOG */}
      {tab === 'log' && (
        <section className="panel">
          <div className="section-title">
            <div>
              <h2>Automation Audit Log</h2>
              <span>Every automated topic selection, approval gate decision, budget pause, and publish event.</span>
            </div>
          </div>

          {(ov.recentEvents || []).length === 0 ? (
            <div className="empty-state">
              <History size={22} />
              <b>No automation events logged yet</b>
            </div>
          ) : (
            <div className="auto-log-list">
              {(ov.recentEvents || []).map((ev: AnyRecord) => (
                <div key={ev.id} className="auto-log-row">
                  <div className="auto-log-meta">
                    <AutomationStatusPill status={ev.status} />
                    <b>{ev.event_type}</b>
                    <span>by {ev.actor}</span>
                    <small>{formatDateTime(ev.timestamp)}</small>
                  </div>
                  <div className="auto-log-msg">{ev.message}</div>
                  {(ev.project_slug || ev.slot_id) && (
                    <div className="auto-log-links">
                      {ev.project_slug && (
                        <Link to={`/projects/${ev.project_slug}`} className="text-link">
                          Project: {ev.project_slug}
                        </Link>
                      )}
                      {ev.slot_id && <code>Slot: {ev.slot_id}</code>}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* TAB 4: WINDOWS STARTUP & RUNTIME */}
      {tab === 'startup' && (
        <section className="panel">
          <div className="section-title">
            <div>
              <h2>Local Runtime & Windows Startup</h2>
              <span>Automation runs locally inside the YouTubeFactory Control Center backend.</span>
            </div>
            <button className="button secondary small" onClick={() => void loadStartup()}>
              <RefreshCw size={14} /> Check again
            </button>
          </div>

          <div className="auto-startup-callout">
            <ShieldCheck size={18} />
            <div>
              <b>{startup?.availabilityNote || 'Scheduled automation runs only while this PC and YouTubeFactory are available.'}</b>
              <p>
                Nothing runs while the PC is off, and nothing runs before you log on. Missed slots are handled by each profile's Missed Slot
                Policy the next time the backend starts.
              </p>
            </div>
          </div>

          {startup?.error && <p className="danger-text">Could not read the startup status: {startup.error}</p>}

          <div className="setting-row">
            <div>
              <b>Backend</b>
              <small>Local FastAPI server (127.0.0.1:8765)</small>
            </div>
            <AutomationStatusPill status={startup?.runtime?.backend_running ?? ov.runtime?.backendRunning ? 'RUNNING' : 'OFF'} />
          </div>

          <div className="setting-row">
            <div>
              <b>Scheduler</b>
              <small>
                Evaluates schedules every 30 seconds · {startup?.runtime?.scheduler_thread_count ?? ov.runtime?.schedulerThreadCount ?? 0} scheduler
                thread(s) · Automation DB: {startup?.runtime?.automation_db_path_classification || ov.runtime?.automationDb || 'Unknown'}
              </small>
            </div>
            <AutomationStatusPill status={startup?.runtime?.scheduler_running ?? ov.runtime?.schedulerActive ? 'RUNNING' : 'PAUSED'} />
          </div>

          <div className="setting-row">
            <div>
              <b>Runtime lock</b>
              <small>
                {lockProtected
                  ? `Only this backend can run the production scheduler.${lockInfo.stale_recovered ? ' (Recovered the lock left by a backend that stopped unexpectedly.)' : ''}`
                  : 'This backend does not hold the production runtime lock.'}
              </small>
            </div>
            <AutomationStatusPill status={lockProtected ? 'PROTECTED' : 'NOT PROTECTED'} />
          </div>

          <div className="setting-row">
            <div>
              <b>Start With Windows (saved preference)</b>
              <small>What you last chose. The Windows task below is checked separately.</small>
            </div>
            <AutomationStatusPill status={startup?.startWithWindows ? 'ON' : 'OFF'} />
          </div>

          <div className="setting-row">
            <div>
              <b>Windows task</b>
              <small>
                "{startup?.taskName || 'YouTubeFactory Control Center'}" in Task Scheduler (at log on of the current user)
                {startup?.taskInstalled ? ` · run minimized ${startup.taskRunMinimized ? 'ON' : 'OFF'} · wake ${startup.taskWakeToRun ? `ON (${startup.taskWakeTime})` : 'OFF'}` : ''}
              </small>
              {(startup?.problems || []).map((p: string) => (
                <small key={p} className="danger-text">
                  {p}
                </small>
              ))}
              {startup && startup.preferenceMatchesTask === false && (
                <small className="danger-text">The saved preference and the installed Windows task disagree. Use Enable or Disable below.</small>
              )}
            </div>
            <AutomationStatusPill status={(startup?.taskStatus || 'Unknown').toUpperCase()} />
          </div>

          <div className="setting-row">
            <div>
              <b>Run Minimized</b>
              <small>ON: starts silently in the background (no window). OFF: opens the Control Center in your browser after log on.</small>
            </div>
            <label className="auto-toggle">
              <input
                type="checkbox"
                checked={startupOpts.runMinimized}
                disabled={busyAction === 'windows_startup'}
                onChange={(e) => setStartupOpts({ ...startupOpts, runMinimized: e.target.checked })}
              />
              <span>{startupOpts.runMinimized ? 'ON' : 'OFF'}</span>
            </label>
          </div>

          <div className="setting-row">
            <div>
              <b>Wake PC for scheduled automation (optional)</b>
              <small>
                Off by default. When ON, the task also runs daily at the chosen time and asks Windows to wake the PC from sleep. It cannot
                start a PC that is shut down, and Windows must allow wake timers.
              </small>
            </div>
            <label className="auto-toggle">
              <input
                type="checkbox"
                checked={startupOpts.wakeForAutomation}
                disabled={busyAction === 'windows_startup'}
                onChange={(e) => setStartupOpts({ ...startupOpts, wakeForAutomation: e.target.checked })}
              />
              <span>{startupOpts.wakeForAutomation ? 'ON' : 'OFF'}</span>
            </label>
            {startupOpts.wakeForAutomation && (
              <input
                type="time"
                value={startupOpts.wakeTime}
                disabled={busyAction === 'windows_startup'}
                onChange={(e) => setStartupOpts({ ...startupOpts, wakeTime: e.target.value })}
              />
            )}
          </div>

          <div className="auto-controls-bar">
            <button className="button primary" disabled={busyAction === 'windows_startup'} onClick={() => void applyStartup(true)}>
              <Play size={15} /> {startup?.taskInstalled ? 'Re-apply Start With Windows' : 'Enable Start With Windows'}
            </button>
            <button
              className="button secondary danger-text"
              disabled={busyAction === 'windows_startup' || (!startup?.taskInstalled && !startup?.startWithWindows)}
              onClick={() => void applyStartup(false)}
            >
              <Square size={14} /> Disable Start With Windows
            </button>
          </div>
        </section>
      )}

      {/* 8-STEP CREATE / EDIT AUTOMATION WIZARD MODAL */}
      {wizardOpen && (
        <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && setWizardOpen(false)}>
          <div className="modal wide" role="dialog" aria-modal="true">
            <div className="modal-head">
              <div>
                <h2>{editingProfileId ? `Edit Automation: ${draft.name}` : 'Create Automation Schedule'}</h2>
                <p>
                  Step {wizardStep + 1} of {WIZARD_STEPS.length}: {WIZARD_STEPS[wizardStep]}
                </p>
              </div>
              <button className="icon-button" onClick={() => setWizardOpen(false)} aria-label="Close">
                <X size={19} />
              </button>
            </div>

            <div className="auto-wizard-steps-bar">
              {WIZARD_STEPS.map((st, idx) => (
                <button
                  key={st}
                  type="button"
                  className={`auto-wiz-step ${idx === wizardStep ? 'active' : idx < wizardStep ? 'done' : ''}`}
                  onClick={() => setWizardStep(idx)}
                >
                  <span>{idx + 1}</span>
                  <small>{st}</small>
                </button>
              ))}
            </div>

            <div className="modal-content auto-wizard-body">
              {/* STEP 1: CHOOSE CHANNEL */}
              {wizardStep === 0 && (
                <div className="form-stack">
                  <label>
                    Profile Name
                    <input
                      value={draft.name}
                      onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                      placeholder="e.g. Before You Replace It — MWF Schedule"
                    />
                  </label>
                  <label>
                    Target YouTube Channel
                    <select
                      value={draft.channel_id}
                      onChange={(e) => {
                        const found = channels.find((c) => c.id === e.target.value)
                        setDraft({
                          ...draft,
                          channel_id: e.target.value,
                          channel_title: found?.title || draft.channel_title,
                          domain: (found?.profileId || draft.domain || 'automotive').toLowerCase(),
                        })
                      }}
                    >
                      {channels.length > 0 ? (
                        channels.map((ch) => (
                          <option key={`${ch.id}-${ch.profileId}`} value={ch.id}>
                            {ch.title} ({ch.id}) — {ch.profile}
                          </option>
                        ))
                      ) : (
                        <option value="UCWlvSA0Pl8dR5vcouJv0l0g">
                          Before You Replace It (UCWlvSA0Pl8dR5vcouJv0l0g) — Automotive
                        </option>
                      )}
                    </select>
                  </label>
                  <label>
                    Content Domain Profile
                    <select
                      value={draft.domain}
                      onChange={(e) => setDraft({ ...draft, domain: e.target.value })}
                    >
                      <option value="automotive">Automotive (Before You Replace It)</option>
                      <option value="technology">Technology</option>
                      <option value="science">Science</option>
                      <option value="home_repair">Home Repair</option>
                      <option value="personal_finance">Personal Finance</option>
                    </select>
                  </label>
                </div>
              )}

              {/* STEP 2: CHOOSE AUTOMATION MODE */}
              {wizardStep === 1 && (
                <div className="auto-mode-cards">
                  {[
                    {
                      id: 'MANUAL',
                      title: 'Manual',
                      desc: 'Schedule slots are tracked on the calendar, but every production step, review, and upload is triggered manually.',
                    },
                    {
                      id: 'ASSISTED',
                      title: 'Assisted (Recommended)',
                      desc: 'Build videos automatically, but stop when human review is needed.',
                    },
                    {
                      id: 'FULL_AUTOMATION',
                      title: 'Full Automation',
                      desc: 'Create, review according to your policy, and optionally publish videos automatically.',
                    },
                  ].map((m) => (
                    <label
                      key={m.id}
                      className={`auto-choice-card ${draft.mode === m.id ? 'selected' : ''}`}
                      onClick={() => setDraft({ ...draft, mode: m.id })}
                    >
                      <input
                        type="radio"
                        name="auto_mode"
                        checked={draft.mode === m.id}
                        onChange={() => setDraft({ ...draft, mode: m.id })}
                      />
                      <div>
                        <b>{m.title}</b>
                        <p>{m.desc}</p>
                      </div>
                    </label>
                  ))}
                </div>
              )}

              {/* STEP 3: VISUAL SCHEDULE EDITOR & BUFFER */}
              {wizardStep === 2 && (
                <div className="form-stack">
                  <div className="auto-schedule-summary-banner">
                    <CalendarClock size={16} />
                    <b>{formatScheduleSummary(draft)}</b>
                  </div>

                  <label>
                    Publish Frequency
                    <select
                      value={draft.schedule.frequency_type}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          schedule: { ...draft.schedule, frequency_type: e.target.value },
                        })
                      }
                    >
                      <option value="weekdays">Specific weekdays (e.g., Mon / Wed / Fri)</option>
                      <option value="daily">Daily</option>
                      <option value="every_n_days">Every N days</option>
                    </select>
                  </label>

                  {draft.schedule.frequency_type === 'weekdays' && (
                    <div>
                      <span className="field-label">Days of Week</span>
                      <div className="auto-weekday-pills">
                        {WEEKDAYS.map((w) => {
                          const active = (draft.schedule.weekdays || []).includes(w.id)
                          return (
                            <button
                              key={w.id}
                              type="button"
                              className={`weekday-pill ${active ? 'active' : ''}`}
                              onClick={() => {
                                const cur: string[] = draft.schedule.weekdays || []
                                const next = active ? cur.filter((x) => x !== w.id) : [...cur, w.id]
                                if (next.length > 0) {
                                  setDraft({
                                    ...draft,
                                    schedule: { ...draft.schedule, weekdays: next },
                                  })
                                }
                              }}
                            >
                              {w.label}
                            </button>
                          )
                        })}
                      </div>
                    </div>
                  )}

                  {draft.schedule.frequency_type === 'every_n_days' && (
                    <label>
                      Interval (Every N Days)
                      <input
                        type="number"
                        min={1}
                        max={90}
                        value={draft.schedule.every_n_days}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            schedule: { ...draft.schedule, every_n_days: Number(e.target.value) || 2 },
                          })
                        }
                      />
                    </label>
                  )}

                  <div className="auto-form-row">
                    <label>
                      Publish Time (24h Local)
                      <input
                        type="time"
                        value={draft.schedule.publish_time}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            schedule: { ...draft.schedule, publish_time: e.target.value || '09:00' },
                          })
                        }
                      />
                    </label>
                    <label>
                      Timezone (IANA)
                      <select
                        value={draft.schedule.timezone}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            schedule: { ...draft.schedule, timezone: e.target.value },
                          })
                        }
                      >
                        {TIMEZONES.map((tz) => (
                          <option key={tz} value={tz}>
                            {tz}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>

                  <div className="auto-form-row">
                    <label>
                      Production begins (hours before each publish time)
                      <input
                        type="number"
                        min={0}
                        max={168}
                        value={draft.schedule.production_lead_hours}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            schedule: {
                              ...draft.schedule,
                              production_lead_hours: Math.max(0, Number(e.target.value) || 0),
                            },
                          })
                        }
                      />
                    </label>
                    <label>
                      Maintain ready videos (made ahead of schedule)
                      <input
                        type="number"
                        min={0}
                        max={10}
                        value={draft.ready_buffer}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            ready_buffer: Math.max(0, Number(e.target.value) || 0),
                          })
                        }
                      />
                    </label>
                  </div>
                  {draft.ready_buffer > 0 && (
                    <div className="auto-inline-note">
                      <AlertTriangle size={14} /> With {draft.ready_buffer} ready video{draft.ready_buffer === 1 ? '' : 's'} to maintain, production of
                      the next video starts at the first scheduler check after you enable this automation (within about a minute), not{' '}
                      {draft.schedule.production_lead_hours} hours before its publish time. Choose 0 to always wait for the normal production time.
                    </div>
                  )}
                </div>
              )}

              {/* STEP 4: TOPIC SOURCE */}
              {wizardStep === 3 && (
                <div className="auto-mode-cards">
                  {[
                    {
                      id: 'MANUAL_QUEUE',
                      title: 'Manual Queue Only',
                      desc: 'Uses only human-queued ideas from the existing Queue. If the queue is empty, Automation pauses cleanly with reason "Queue Empty".',
                    },
                    {
                      id: 'MIXED',
                      title: 'Mixed (Queue First, Then Auto Discovery)',
                      desc: 'Uses queued ideas first. When the queue is empty, runs the existing Phase 3 Topic Discovery engine and excludes duplicates.',
                    },
                    {
                      id: 'AUTO_DISCOVERY',
                      title: 'Auto Topic Discovery',
                      desc: 'Automatically selects top-ranked evergreen topics from the existing discovery engine while excluding existing projects and published history.',
                    },
                  ].map((ts) => (
                    <label
                      key={ts.id}
                      className={`auto-choice-card ${draft.topic_strategy === ts.id ? 'selected' : ''}`}
                      onClick={() => setDraft({ ...draft, topic_strategy: ts.id })}
                    >
                      <input
                        type="radio"
                        name="topic_strategy"
                        checked={draft.topic_strategy === ts.id}
                        onChange={() => setDraft({ ...draft, topic_strategy: ts.id })}
                      />
                      <div>
                        <b>{ts.title}</b>
                        <p>{ts.desc}</p>
                      </div>
                    </label>
                  ))}
                </div>
              )}

              {/* STEP 5: REVIEW & APPROVAL POLICY */}
              {wizardStep === 4 && (
                <div className="form-stack">
                  {draft.mode !== 'FULL_AUTOMATION' && (
                    <div className="form-hint">
                      <ShieldCheck size={16} /> In <b>{MODE_LABELS[draft.mode] || draft.mode}</b> mode, automated script, visual and
                      render approvals are disabled so a human reviews every script, visual package, and render. Switch to Full
                      Automation in Step 2 to enable those gate policies.
                    </div>
                  )}

                  <label className="auto-check-row">
                    <input
                      type="checkbox"
                      disabled={draft.mode === 'MANUAL'}
                      checked={Boolean(draft.gates.auto_resolve_research_conflicts)}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          gates: { ...draft.gates, auto_resolve_research_conflicts: e.target.checked },
                        })
                      }
                    />
                    <div>
                      <b>Auto-Resolve Research Conflicts</b>
                      <small>
                        When research finds two claims that conflict, keep both out of the script and continue instead of
                        waiting for you to review them. Available in Assisted and Full Automation; the decision is logged in
                        the project's <code>conflict_resolutions.json</code>. Script review is unaffected.
                      </small>
                    </div>
                  </label>

                  <label className="auto-check-row">
                    <input
                      type="checkbox"
                      disabled={draft.mode !== 'FULL_AUTOMATION'}
                      checked={Boolean(draft.gates.auto_script_approval)}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          gates: { ...draft.gates, auto_script_approval: e.target.checked },
                        })
                      }
                    />
                    <div>
                      <b>Auto Script Approval</b>
                      <small>
                        Approves scripts as <code>YouTubeFactory Automation</code> only when 0 blocking flags, coverage
                        matrix ready, 0 conflicts, and target length checks pass.
                      </small>
                    </div>
                  </label>

                  <label className="auto-check-row">
                    <input
                      type="checkbox"
                      checked={Boolean(draft.gates.stop_on_warning)}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          gates: { ...draft.gates, stop_on_warning: e.target.checked },
                        })
                      }
                    />
                    <div>
                      <b>Stop On Any Warning (Recommended)</b>
                      <small>If any script or QC warning is raised, pause for human review instead of auto-approving.</small>
                    </div>
                  </label>

                  <label className="auto-check-row">
                    <input
                      type="checkbox"
                      disabled={draft.mode !== 'FULL_AUTOMATION'}
                      checked={Boolean(draft.gates.auto_visual_approval)}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          gates: { ...draft.gates, auto_visual_approval: e.target.checked },
                        })
                      }
                    />
                    <div>
                      <b>Auto Visual Approval (Web / Stock Assets)</b>
                      <small>
                        Requires valid license, provenance, narration match, and zero logo/damage/confuser flags.
                      </small>
                    </div>
                  </label>

                  <label className="auto-check-row">
                    <input
                      type="checkbox"
                      disabled={draft.mode !== 'FULL_AUTOMATION'}
                      checked={Boolean(draft.gates.auto_ai_visual_approval)}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          visual_permissions: {
                            ...draft.visual_permissions,
                            allow_ai_visuals: e.target.checked ? true : draft.visual_permissions.allow_ai_visuals,
                          },
                          gates: { ...draft.gates, auto_ai_visual_approval: e.target.checked },
                        })
                      }
                    />
                    <div>
                      <b>Auto AI Visual Approval (Separate Explicit Toggle)</b>
                      <small>
                        Default OFF. Technically sensitive mechanical/cutaway AI images still pause for human review.
                      </small>
                    </div>
                  </label>

                  <label className="auto-check-row">
                    <input
                      type="checkbox"
                      disabled={draft.mode !== 'FULL_AUTOMATION'}
                      checked={Boolean(draft.gates.auto_render_acceptance)}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          gates: { ...draft.gates, auto_render_acceptance: e.target.checked },
                        })
                      }
                    />
                    <div>
                      <b>Auto Render Acceptance</b>
                      <small>
                        Accepts renders only when Render QC, Audio QC, visual package hashes, and duration bounds pass.
                      </small>
                    </div>
                  </label>

                  <label>
                    Failure Policy
                    <select
                      value={draft.failure_policy}
                      onChange={(e) => setDraft({ ...draft, failure_policy: e.target.value })}
                    >
                      <option value="STOP_ON_FAILURE">Stop On Failure (Default — pause profile and alert)</option>
                      <option value="SKIP_FAILED_PROJECT_AND_CONTINUE">
                        Skip Failed Project and Continue Next Slot
                      </option>
                    </select>
                  </label>
                </div>
              )}

              {/* STEP 6: BUDGET LIMITS */}
              {wizardStep === 5 && (
                <div className="form-stack">
                  <div className="auto-form-row">
                    <label>
                      Max Spend Per Video (USD)
                      <input
                        type="number"
                        step="0.05"
                        min="0"
                        value={draft.budgets.max_spend_per_video}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            budgets: { ...draft.budgets, max_spend_per_video: Number(e.target.value) || 0 },
                          })
                        }
                      />
                    </label>
                    <label>
                      Max Spend Per Day (USD)
                      <input
                        type="number"
                        step="0.10"
                        min="0"
                        value={draft.budgets.max_spend_per_day}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            budgets: { ...draft.budgets, max_spend_per_day: Number(e.target.value) || 0 },
                          })
                        }
                      />
                    </label>
                  </div>
                  <div className="auto-form-row">
                    <label>
                      Max Spend Per Week (USD)
                      <input
                        type="number"
                        step="0.25"
                        min="0"
                        value={draft.budgets.max_spend_per_week}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            budgets: { ...draft.budgets, max_spend_per_week: Number(e.target.value) || 0 },
                          })
                        }
                      />
                    </label>
                    <label>
                      Minimum Remaining Lifetime Budget (USD)
                      <input
                        type="number"
                        step="0.10"
                        min="0"
                        value={draft.budgets.min_remaining_lifetime_budget}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            budgets: {
                              ...draft.budgets,
                              min_remaining_lifetime_budget: Number(e.target.value) || 0,
                            },
                          })
                        }
                      />
                    </label>
                  </div>
                  <div className="form-hint">
                    <WalletCards size={15} /> Reaching any budget limit immediately pauses Automation with status{' '}
                    <b>BUDGET PAUSED</b>. The global factory lifetime cap ({money(ov.lifetimeCap)}) remains authoritative.
                  </div>
                </div>
              )}

              {/* STEP 7: PUBLISHING BEHAVIOR */}
              {wizardStep === 6 && (
                <div className="form-stack">
                  <label className="auto-check-row">
                    <input
                      type="checkbox"
                      disabled={draft.mode !== 'FULL_AUTOMATION'}
                      checked={Boolean(draft.gates.auto_publish)}
                      onChange={(e) => {
                        setDraft({
                          ...draft,
                          gates: { ...draft.gates, auto_publish: e.target.checked },
                        })
                        if (!e.target.checked) setConfirmAutoPublishChecked(false)
                      }}
                    />
                    <div>
                      <b>Enable Automated YouTube Publishing</b>
                      <small>
                        When OFF (default), accepted videos stop at <b>Ready to Upload</b> for manual publishing.
                      </small>
                    </div>
                  </label>

                  {draft.gates.auto_publish && (
                    <div className="auto-confirm-warning-box">
                      <ShieldAlert size={18} />
                      <label className="auto-check-row">
                        <input
                          type="checkbox"
                          checked={confirmAutoPublishChecked}
                          onChange={(e) => setConfirmAutoPublishChecked(e.target.checked)}
                        />
                        <span>{AUTO_PUBLISH_CONFIRM_TEXT}</span>
                      </label>
                    </div>
                  )}

                  <div className="auto-form-row">
                    <label>
                      Publish Timing Mode
                      <select
                        value={draft.publishing.publish_mode}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            publishing: { ...draft.publishing, publish_mode: e.target.value },
                          })
                        }
                      >
                        <option value="EXACT_SCHEDULE">Exact Schedule (Hold until slot publish time)</option>
                        <option value="PUBLISH_WHEN_READY">Publish Immediately When Ready</option>
                      </select>
                    </label>
                    <label>
                      Default YouTube Visibility
                      <select
                        value={draft.publishing.visibility}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            publishing: { ...draft.publishing, visibility: e.target.value },
                          })
                        }
                      >
                        <option value="private">Private (Safest Default)</option>
                        <option value="unlisted">Unlisted</option>
                        <option value="public">Public</option>
                      </select>
                    </label>
                  </div>

                  <label>
                    Missed Slot Policy
                    <select
                      value={draft.missed_slot_policy}
                      onChange={(e) => setDraft({ ...draft, missed_slot_policy: e.target.value })}
                    >
                      <option value="HOLD_FOR_NEXT_SLOT">Hold For Next Scheduled Slot (Default)</option>
                      <option value="PUBLISH_WHEN_READY">Publish When Ready</option>
                      <option value="SKIP_MISSED_SLOT">Skip Missed Slot and Wait For Next</option>
                    </select>
                  </label>
                </div>
              )}

              {/* STEP 8: REVIEW & SAVE */}
              {wizardStep === 7 && (
                <div className="auto-review-summary">
                  <div className="auto-schedule-summary-banner">
                    <CalendarClock size={16} />
                    <b>{formatScheduleSummary(draft)}</b>
                  </div>
                  <div className="auto-review-grid">
                    <div>
                      <span>Channel</span>
                      <b>
                        {draft.channel_title} ({draft.channel_id})
                      </b>
                    </div>
                    <div>
                      <span>Automation Mode</span>
                      <b>{MODE_LABELS[draft.mode] || draft.mode}</b>
                    </div>
                    <div>
                      <span>Topic Source</span>
                      <b>{STRATEGY_LABELS[draft.topic_strategy] || draft.topic_strategy}</b>
                    </div>
                    <div>
                      <span>Auto Approvals</span>
                      <b>
                        Research Conflicts: {draft.gates.auto_resolve_research_conflicts ? 'AUTO' : 'OFF'} · Script:{' '}
                        {draft.gates.auto_script_approval ? 'ON' : 'OFF'} · Web Visuals:{' '}
                        {draft.gates.auto_visual_approval ? 'ON' : 'OFF'} · AI Visuals:{' '}
                        {draft.gates.auto_ai_visual_approval ? 'ON' : 'OFF'} · Render:{' '}
                        {draft.gates.auto_render_acceptance ? 'ON' : 'OFF'}
                      </b>
                    </div>
                    <div>
                      <span>Auto Publish</span>
                      <b>
                        {draft.gates.auto_publish
                          ? `ON (${draft.publishing.visibility.toUpperCase()}, ${draft.publishing.publish_mode})`
                          : 'OFF (Manual Publish Only)'}
                      </b>
                    </div>
                    <div>
                      <span>Budget Caps</span>
                      <b>
                        {money(draft.budgets.max_spend_per_video)}/video · {money(draft.budgets.max_spend_per_day)}/day ·{' '}
                        {money(draft.budgets.max_spend_per_week)}/week
                      </b>
                    </div>
                  </div>
                </div>
              )}
            </div>

            <div className="modal-footer">
              <button
                type="button"
                className="button secondary"
                disabled={wizardStep === 0}
                onClick={() => setWizardStep(Math.max(0, wizardStep - 1))}
              >
                <ChevronLeft size={15} /> Back
              </button>
              {wizardStep < WIZARD_STEPS.length - 1 ? (
                <button
                  type="button"
                  className="button primary"
                  onClick={() => setWizardStep(wizardStep + 1)}
                >
                  Continue <ChevronRight size={15} />
                </button>
              ) : (
                <button
                  type="button"
                  className="button primary"
                  disabled={
                    busyAction === 'save_profile' ||
                    (Boolean(draft.gates.auto_publish) && !confirmAutoPublishChecked)
                  }
                  onClick={saveWizardProfile}
                >
                  {busyAction === 'save_profile' ? <LoaderCircle className="spin" size={16} /> : <Check size={16} />} Save
                  Automation Profile
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

