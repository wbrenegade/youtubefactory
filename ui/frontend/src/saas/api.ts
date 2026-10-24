// SaaS API client. Session lives in an HttpOnly cookie (never readable here); mutations send the CSRF token from the readable
// ytf_csrf cookie. Nothing sensitive is stored in localStorage.
export type AnyRecord = Record<string, any>

function csrf(): string {
  const m = document.cookie.match(/(?:^|;\s*)ytf_csrf=([^;]+)/)
  return m ? decodeURIComponent(m[1]) : ''
}

export class ApiError extends Error {
  status: number
  code?: string
  constructor(status: number, message: string, code?: string) { super(message); this.status = status; this.code = code }
}

export async function api<T = AnyRecord>(path: string, opts: { method?: string; body?: unknown; raw?: BodyInit; headers?: Record<string, string> } = {}): Promise<T> {
  const method = opts.method || (opts.body !== undefined || opts.raw ? 'POST' : 'GET')
  const headers: Record<string, string> = { ...(opts.headers || {}) }
  if (method !== 'GET') headers['X-CSRF-Token'] = csrf()
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json'
  const res = await fetch(path, { method, headers, credentials: 'same-origin', body: opts.raw ?? (opts.body !== undefined ? JSON.stringify(opts.body) : undefined) })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    const d = data?.detail
    const msg = typeof d === 'string' ? d : d?.message || (Array.isArray(d) ? 'Please check the form.' : `Request failed (${res.status})`)
    throw new ApiError(res.status, msg, typeof d === 'object' ? d?.code : undefined)
  }
  return data as T
}

export function requestId(): string {
  return (crypto as any).randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`
}
