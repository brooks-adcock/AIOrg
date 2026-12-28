import type { Connect, Plugin } from 'vite'
import type { IncomingMessage, ServerResponse } from 'node:http'

/**
 * Server-side form-request proxy (`POST /api/form_request`).
 *
 * The browser POSTs plain form fields — plus a `form` kind — to the website's
 * own origin. This handler, running on the website server and never in the
 * client bundle, holds the dogfood API key and logs the submission into the
 * AIOrg org as a conversation item. Generic by design: Early Access is just the
 * first `form` kind; post-EA inquiries and other intake forms reuse it.
 *
 * The API key is read from a non-`VITE_` env var so Vite never inlines it.
 */

const ROLE_LABEL: Record<string, string> = {
  sales: 'Sales / RevOps',
  product: 'Product',
  cx: 'CX / Support',
  exec: 'Executive',
  other: 'Other',
}

/** Known form kinds. Unknown kinds fall back to a generic label. */
const FORMS: Record<string, { label: string; verb: string }> = {
  early_access: { label: 'Early access request', verb: 'wants early access' },
  inquiry: { label: 'Website inquiry', verb: 'sent an inquiry' },
}
const DEFAULT_FORM = { label: 'Website form request', verb: 'submitted a form' }

interface FormBody {
  form?: unknown
  name?: unknown
  email?: unknown
  company?: unknown
  role?: unknown
  teamSize?: unknown
  note?: unknown
  /** Arbitrary extra fields for future form kinds; rendered as a list. */
  fields?: unknown
}

function str(v: unknown): string {
  return typeof v === 'string' ? v.trim() : ''
}

function sendJson(res: ServerResponse, status: number, payload: unknown) {
  res.statusCode = status
  res.setHeader('Content-Type', 'application/json')
  res.end(JSON.stringify(payload))
}

function readBody(req: IncomingMessage): Promise<string> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = []
    let total = 0
    req.on('data', (c: Buffer) => {
      total += c.length
      if (total > 64 * 1024) {
        reject(new Error('payload too large'))
        req.destroy()
        return
      }
      chunks.push(c)
    })
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')))
    req.on('error', reject)
  })
}

function extraFields(raw: unknown): Record<string, string> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
    const val = str(v)
    if (val) out[k] = val
  }
  return out
}

async function handleFormRequest(req: IncomingMessage, res: ServerResponse) {
  if (req.method !== 'POST') {
    sendJson(res, 405, { detail: 'method not allowed' })
    return
  }

  const apiKey = process.env.FORM_REQUEST_API_KEY || ''
  const contextId = process.env.FORM_REQUEST_CONTEXT_ID || ''
  const apiUrl = (process.env.FORM_REQUEST_API_URL || 'http://api:8888').replace(/\/$/, '')

  if (!apiKey || !contextId) {
    sendJson(res, 503, {
      detail:
        'Form intake is not configured on this deployment yet. Email us and we will set you up.',
    })
    return
  }

  let body: FormBody
  try {
    body = JSON.parse((await readBody(req)) || '{}') as FormBody
  } catch {
    sendJson(res, 400, { detail: 'invalid request' })
    return
  }

  const formKey = str(body.form) || 'inquiry'
  const form = FORMS[formKey] || DEFAULT_FORM
  const name = str(body.name)
  const email = str(body.email)
  const company = str(body.company)
  const roleKey = str(body.role)
  const teamSize = str(body.teamSize)
  const note = str(body.note)
  const fields = extraFields(body.fields)

  if (!name || !email) {
    sendJson(res, 400, { detail: 'name and email are required' })
    return
  }

  const roleLabel = roleKey ? ROLE_LABEL[roleKey] || roleKey : ''
  const companyPart = company ? ` (${company})` : ''
  const roleLine = roleLabel ? ` Coming in through **${roleLabel}**.` : ''
  const sizeLine = teamSize ? ` Team size: ${teamSize}.` : ''
  const fieldsBlock = Object.keys(fields).length
    ? '\n\n' + Object.entries(fields).map(([k, v]) => `- **${k}:** ${v}`).join('\n')
    : ''
  const noteLine = note ? `\n\n> ${note}` : ''
  const markdown =
    `# ${form.label} — ${name}${companyPart}\n\n` +
    `${name} at ${email} ${form.verb} via the website ${formKey} form.${roleLine}${sizeLine}` +
    `${fieldsBlock}${noteLine}\n`

  try {
    const upstream = await fetch(`${apiUrl}/v1/contexts/${contextId}/children`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${apiKey}`,
      },
      body: JSON.stringify({
        title: `${form.label} — ${name}`,
        description: `${form.label} from ${company || email}${roleLabel ? ` (${roleLabel})` : ''}`,
        markdown,
        properties: {
          source: 'website_form',
          form: formKey,
          role: roleKey || null,
          name,
          email,
          company: company || null,
          team_size: teamSize || null,
          ...fields,
        },
        change_summary: `Website ${formKey} form request`,
      }),
    })

    if (!upstream.ok) {
      const data = (await upstream.json().catch(() => ({}))) as { detail?: unknown }
      const detail =
        typeof data.detail === 'string' ? data.detail : `upstream error (HTTP ${upstream.status})`
      console.error('[form-request] upstream rejected:', upstream.status, detail)
      sendJson(res, 502, { detail: 'Could not submit right now. Please try again shortly.' })
      return
    }

    sendJson(res, 201, { status: 'ok' })
  } catch (err) {
    console.error('[form-request] request failed:', err)
    sendJson(res, 502, { detail: 'Could not submit right now. Please try again shortly.' })
  }
}

function attach(middlewares: Connect.Server) {
  middlewares.use('/api/form_request', (req, res, next) => {
    handleFormRequest(req, res).catch((err) => {
      console.error('[form-request] unhandled:', err)
      if (!res.headersSent) sendJson(res, 500, { detail: 'internal error' })
      else next(err)
    })
  })
}

export function formRequestProxy(): Plugin {
  return {
    name: 'aiorg-form-request-proxy',
    configureServer(server) {
      attach(server.middlewares)
    },
    configurePreviewServer(server) {
      attach(server.middlewares)
    },
  }
}
