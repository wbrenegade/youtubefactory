import { useCallback, useEffect, useId, useState, type CSSProperties, type ReactNode } from 'react'
import { ChevronRight, LoaderCircle, RotateCcw, Shuffle, Star, Trash2 } from 'lucide-react'
import { api, type AnyRecord } from './api'

/** The look of a video: a ready-made look (themes/*.json) and, optionally, the customer's own design on top (core/design.py). */
export type Look = { style: string; design: AnyRecord | null }
export const AUTO_LOOK: Look = { style: '', design: null }
export const lookBody = (l: Look) => ({ style: l.style || null, design: l.design })

const sorted = (x: AnyRecord): string => JSON.stringify(Object.keys(x).sort().map((k) => [k, k === 'colors' ? sorted(x[k] || {}) : x[k]]))
const sameDesign = (a: AnyRecord | null, b: AnyRecord | null) => !!a && !!b && sorted(a) === sorted(b)   // the server returns the keys in its own order

const START_FROM = 'clean_documentary'   // what the editor opens with when FaceFree was choosing the look
const COLOR_FIELDS: [string, string][] = [['background', 'Background'], ['background2', 'Background fade'], ['panel', 'Card'], ['accent', 'Main accent'], ['accent2', 'Second accent'], ['text', 'Text']]
const CHOICES: Record<string, [string, [string, string][]]> = {
  titlePosition: ['Title position', [['left', 'Left'], ['right', 'Right'], ['top', 'Top']]],
  pictures: ['Pictures', [['framed', 'In a frame'], ['full', 'Full screen']]],
  corners: ['Corners', [['square', 'Square'], ['soft', 'Soft'], ['round', 'Round']]],
  border: ['Frame border', [['line', 'Thin line'], ['accent', 'Accent color'], ['none', 'None']]],
  tag: ['Section tag', [['pill', 'Pill'], ['tag', 'Solid'], ['text', 'Plain text'], ['none', 'Hide']]],
  progress: ['Progress bar', [['segments', 'Bars'], ['dots', 'Dots'], ['line', 'Top line'], ['none', 'Hide']]],
  captions: ['Captions', [['box', 'Box'], ['bar', 'Full-width bar'], ['clean', 'No box']]],
  captionSize: ['Caption size', [['small', 'Small'], ['normal', 'Normal'], ['large', 'Large']]],
  titleSize: ['Title size', [['small', 'Small'], ['normal', 'Normal'], ['large', 'Large']]],
  transition: ['Between pictures', [['fade', 'Fade'], ['cut', 'Hard cut']]],
  motion: ['Picture movement', [['calm', 'Calm'], ['normal', 'Normal'], ['lively', 'Lively']]],
}
const GRADES: [string, string][] = [['', 'Same as the look'], ['natural', 'Natural'], ['warm', 'Warm'], ['cool', 'Cool'], ['vivid', 'Vivid'], ['muted', 'Muted'], ['mono', 'Black and white']]
const COVERS: [string, string][] = [['classic', 'Graphic, no photo'], ['photo_full', 'Photo fills the cover'], ['photo_right', 'Photo on the right'], ['photo_left', 'Photo on the left'], ['photo_band', 'Photo with a title band']]
const FONT_CSS = 'https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Cabin:wght@400;600;700&family=Comfortaa:wght@400;700&family=Inter:wght@400;600;800&family=Lato:wght@400;700;900&family=League+Spartan:wght@800&family=Manrope:wght@400;600;800&family=Roboto+Slab:wght@400;700&family=Vollkorn:wght@400;600;700&display=swap'

function useGet(path: string) {
  const [data, setData] = useState<AnyRecord | null>(null)
  const load = useCallback(async () => { try { setData(await api<AnyRecord>(path)) } catch { /* the picker still offers the automatic look */ } }, [path])
  useEffect(() => { void load() }, [load])
  return { data, setData }
}

export function LookPicker({ value, onChange }: { value: Look; onChange: (v: Look) => void }) {
  const styles = useGet('/api/styles'), designs = useGet('/api/designs')
  const [open, setOpen] = useState(!!value.design)
  const list: AnyRecord[] = styles.data?.styles || [], saved: AnyRecord[] = designs.data?.saved || [], defaultId = designs.data?.defaultId
  const same = (d: AnyRecord) => !!value.design && (d.style || '') === value.style && sameDesign(d.design, value.design)
  const byId = (id: string) => list.find((x) => x.id === id)
  const toggle = () => {
    if (!open && !value.design) { const base = byId(value.style) || byId(START_FROM) || list[0]; if (!base) return; onChange({ style: base.id, design: base.design }) }
    setOpen(!open)
  }
  const pick = (id: string) => onChange({ style: id, design: open && id ? byId(id)?.design || null : null })
  const def = saved.find((d) => d.id === defaultId)
  const swatch = (c: AnyRecord) => <span className="style-swatch" aria-hidden="true" style={{ background: `linear-gradient(160deg, ${c.background}, ${c.background2 || c.background})` }}><i style={{ background: c.accent }} /><i style={{ background: c.accent2 }} /><i style={{ background: c.text }} /></span>
  const auto = !value.style && !value.design
  return <fieldset className="style-picker"><legend>Look <span className="optional">Optional</span></legend>
    {saved.length > 0 && <><span className="sub-label">Your designs</span><div className="style-grid" role="group" aria-label="Your saved designs">
      {saved.map((d) => <button type="button" key={d.id} aria-pressed={same(d)} className={`style-option ${same(d) ? 'on' : ''}`} onClick={() => onChange({ style: d.style || '', design: d.design })}>
        {swatch({ ...(byId(d.style)?.colors || {}), ...(d.design?.colors || {}) })}<span className="style-name">{d.name}{d.id === defaultId ? ' (default)' : ''}</span></button>)}</div>
      <span className="sub-label">Ready-made looks</span></>}
    <div className="style-grid" role="radiogroup" aria-label="Video look">
      <button type="button" role="radio" aria-checked={auto} className={`style-option ${auto ? 'on' : ''}`} onClick={() => { setOpen(false); onChange(AUTO_LOOK) }}>
        <span className="style-swatch auto" aria-hidden="true"><Shuffle size={16} /></span><span className="style-name">{def ? 'My default' : 'Switch it up'}</span></button>
      {list.map((x) => { const on = value.style === x.id && !saved.some(same); return <button type="button" role="radio" key={x.id} aria-checked={on} title={x.description} className={`style-option ${on ? 'on' : ''}`} onClick={() => pick(x.id)}>
        {swatch(x.colors)}<span className="style-name">{x.name}</span></button> })}
    </div>
    <span className="hint">{value.design ? 'Using your own design.' : value.style ? (byId(value.style)?.description || '') : def ? `New videos use your default design, “${def.name}”.` : 'Each video gets a different colour scheme and editing style from your last few.'}</span>
    <button type="button" className="design-toggle" aria-expanded={open} disabled={!list.length} onClick={toggle}><ChevronRight size={16} /> Advanced: customize layout, colors and fonts</button>
    {open && value.design && <DesignEditor value={value} base={byId(value.style)} fonts={styles.data?.fonts || []} designs={designs.data} onDesigns={designs.setData} onChange={onChange} />}
  </fieldset>
}

function Seg({ name, design, set }: { name: string; design: AnyRecord; set: (k: string, v: unknown) => void }) {
  const [label, options] = CHOICES[name]
  return <div className="field"><span>{label}</span><div className="design-seg" role="group" aria-label={label}>
    {options.map(([v, l]) => <button type="button" key={v} aria-pressed={design[name] === v} className={design[name] === v ? 'on' : ''} onClick={() => set(name, v)}>{l}</button>)}</div></div>
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return <section className="design-group"><h4>{title}</h4>{children}</section>
}

function ColorField({ label, value, onChange }: { label: string; value: string; onChange: (v: string) => void }) {
  const [text, setText] = useState(value)
  useEffect(() => setText(value), [value])
  const type = (v: string) => { setText(v); const full = v.startsWith('#') ? v : `#${v}`; if (/^#[0-9a-fA-F]{6}$/.test(full)) onChange(full.toLowerCase()) }
  return <div className="design-color"><input type="color" value={value} aria-label={`${label} color`} onChange={(e) => onChange(e.target.value)} />
    <label>{label}<input value={text} maxLength={7} spellCheck={false} aria-label={`${label} hex code`} onChange={(e) => type(e.target.value)} onBlur={() => setText(value)} /></label></div>
}

function DesignEditor({ value, base, fonts, designs, onDesigns, onChange }: { value: Look; base?: AnyRecord; fonts: AnyRecord[]; designs: AnyRecord | null; onDesigns: (d: AnyRecord) => void; onChange: (v: Look) => void }) {
  const d: AnyRecord = { ...(base?.design || {}), ...value.design, colors: { ...(base?.design?.colors || {}), ...(value.design?.colors || {}) } }
  const uid = useId()
  const [colors, setColors] = useState<AnyRecord | null>(null), [scene, setScene] = useState<'text' | 'picture'>('text')
  const [name, setName] = useState(''), [makeDefault, setMakeDefault] = useState(false), [busy, setBusy] = useState(false), [msg, setMsg] = useState(''), [err, setErr] = useState('')
  const set = (k: string, v: unknown) => { const next = { ...d, [k]: v }; if (v === '') delete next[k]; onChange({ style: value.style, design: next }) }
  const setColor = (k: string, v: string) => set('colors', { ...d.colors, [k]: v })
  const key = JSON.stringify([value.style, d.colors])
  useEffect(() => {   // the server decides the final colours (it adjusts ones that would be hard to read)
    let live = true
    const t = window.setTimeout(() => { void api<AnyRecord>('/api/designs/preview', { body: { style: value.style || null, design: { colors: d.colors } } }).then((x) => { if (live) setColors(x.colors) }).catch(() => undefined) }, 180)
    return () => { live = false; window.clearTimeout(t) }
  }, [key])
  useEffect(() => {
    if (document.getElementById('design-fonts')) return
    const l = document.createElement('link'); l.id = 'design-fonts'; l.rel = 'stylesheet'; l.href = FONT_CSS; document.head.appendChild(l)
  }, [])
  const adjusted = colors ? COLOR_FIELDS.filter(([k]) => colors[k] && d.colors[k] && colors[k].toLowerCase() !== d.colors[k].toLowerCase()).map(([, l]) => l.toLowerCase()) : []
  const run = async (work: () => Promise<AnyRecord>, ok: string) => { setBusy(true); setErr(''); setMsg(''); try { onDesigns(await work()); setMsg(ok) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) } }
  const save = () => { const n = name.trim(); if (n) void run(() => api('/api/designs', { body: { name: n, style: value.style || null, design: d, makeDefault } }), makeDefault ? `Saved “${n}”. New videos use it unless you pick another look.` : `Saved “${n}”. You’ll find it under Your designs.`) }
  const saved: AnyRecord[] = designs?.saved || []
  const fontCss = (id: string) => fonts.find((f) => f.id === id)?.css || 'Arial'
  return <div className="design-editor">
    <div className="design-stage"><Preview d={d} c={colors || { ...d.colors, edge: d.colors.accent, muted: d.colors.text, onAccent: '#0a0a0e', caption: 'rgba(0,0,0,.78)', captionText: '#ffffff' }} scene={scene} title={fontCss(d.titleFont)} body={fontCss(d.bodyFont)} />
      <div className="design-stage-bar"><div className="design-seg" role="group" aria-label="Preview scene"><button type="button" aria-pressed={scene === 'text'} className={scene === 'text' ? 'on' : ''} onClick={() => setScene('text')}>Text scene</button><button type="button" aria-pressed={scene === 'picture'} className={scene === 'picture' ? 'on' : ''} onClick={() => setScene('picture')}>Picture scene</button></div>
        <button type="button" className="button small ghost" onClick={() => base && onChange({ style: value.style, design: base.design })}><RotateCcw size={14} /> Start over</button></div>
      <span className="hint">A close preview. Your real titles and pictures go in when the video is made.</span></div>
    <div className="design-controls">
      <Group title="Colors"><div className="design-colors">{COLOR_FIELDS.map(([k, l]) => <ColorField key={k} label={l} value={d.colors[k] || '#000000'} onChange={(v) => setColor(k, v)} />)}</div>
        {adjusted.length > 0 && <span className="hint" role="status">Hard to read on this background, so we change the shade: {adjusted.join(', ')}. The preview shows the result.</span>}</Group>
      <Group title="Fonts"><div className="form-two"><label>Titles<select value={d.titleFont} style={{ fontFamily: fontCss(d.titleFont) }} onChange={(e) => set('titleFont', e.target.value)}>{fonts.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}</select></label>
        <label>Text and captions<select value={d.bodyFont} style={{ fontFamily: fontCss(d.bodyFont) }} onChange={(e) => set('bodyFont', e.target.value)}>{fonts.filter((f) => f.body).map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}</select></label></div>
        <Seg name="titleSize" design={d} set={set} />
        <label className="check-line"><input type="checkbox" checked={!!d.uppercase} onChange={(e) => set('uppercase', e.target.checked)} /> Titles in capitals</label></Group>
      <Group title="Layout"><Seg name="titlePosition" design={d} set={set} /><Seg name="pictures" design={d} set={set} /><Seg name="corners" design={d} set={set} /><Seg name="border" design={d} set={set} />
        <label className="check-line"><input type="checkbox" checked={d.grid !== false} onChange={(e) => set('grid', e.target.checked)} /> Grid lines on cards</label></Group>
      <Group title="Labels and captions"><Seg name="tag" design={d} set={set} /><Seg name="progress" design={d} set={set} />
        <label className="check-line"><input type="checkbox" checked={d.chapterLabel !== false} onChange={(e) => set('chapterLabel', e.target.checked)} /> Chapter number and name at the top</label>
        <Seg name="captions" design={d} set={set} /><Seg name="captionSize" design={d} set={set} /></Group>
      <Group title="Pictures and cover"><Seg name="motion" design={d} set={set} /><Seg name="transition" design={d} set={set} />
        <div className="form-two"><label>Color treatment<select value={d.grade || ''} onChange={(e) => set('grade', e.target.value)}>{GRADES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
          <label>Cover style<select value={d.cover} onChange={(e) => set('cover', e.target.value)}>{COVERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label></div></Group>
      <Group title="Save this design"><div className="design-save"><label htmlFor={`${uid}-name`} className="design-sr">Design name</label>
        <input id={`${uid}-name`} value={name} maxLength={40} placeholder="My channel style" onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); save() } }} />
        <button type="button" className="button small" disabled={busy || !name.trim()} onClick={save}>{busy && <LoaderCircle className="spin" size={14} />} Save</button></div>
        <label className="check-line"><input type="checkbox" checked={makeDefault} onChange={(e) => setMakeDefault(e.target.checked)} /> Use it for all new videos</label>
        {err && <div className="error-box" role="alert">{err}</div>}{msg && <div className="ok-box" role="status">{msg}</div>}
        {saved.length > 0 && <ul className="design-saved">{saved.map((x) => { const isDef = x.id === designs?.defaultId; return <li key={x.id}><span>{x.name}</span>
          <button type="button" className="text-link" disabled={busy} onClick={() => void run(() => api('/api/designs/default', { method: 'PUT', body: { id: isDef ? null : x.id } }), isDef ? 'New videos switch looks again.' : `New videos use “${x.name}”.`)}><Star size={13} fill={isDef ? 'currentColor' : 'none'} /> {isDef ? 'Default (turn off)' : 'Make default'}</button>
          <button type="button" className="icon-button" aria-label={`Delete ${x.name}`} title="Delete" disabled={busy} onClick={() => { if (window.confirm(`Delete the design “${x.name}”? Videos that use it keep it.`)) void run(() => api(`/api/designs/${x.id}`, { method: 'DELETE' }), `Deleted “${x.name}”.`) }}><Trash2 size={15} /></button></li> })}</ul>}</Group>
    </div></div>
}

const px = (n: number) => `${(n / 19.2).toFixed(3)}cqw`   // the video is 1920 wide: the same measurements as renderer_v2.LAYOUTS
const box = (x: number, y: number, w: number, h: number): CSSProperties => ({ position: 'absolute', left: px(x), top: px(y), width: px(w), height: px(h) })
const SIZE: Record<string, number> = { small: 0.84, normal: 1, large: 1.18 }
const RADIUS: Record<string, number> = { square: 3, soft: 18, round: 38 }
const FILTER: Record<string, string> = { warm: 'sepia(.25) saturate(1.1)', cool: 'hue-rotate(12deg) saturate(.9)', vivid: 'saturate(1.45) contrast(1.1)', muted: 'saturate(.55)', mono: 'grayscale(1) contrast(1.1)' }

function Preview({ d, c, scene, title, body }: { d: AnyRecord; c: AnyRecord; scene: 'text' | 'picture'; title: string; body: string }) {
  const pic = scene === 'picture', full = pic && d.pictures === 'full', top = d.titlePosition === 'top'
  const card = pic ? [96, 214, 1728, 632] : top ? [96, 320, 1728, 526] : d.titlePosition === 'right' ? [96, 150, 1038, 686] : [786, 150, 1038, 686]
  const col = pic ? [96, 124, 1728, 76] : top ? [96, 136, 1728, 168] : d.titlePosition === 'right' ? [1178, 236, 646, 500] : [96, 236, 646, 500]
  const ts = (SIZE[d.titleSize] || 1), cs = 42 * (SIZE[d.captionSize] || 1)
  const heavy = title.startsWith('Liberation') ? 700 : 800   // Arial has no 800: browsers would swap in Arial Black
  const caps = (s: string) => (d.uppercase ? s.toUpperCase() : s)
  const tagBase: CSSProperties = { fontFamily: title, fontWeight: heavy, fontSize: px(26), lineHeight: 1, padding: `${px(10)} ${px(20)}`, whiteSpace: 'nowrap', alignSelf: 'flex-start' }
  const tag = d.tag === 'none' ? null : <span style={{ ...tagBase, ...(d.tag === 'tag' ? { background: c.accent, color: c.onAccent, borderRadius: px(4) } : d.tag === 'text' ? { color: c.accent, padding: `${px(8)} 0`, borderBottom: `${px(5)} solid ${c.accent}` } : { color: c.accent, border: `${px(2)} solid ${c.accent}`, borderRadius: px(30), background: `${c.accent}28` }) }}>CAUSE · 2/4</span>
  const titleEl = <span style={{ fontFamily: title, fontWeight: heavy, fontSize: px((pic ? 56 : top ? 76 : 78) * ts), lineHeight: 1.12, color: c.text }}>{caps(pic ? 'The Longest Pursuit' : 'Why It Matters')}</span>
  const shade = c.light ? c.background : '#000000'
  const captionStyle: CSSProperties = d.captions === 'bar' ? { width: px(1536), background: c.caption, borderTop: `${px(4)} solid ${c.accent}`, textAlign: 'center', padding: `${px(16)} 0` }
    : d.captions === 'clean' ? { textShadow: `0 0 ${px(8)} ${shade}, 0 0 ${px(3)} ${shade}`, fontWeight: 700 } : { background: c.caption, borderRadius: px(14), padding: `${px(16)} ${px(34)} ${px(16)} ${px(50)}`, boxShadow: `inset ${px(14)} 0 0 ${px(-4)} ${c.accent}` }
  const segs = [1, 1, 0.4, 0, 0, 0]
  return <div className="design-preview" role="img" aria-label="Preview of your video design" style={{ background: `linear-gradient(180deg, ${c.background}, ${c.background2})` }}><div aria-hidden="true">
    {pic && <div className="design-photo" style={{ ...(full ? { position: 'absolute', inset: 0 } : { ...box(card[0], card[1], card[2], card[3]), borderRadius: px(RADIUS[d.corners] ?? 18) }), filter: FILTER[d.grade] }} />}
    {full && <div style={{ position: 'absolute', inset: 0, background: `linear-gradient(180deg, ${shade}dd, ${shade}00 26%, ${shade}00 70%, ${shade}dd)` }} />}
    {!full && <div style={{ ...box(card[0], card[1], card[2], card[3]), boxSizing: 'border-box', borderRadius: px(RADIUS[d.corners] ?? 18), background: pic ? undefined : c.panel, border: d.border === 'none' ? undefined : d.border === 'accent' ? `${px(5)} solid ${c.accent}` : `${px(2)} solid ${c.edge}`, overflow: 'hidden' }}>
      {!pic && d.grid !== false && <div style={{ position: 'absolute', inset: 0, opacity: 0.35, backgroundImage: `linear-gradient(${c.edge} 1px, transparent 1px), linear-gradient(90deg, ${c.edge} 1px, transparent 1px)`, backgroundSize: `${px(96)} ${px(96)}` }} />}
      {!pic && <div style={{ position: 'absolute', inset: 0, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: px(22) }}>
        <b style={{ fontFamily: title, fontWeight: heavy, fontSize: px(top ? 120 : 136), lineHeight: 1, color: c.accent }}>65%</b><span style={{ fontFamily: title, fontWeight: heavy, fontSize: px(44), color: c.text }}>of chases start small</span>
        <span style={{ fontFamily: body, fontSize: px(32), color: c.muted }}>Most end within minutes</span></div>}</div>}
    <div style={{ ...box(col[0], col[1], col[2], col[3]), display: 'flex', flexDirection: pic ? 'row' : 'column', alignItems: pic ? 'center' : 'stretch', gap: px(pic ? 26 : top ? 10 : 22) }}>{tag}
      {top && !pic ? <span style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>{titleEl}<span style={{ fontFamily: body, fontWeight: 600, fontSize: px(36), color: c.muted }}>Why it happens</span></span> : titleEl}
      {!top && !pic && <span style={{ fontFamily: body, fontWeight: 600, fontSize: px(40), color: c.muted }}>Why it happens</span>}</div>
    {d.chapterLabel !== false && <div style={{ ...box(96, 60, 1000, 40), display: 'flex', alignItems: 'center', gap: px(20), fontFamily: title, fontWeight: 700, fontSize: px(25) }}><span style={{ color: c.accent2 }}>02 / 06</span><span style={{ color: c.muted }}>THE LONG ROAD</span></div>}
    {d.progress === 'line' && <div style={{ position: 'absolute', left: 0, top: 0, height: px(8), width: '40%', background: c.accent }} />}
    {(d.progress === 'segments' || d.progress === 'dots') && <div style={{ position: 'absolute', right: px(96), top: px(76), display: 'flex', alignItems: 'center', gap: px(10) }}>{segs.map((f, i) => d.progress === 'dots'
      ? <i key={i} style={{ width: px(14), height: px(14), borderRadius: '50%', background: f ? c.accent : `${c.text}38` }} /> : <i key={i} style={{ width: px(72), height: px(7), borderRadius: px(4), background: `linear-gradient(90deg, ${c.accent} ${f * 100}%, ${c.text}38 ${f * 100}%)` }} />)}</div>}
    <div style={{ position: 'absolute', left: 0, right: 0, bottom: px(58), display: 'flex', justifyContent: 'center' }}><span style={{ fontFamily: body, fontWeight: 600, fontSize: px(cs), lineHeight: 1.2, color: c.captionText, boxSizing: 'border-box', ...captionStyle }}>It began with a broken tail light.</span></div>
  </div></div>
}
