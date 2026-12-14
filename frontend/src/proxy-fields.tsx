import { useEffect, useId, useRef, useState } from 'react'
import type { FormEvent, MouseEvent } from 'react'
import { json } from './api'
import { Badge } from './components'
import { native, proxyProtocols, ProxyNodeSource } from './desktop'
import type { Bridge, ProxyCredentialState, ProxyDraft, ProxyEndpoint, ProxyProbe, ProxyRoute } from './desktop'
import { country } from './model'
import type { ProxyInput, ProxyRecord } from './model'

type ProxyRequest = { endpoint: ProxyDraft | null; id?: number }
type SavedProxyCredential = ProxyCredentialState & { id: number; endpoint: ProxyRoute }

function sameProxyRoute(first: ProxyRoute, second: ProxyRoute): boolean {
  return first.protocol === second.protocol && first.port === second.port
    && first.host.trim().toLowerCase() === second.host.trim().toLowerCase()
}

function useSavedProxyCredential(bridge: Bridge | undefined, record: ProxyRecord | undefined) {
  const [loaded, setLoaded] = useState<SavedProxyCredential | null>(null)
  const id = record?.id
  const host = record?.host
  const port = record?.port
  const protocol = record?.protocol
  useEffect(() => {
    if (!bridge?.read_proxy_auth || id === undefined || !host || !port || !protocol) return
    const endpoint = { host, port, protocol }
    let current = true
    // Windows 仅返回用户名和密码保存状态。密码一直由原生代理端点保管。
    void native(bridge.read_proxy_auth(id, endpoint)).then(data => {
      if (current) setLoaded({ ...data, id, endpoint })
    }).catch(() => { if (current) setLoaded(null) })
    return () => { current = false }
  }, [bridge, id, host, port, protocol])
  return loaded && record && loaded.id === record.id && sameProxyRoute(loaded.endpoint, record) ? loaded : null
}
export type ProxyTestRoute = { endpoint: Pick<ProxyDraft, 'host' | 'port' | 'protocol'> | null; id?: number }
export function proxyTestRoute({ endpoint, id }: ProxyRequest): ProxyTestRoute {
  return { endpoint: endpoint ? { host: endpoint.host, port: endpoint.port, protocol: endpoint.protocol } : null, id }
}

export function readProxyDraft(form: FormData, protocol: string, saved?: SavedProxyCredential | null): ProxyDraft {
  const host = String(form.get('proxy_host') ?? '').trim()
  const port = Number(form.get('proxy_port'))
  const username = String(form.get('proxy_username') ?? '').trim()
  const password = String(form.get('proxy_password') ?? '')
  const host_key = protocol === 'ssh' ? String(form.get('proxy_host_key') ?? '').trim() : undefined
  if (!host || host.length > 253 || !Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('请填写代理主机和 1–65535 的端口')
  }
  const reuse = !password && saved?.password_saved && username === saved.username
    && sameProxyRoute({ host, port, protocol }, saved.endpoint)
  if (Boolean(username) !== Boolean(password) && !reuse) throw new Error('请同时填写代理用户名和密码')
  if (protocol === 'ssh' && (!host_key || !username || !password)) throw new Error('请填写 SSH 用户名、密码和主机公钥')
  const size = (value: string) => new TextEncoder().encode(value).length
  if (size(username) > 255 || size(password) > 255 || /[\x00-\x1f\x7f]/.test(username + password)) {
    throw new Error('代理认证字段长度或字符不符合协议要求')
  }
  if ((protocol === 'http' || protocol === 'https') && username.includes(':')) throw new Error('HTTP 代理用户名不能含冒号')
  return { host, port, protocol, username, password, host_key }
}

export async function proxyMetadata(bridge: Bridge | undefined, draft: ProxyDraft, fields: Pick<ProxyInput, 'name' | 'provider' | 'expires_on'>, serverMode = false) {
  // 明确挑选云端字段，表单中的用户名、密码和 SSH 公钥只进入本机或服务器 0600 凭据存储。
  if (draft.protocol === 'ssh') {
    if (!bridge?.prepare_ssh) throw new Error('请在新版 Windows 客户端创建 SSH 代理')
    const endpoint = await native(bridge.prepare_ssh(fields.name, draft.host, draft.port, draft.username ?? '', draft.host_key ?? '', draft.password))
    if (!endpoint) throw new Error('SSH 代理未创建')
    return { ...fields, ...endpoint }
  }
  if (draft.password && !serverMode && !bridge?.configure_proxy_auth) throw new Error('请在新版 Windows 客户端录入代理凭据')
  return { ...fields, host: draft.host, port: draft.port, protocol: draft.protocol }
}

export async function storeProxyDraft(bridge: Bridge | undefined, id: number, draft: ProxyDraft, serverMode = false) {
  if (draft.protocol !== 'ssh' && draft.username && draft.password) {
    if (serverMode) {
      await json('/api/collector/runner/credentials', 'POST', {
        proxy_id: id,
        username: draft.username,
        password: draft.password,
      })
    } else if (bridge?.configure_proxy_auth) {
      await native(bridge.configure_proxy_auth(id, draft))
    }
  }
}

export function ProxyFields({ record, protocol, setProtocol, bridge, savedCredential, serverMode = false }: {
  record?: ProxyRecord; protocol: string; setProtocol: (protocol: string) => void; bridge?: Bridge
  savedCredential?: SavedProxyCredential | null; serverMode?: boolean
}) {
  const ssh = protocol === 'ssh'
  const credentials = serverMode ? !ssh : Boolean(bridge?.configure_proxy_auth)
  const [host, setHost] = useState(record?.host ?? '')
  const [port, setPort] = useState(record ? String(record.port) : ssh ? '22' : '')
  const [username, setUsername] = useState<string>()
  const [password, setPassword] = useState('')
  const credentialHint = useId()
  const serverHasCred = Boolean(serverMode && record?.has_server_credential && sameProxyRoute({ host, port: Number(port), protocol }, record))
  const saved = savedCredential?.password_saved && sameProxyRoute({ host, port: Number(port), protocol }, savedCredential.endpoint)
    ? savedCredential : null
  const currentUsername = username ?? saved?.username ?? ''
  const useSavedPassword = (serverHasCred && !password && !currentUsername) || (saved && (!currentUsername || currentUsername === saved.username) && !password)
  // 修改地址时清空正在编辑的凭据，避免把上一端点的用户名或密码带到新端点。
  function resetCredentialFields() {
    setUsername(undefined)
    setPassword('')
  }
  return <>
    <label>代理类型<select name="proxy_protocol" value={protocol} onChange={event => {
      const next = event.target.value
      setProtocol(next)
      setPort(record?.protocol === next ? String(record.port) : next === 'ssh' ? '22' : '')
      resetCredentialFields()
    }}>
      {proxyProtocols.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      {!record && !serverMode && <option value="ssh">SSH</option>}
    </select></label>
    <label>代理名称<input name="proxy_name" required maxLength={80} defaultValue={record?.name} /></label>
    <label>代理主机<input name="proxy_host" required maxLength={253} value={host} autoComplete="off"
      onChange={event => { setHost(event.target.value); resetCredentialFields() }} /></label>
    <label>端口<input name="proxy_port" type="number" required min={1} max={65535} value={port}
      onChange={event => { setPort(event.target.value); resetCredentialFields() }} /></label>
    <label>{ssh ? 'SSH 用户名' : '代理用户名'}<input name="proxy_username" maxLength={255}
      required={ssh && credentials} disabled={!credentials} autoComplete="off" value={currentUsername}
      onChange={event => setUsername(event.target.value)} /></label>
    <label>{ssh ? 'SSH 密码' : '代理密码'}<input name="proxy_password" type="password" maxLength={255}
      required={ssh && credentials} disabled={!credentials} autoComplete="new-password" value={password}
      placeholder={useSavedPassword ? '••••••••' : undefined} aria-describedby={credentialHint}
      onChange={event => setPassword(event.target.value)} /></label>
    {ssh ? <label className="span-two">SSH 主机公钥<input name="proxy_host_key" required maxLength={2048} placeholder="ssh-ed25519 AAAA…" /></label>
      : <label>供应商<input name="proxy_provider" maxLength={120} defaultValue={record?.provider} /></label>}
    <small id={credentialHint} className="span-two muted">{serverMode
      ? serverHasCred ? '代理凭据已保存在服务器 0600 私有文件。留空沿用已保存凭据，同时填写新用户名与密码可覆盖。'
        : '免认证代理可留空。填写后将直接保存到服务器 0600 私有文件，不进入台账。'
      : credentials
      ? ssh ? '应用使用本机 Mihomo 建立 SSH 隧道。使用私钥的节点可从 YAML 导入。'
        : useSavedPassword ? '密码已保存在本机。留空沿用已保存的密码，输入新密码可更新。'
        : record ? '更换主机、端口、协议或用户名后，如需认证请重新填写凭据。'
        : '免认证代理可留空。凭据保存在本机 Windows 凭据管理器。'
      : '请使用 G Manager 客户端填写认证信息。'}</small>
  </>
}

export function ProxyTest({ bridge, read, result, setResult, onTesting, disabled = false, label = '测试连接' }: {
  bridge?: Bridge; read: (form: FormData) => ProxyRequest; result: ProxyProbe | null
  setResult: (result: ProxyProbe | null, tested?: ProxyTestRoute) => void; disabled?: boolean; label?: string
  onTesting?: (testing: boolean) => void
}) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; onTesting?.(false) }
  }, [onTesting])
  async function test(event: MouseEvent<HTMLButtonElement>) {
    const form = event.currentTarget.form
    if (!form || !bridge?.test_proxy) return
    setError(''); setResult(null); setBusy(true); onTesting?.(true)
    try {
      const { endpoint, id } = read(new FormData(form))
      const report = await native(bridge.test_proxy(endpoint, id ?? null))
      if (!mounted.current) return
      const current = read(new FormData(form))
      // 测试期间修改类型或认证时，旧结果不再作为当前代理的状态。
      if (JSON.stringify({ endpoint, id }) === JSON.stringify(current)) {
        setResult(report, proxyTestRoute({ endpoint, id }))
      }
    } catch (exception) {
      if (mounted.current) setError(exception instanceof Error ? exception.message : '代理测试失败')
    } finally {
      if (mounted.current) { setBusy(false); onTesting?.(false) }
    }
  }
  const transport = (status: boolean | null) => status === null ? '—' : status ? '通过' : '失败'
  return <div className="span-two proxy-probe">
    <button className="secondary" type="button" disabled={disabled || busy || !bridge?.test_proxy} onClick={test}>{busy ? '正在测试…' : label}</button>
    {error && <p role="alert" className="error-message">{error}</p>}
    {result && <div role="status" className="proxy-probe-result">
      <Badge tone={result.http_ok ? 'green' : 'orange'}>{result.http_ok ? '连接成功' : '未通过连接测试'}</Badge>
      {result.exit_ip && <span>{result.exit_ip}{result.exit_country && ' · ' + country(result.exit_country)}</span>}
      {(result.dns_ok !== null || result.tcp_ok !== null) && <small>DNS {transport(result.dns_ok)} · TCP {transport(result.tcp_ok)} · HTTPS {transport(result.http_ok)}</small>}
      {result.reason && <small>{result.reason}</small>}
    </div>}
  </div>
}

export function ProxyForm({ proxy, bridge, serverMode = false, save, saved, close }: {
  proxy?: ProxyRecord; bridge?: Bridge; serverMode?: boolean
  save: (input: ProxyInput, existing?: ProxyRecord) => Promise<ProxyRecord>
  saved: (record: ProxyRecord, probe: ProxyProbe | null) => Promise<void>; close: () => void
}) {
  const [record, setRecord] = useState(proxy)
  const savedCredential = useSavedProxyCredential(bridge, record)
  const [protocol, setProtocol] = useState(proxy?.protocol ?? 'http')
  const [probe, setProbe] = useState<ProxyProbe | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [testing, setTesting] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (testing) return
    const data = new FormData(event.currentTarget)
    const get = (key: string) => String(data.get(key) ?? '').trim()
    try {
      setError(''); setBusy(true)
      const draft = readProxyDraft(data, protocol, savedCredential)
      const metadata = await proxyMetadata(bridge, draft, {
        name: get('proxy_name'), provider: get('proxy_provider'), expires_on: get('expires_on') || null,
      }, serverMode)
      const connection_probe = probe?.http_ok && probe.exit_ip && probe.exit_country && probe.checked_at
        ? {
            checked_at: probe.checked_at,
            exit_ip: probe.exit_ip,
            exit_country: probe.exit_country,
            endpoint: { host: metadata.host, port: metadata.port, protocol: metadata.protocol },
          }
        : undefined
      const entry = await save({ ...metadata, expected_country: proxy?.expected_country, connection_probe }, record)
      // 保存凭据失败时仍记得台账编号。再次点击保存更新同一条记录。
      setRecord(entry)
      await storeProxyDraft(bridge, entry.id, draft, serverMode)
      await saved(entry, probe)
    } catch (exception) { setError(exception instanceof Error ? exception.message : '代理保存失败') }
    finally { setBusy(false) }
  }
  return <form onSubmit={submit} className="form" onChange={() => setProbe(null)}>
    {error && <p role="alert" className="error-message">{error}</p>}
    <div className="form-grid">
      <ProxyFields record={proxy} protocol={protocol} setProtocol={setProtocol} bridge={bridge} savedCredential={savedCredential} serverMode={serverMode} />
      <label>到期日期<input name="expires_on" type="date" defaultValue={proxy?.expires_on ?? ''} /></label>
      {!serverMode && <ProxyTest bridge={bridge} result={probe} setResult={setProbe} onTesting={setTesting} disabled={busy}
        read={data => ({ endpoint: readProxyDraft(data, String(data.get('proxy_protocol')), savedCredential), id: record?.id })} />}
    </div>
    <div className="form-actions"><button type="button" className="secondary" onClick={close}>取消</button>
      <button className="primary" disabled={busy || testing}>{busy ? '保存中…' : '保存代理'}</button></div>
  </form>
}

export function MihomoForm({ bridge, save, saved }: {
  bridge: Bridge; save: (input: ProxyInput) => Promise<ProxyRecord>; saved: () => Promise<void>
}) {
  const [mode, setMode] = useState<'subscription' | 'api'>('subscription')
  const [endpoint, setEndpoint] = useState<ProxyEndpoint>()
  const [probe, setProbe] = useState<ProxyProbe | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!endpoint) return
    try {
      setError(''); setBusy(true)
      await save({ ...endpoint, expires_on: null })
      await saved()
    } catch (exception) { setError(exception instanceof Error ? exception.message : '代理保存失败') }
    finally { setBusy(false) }
  }
  return <form className="form" onSubmit={submit}>
    {error && <p role="alert" className="error-message">{error}</p>}
    <label>代理来源<select value={mode} onChange={event => {
      setMode(event.target.value as typeof mode); setEndpoint(undefined); setProbe(null)
    }}>
      <option value="subscription">订阅或本地 YAML</option><option value="api">代理平台 API 提取</option>
    </select></label>
    <ProxyNodeSource key={mode} mode={mode} bridge={bridge} onSelected={async picked => {
      setEndpoint(picked); setProbe(null)
    }} />
    {endpoint && <>
      <p className="env-info">已选代理 {endpoint.name}</p>
      <ProxyTest key={endpoint.host + ':' + endpoint.port} bridge={bridge} read={() => ({ endpoint })}
        result={probe} setResult={setProbe} disabled={busy} />
      <button className="primary" disabled={busy}>{busy ? '保存中…' : '添加到代理台账'}</button>
    </>}
  </form>
}
