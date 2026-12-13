import { useEffect, useState } from 'react'
import type { Environment } from './environment-model'
import type { ProxyRecord } from './model'

type Reply<T> = { ok: true; data: T } | { ok: false; message: string }
/** 代理试连不通时桥接层回传的确认请求，不直接打开浏览器。 */
export type ProxyBlocked = { proxy_unreachable: true; message: string }
type Node = { index: number; name: string; type: string }
export type ProxyEndpoint = Pick<ProxyRecord, 'name' | 'host' | 'port' | 'protocol' | 'provider'>
type Runtime = 'running' | 'closed' | 'unknown'
type RuntimeQuery = { id: number; kind: string; profile: string }
export type ProxyDraft = Pick<ProxyRecord, 'host' | 'port' | 'protocol'> & { username?: string; password?: string; host_key?: string }
export type ProxyCredentialState = { username: string | null; password_saved: boolean }
export type ProxyRoute = Pick<ProxyDraft, 'host' | 'port' | 'protocol'>
export type ProxyProbe = {
  dns_ok: boolean | null; tcp_ok: boolean | null; http_ok: boolean | null
  exit_ip: string | null; exit_country: string | null; reason: string | null; checked_at: string
  timezone?: string; interface_language?: string; page_languages?: string
}
export type Bridge = {
  read_admin_login?: (username?: string | null) => Promise<Reply<{ username: string; password?: string } | null>>
  update_admin_login?: (username: string | null, password: string | null) => Promise<Reply<boolean>>
  choose_engine: () => Promise<Reply<boolean | null>>
  import_nodes: (subscription: string) => Promise<Reply<Node[]>>
  extract_proxy?: (url: string, protocol: string, provider: string) => Promise<Reply<Node[]>>
  activate_node: (index: number) => Promise<Reply<ProxyEndpoint>>
  prepare_ssh?: (name: string, host: string, port: number, user: string, hostKey: string, password?: string) => Promise<Reply<ProxyEndpoint | null>>
  test_proxy?: (draft: ProxyDraft | null, proxyId?: number | null) => Promise<Reply<ProxyProbe>>
  configure_proxy_auth?: (id: number, draft: ProxyDraft) => Promise<Reply<boolean>>
  read_proxy_auth?: (id: number, endpoint: ProxyRoute) => Promise<Reply<ProxyCredentialState>>
  environment_runtime?: (profiles: RuntimeQuery[]) => Promise<Reply<Record<number, Runtime>>>
  check_environment_locale?: (id: number) => Promise<Reply<boolean>>
  open_environment: (id: number, googleSignIn?: boolean, force?: boolean) => Promise<Reply<boolean | ProxyBlocked>>
  start_collection: () => Promise<Reply<boolean>>
  open_direct_proxy_settings: () => Promise<Reply<boolean>>
  stop_collection: () => Promise<Reply<boolean>>
}

declare global {
  interface Window { pywebview?: { api?: Bridge } }
}

export function useDesktop() {
  const [bridge, setBridge] = useState(() => window.pywebview?.api)
  useEffect(() => {
    const ready = () => setBridge(window.pywebview?.api)
    window.addEventListener('pywebviewready', ready)
    ready()
    return () => window.removeEventListener('pywebviewready', ready)
  }, [])
  return bridge
}

export async function native<T>(pending: Promise<Reply<T>>): Promise<T> {
  const result = await pending
  if (!result.ok) throw new Error(result.message)
  return result.data
}

export function useEnvironmentRuntime(bridge: Bridge | undefined, environments: Environment[]) {
  const [statuses, setStatuses] = useState<Record<number, Runtime>>({})
  const identity = JSON.stringify(environments.filter(item => item.kind === 'chrome' || item.kind === 'edge')
    .map(item => ({ id: item.id, kind: item.kind, profile: item.external_id })))
  useEffect(() => {
    const runtime = bridge?.environment_runtime
    if (!runtime) return
    const profiles: RuntimeQuery[] = JSON.parse(identity)
    if (!profiles.length) return
    let disposed = false
    let checking = false
    async function poll() {
      if (!runtime || checking || document.hidden) return
      checking = true
      try {
        const batches = Array.from({ length: Math.ceil(profiles.length / 250) }, (_, index) =>
          native(runtime(profiles.slice(index * 250, (index + 1) * 250))))
        const answers = await Promise.all(batches)
        if (!disposed) setStatuses(Object.assign({}, ...answers))
      } catch {
        if (!disposed) setStatuses({})
      } finally { checking = false }
    }
    void poll()
    const timer = window.setInterval(poll, 2500)
    document.addEventListener('visibilitychange', poll)
    return () => { disposed = true; window.clearInterval(timer); document.removeEventListener('visibilitychange', poll) }
  }, [bridge, identity])
  return statuses
}

export const proxyProtocols = [
  ['http', 'HTTP'], ['https', 'HTTPS'], ['socks5', 'SOCKS5'], ['socks5h', 'SOCKS5（代理解析 DNS）'],
] as const

// 平台名称用于台账识别。提取通过服务商提供的 HTTPS 链接读取通用端点格式。
const providers = ['通用代理 API', 'IPDEEP', 'ipfoxy', '711Proxy', 'SX.ORG', 'Smartproxy', 'Proxy302', 'Storm Proxies']

export function ProxyNodeSource({ bridge, mode, onSelected }: {
  bridge?: Bridge; mode: 'subscription' | 'api'; onSelected: (endpoint: ProxyEndpoint) => Promise<void>
}) {
  const [nodes, setNodes] = useState<Node[]>([])
  const [address, setAddress] = useState('')
  const [selected, setSelected] = useState('')
  const [provider, setProvider] = useState(providers[0])
  const [protocol, setProtocol] = useState('http')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  async function action(task: () => Promise<void>) {
    try { setBusy(true); setMessage(''); await task() }
    catch (error) { setMessage(error instanceof Error ? error.message : '操作失败') }
    finally { setBusy(false) }
  }
  if (!bridge) return <p className="span-two muted">请在 G Manager Windows 客户端读取本机文件或服务商链接。</p>
  if (mode === 'api' && !bridge.extract_proxy) return <p className="span-two muted">请更新 Windows 客户端后使用 API 提取。</p>
  function load(url: string) {
    if (!bridge) return
    void action(async () => {
      setNodes([]); setSelected('')
      const items = await native(mode === 'api' && bridge.extract_proxy
        ? bridge.extract_proxy(url, protocol, provider) : bridge.import_nodes(url))
      if (items.length) {
        setNodes(items); setSelected(String(items[0].index)); setAddress('')
      }
    })
  }
  return <div className="form span-two proxy-source-panel">
    <div className="actions">
      <button type="button" className="secondary" disabled={busy} onClick={() => void action(async () => {
        if (await native(bridge.choose_engine())) setMessage('本机 Mihomo 内核已设置')
      })}>选择 Mihomo 内核</button>
      {mode === 'subscription' && <button type="button" className="secondary" disabled={busy} onClick={() => load('')}>导入本地 YAML</button>}
    </div>
    {mode === 'api' && <div className="form-grid">
      <label>代理平台<select value={provider} disabled={busy} onChange={event => { setProvider(event.target.value); setNodes([]) }}>
        {providers.map(name => <option key={name}>{name}</option>)}
      </select></label>
      <label>出口协议<select value={protocol} disabled={busy} onChange={event => { setProtocol(event.target.value); setNodes([]) }}>
        {proxyProtocols.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>
    </div>}
    <label>{mode === 'api' ? '代理平台 HTTPS 提取链接' : 'Mihomo HTTPS 订阅地址'}
      <input type="password" value={address} disabled={busy} autoComplete="off" onChange={event => setAddress(event.target.value)} />
    </label>
    <div className="actions"><button type="button" className="secondary" disabled={busy || !address.trim()} onClick={() => load(address.trim())}>
      {mode === 'api' ? '提取可用代理' : '读取订阅节点'}
    </button></div>
    {mode === 'api' && <small className="muted">支持 IP:端口、代理 URL 及通用 JSON。每次点击提取读取一次，带认证的提取节点通过本机 Mihomo 连接。</small>}
    {nodes.length > 0 && <>
      <label>选择节点<select value={selected} disabled={busy} onChange={event => setSelected(event.target.value)}>
        {nodes.map(node => <option value={node.index} key={node.index}>{node.name} · {node.type.toUpperCase()}</option>)}
      </select></label>
      <div className="actions"><button type="button" className="secondary" disabled={busy} onClick={() => void action(async () => {
        await onSelected(await native(bridge.activate_node(Number(selected))))
      })}>使用这个代理</button></div>
    </>}
    {message && <p role="status">{message}</p>}
  </div>
}
