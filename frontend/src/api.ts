import type { SystemInfo, SystemUpdateInfo, WarmupSessionItem } from './model'

// 管理端使用同源 HttpOnly Cookie。自定义请求头用于防护跨站写操作。
export class ApiError extends Error {
  constructor(message: string, public status: number) { super(message) }
}

export async function request(path: string, options: RequestInit = {}): Promise<Response> {
  const headers = new Headers(options.headers)
  headers.set('X-GM-Request', '1')
  if (typeof options.body === 'string') headers.set('Content-Type', 'application/json')
  let response: Response
  try {
    response = await fetch(path, { ...options, headers, credentials: 'same-origin', cache: 'no-store', redirect: 'error' })
  } catch {
    throw new ApiError('暂时无法连接服务，正在自动重试…', 0)
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    const details = Array.isArray(payload?.detail)
      ? payload.detail.map((item: {loc?: string[]; msg?: string; type?: string}) => (item.loc ?? []).slice(1).join('.') + ' ' + (item.msg ?? item.type ?? '格式无效')).join('；')
      : payload?.detail
    throw new ApiError(typeof details === 'string' ? details : '请求失败（' + response.status + '）', response.status)
  }
  return response
}

export async function json<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await request(path, { method, body: body === undefined ? undefined : JSON.stringify(body) })
  return (response.status === 204 ? undefined : await response.json()) as T
}

export const systemMode = () => json<SystemInfo>('/api/system/mode')
export const systemUpdate = (force = false) => json<SystemUpdateInfo>('/api/system/update' + (force ? '?force=1' : ''))
export const warmupSessions = (accountId: number) =>
  json<{ sessions: WarmupSessionItem[] }>('/api/accounts/' + accountId + '/warmup/sessions')

// 只允许官方 HTTPS 页面和预期的公开出口证据站。检测数据无法注入脚本协议或外部重定向。
export function sourceLink(value?: string | null): string | undefined {
  if (!value) return undefined
  try {
    const url = new URL(value)
    const host = url.hostname.toLowerCase()
    if (url.protocol === 'https:' && !url.username && !url.password && (!url.port || url.port === '443')
        && (host === 'google.com' || host.endsWith('.google.com') || ['api.ipify.org', 'ipinfo.io', 'ipwho.is', 'www.cloudflare.com', 'cloudflare.com'].includes(host))) {
      return url.href
    }
  } catch { /* 无效链接以纯文本呈现。 */ }
  return undefined
}
