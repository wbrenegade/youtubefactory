import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useLocation } from 'react-router-dom'
import howTo from '../../public/how-to.json'

/** The How to use guide: public at /how-to-use and inside the app at /app/help. The text lives in public/how-to.json (saas/seo.py reads it too). */
type Block = { h?: string; p?: string; note?: string; steps?: string[]; list?: string[]; table?: { head: string[]; rows: string[][] } }
type Section = { id: string; title: string; intro?: string; image?: { src: string; alt: string; caption: string }; blocks: Block[]; faq?: string[][] }
const GROUPS = howTo.groups as { name: string; sections: Section[] }[]
export const GUIDE = { title: howTo.title, description: howTo.description, h1: howTo.h1, lede: howTo.lede }

/** **bold** and [label](/path, #section or https://...) inside the guide's text. */
function rich(text: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*|\[[^\]]+\]\([^)]+\))/g).map((part, i) => {
    if (part.startsWith('**')) return <b key={i}>{part.slice(2, -2)}</b>
    const m = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(part)
    if (!m) return part
    if (m[2].startsWith('http')) return <a key={i} href={m[2]} target="_blank" rel="noreferrer">{m[1]}</a>
    return <Link key={i} to={m[2]}>{m[1]}</Link>
  })
}

function BlockView({ b }: { b: Block }) {
  if (b.h) return <h3>{b.h}</h3>
  if (b.p) return <p>{rich(b.p)}</p>
  if (b.note) return <p className="guide-note">{rich(b.note)}</p>
  if (b.steps) return <ol className="guide-steps">{b.steps.map((x) => <li key={x}><div>{rich(x)}</div></li>)}</ol>
  if (b.list) return <ul className="guide-list">{b.list.map((x) => <li key={x}>{rich(x)}</li>)}</ul>
  if (b.table) return <div className="table-wrap" tabIndex={0} role="region" aria-label="Table"><table className="guide-table"><thead><tr>{b.table.head.map((x) => <th key={x} scope="col">{x}</th>)}</tr></thead>
    <tbody>{b.table.rows.map((r) => <tr key={r[0]}>{r.map((x, i) => i ? <td key={i}>{x}</td> : <th key={i} scope="row">{x}</th>)}</tr>)}</tbody></table></div>
  return null
}

/** The section being read, so the contents list can show where you are. */
function useCurrentSection(): string {
  const [id, setId] = useState('')
  useEffect(() => {
    const els = GROUPS.flatMap((g) => g.sections).map((s) => document.getElementById(s.id)).filter(Boolean) as HTMLElement[]
    const update = () => { let cur = els[0]?.id || ''; for (const el of els) { if (el.getBoundingClientRect().top <= 160) cur = el.id } setId(cur) }
    update(); window.addEventListener('scroll', update, { passive: true })
    return () => window.removeEventListener('scroll', update)
  }, [])
  return id
}

export function Guide() {
  const { hash, key } = useLocation()
  const current = useCurrentSection()
  useEffect(() => { const el = hash && document.getElementById(hash.slice(1)); if (el) el.scrollIntoView(); else window.scrollTo(0, 0) }, [hash, key])
  const toc = useRef<HTMLElement>(null)
  useEffect(() => {   // keep the current section visible in the contents list (never scrolls the page itself)
    const nav = toc.current, a = nav?.querySelector<HTMLElement>('a.active')
    if (!nav || !a) return
    const n = nav.getBoundingClientRect(), r = a.getBoundingClientRect()
    if (r.top < n.top + 30 || r.bottom > n.bottom - 30) nav.scrollTop += r.top - n.top - n.height / 2
  }, [current])
  const contents = <>{GROUPS.map((g) => <div key={g.name}><b>{g.name}</b>{g.sections.map((s) => <Link key={s.id} to={`#${s.id}`} className={current === s.id ? 'active' : ''} aria-current={current === s.id ? 'location' : undefined}>{s.title}</Link>)}</div>)}</>
  return <div className="guide">
    <header className="guide-head"><h1>{howTo.h1}</h1><p>{howTo.lede}</p></header>
    <details className="guide-toc-mobile"><summary>On this page</summary><nav aria-label="On this page" onClick={(e) => { if ((e.target as HTMLElement).closest('a')) (e.currentTarget.parentElement as HTMLDetailsElement).open = false }}>{contents}</nav></details>
    <div className="guide-layout"><nav ref={toc} className="guide-toc" aria-label="Guide contents">{contents}</nav>
      <div className="guide-body">{GROUPS.flatMap((g) => g.sections).map((s) => <section key={s.id} id={s.id} aria-labelledby={`${s.id}-h`}><h2 id={`${s.id}-h`}>{s.title}</h2>
        {s.intro && <p>{rich(s.intro)}</p>}
        {s.image && <figure><img src={s.image.src} alt={s.image.alt} loading="lazy" width={1200} height={750} /><figcaption>{s.image.caption}</figcaption></figure>}
        {s.faq && <div className="faq">{s.faq.map(([q, a]) => <details key={q}><summary>{q}</summary><p>{a}</p></details>)}</div>}
        {s.blocks.map((b, i) => <BlockView key={i} b={b} />)}</section>)}</div></div></div>
}
