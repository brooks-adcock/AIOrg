export const apiBase = (
  import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'
).replace(/\/+$/, '')

export const selectClassName =
  'flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50'

export async function parseApiError(res: Response): Promise<string> {
  try {
    const contentType = res.headers.get('content-type') ?? ''
    if (contentType.includes('application/json') || !contentType) {
      const data = (await res.json()) as {
        detail?: unknown
        message?: unknown
        error?: unknown
      }
      if (typeof data.detail === 'string' && data.detail.trim()) return data.detail
      if (typeof data.message === 'string' && data.message.trim()) return data.message
      if (typeof data.error === 'string' && data.error.trim()) return data.error
    } else {
      const text = (await res.text()).trim()
      if (text) return text.slice(0, 300)
    }
  } catch {
    // Fall back to HTTP status below.
  }
  return res.statusText ? `${res.status} ${res.statusText}` : `HTTP ${res.status}`
}

export function slugify(value: string): string {
  return value
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 63)
}
