import { useEffect, useState } from 'react'
import { Check, Cloud, KeyRound, RefreshCw, Server, ShieldAlert, Upload } from 'lucide-react'
import { json } from './api'
import type { Environment } from './environment-model'
import { time } from './model'
import type { RunnerRegistryResult, RunnerStatus } from './model'
import { Badge } from './components'

export function ServerRunner({ environments, status, saved, busy, onSave, onRefresh }: {
  environments: Environment[]
  status?: RunnerStatus
  saved?: RunnerRegistryResult
  busy: boolean
  onSave: (environmentIds: number[]) => Promise<RunnerRegistryResult>
  onRefresh: () => Promise<void>
}) {
  const [selected, setSelected] = useState<number[]>([])
  const [dirty, setDirty] = useState(false)
  const [result, setResult] = useState<RunnerRegistryResult>()
  const [saving, setSaving] = useState(false)
  const [profileState, setProfileState] = useState<Record<number, string>>({})
  const [credDrafts, setCredDrafts] = useState<Record<number, { username: string; password: string }>>({})
  const [credState, setCredState] = useState<Record<number, string>>({})
  const [credSaving, setCredSaving] = useState<number | null>(null)

  const eligible = environments.filter(item => item.kind === 'chrome' || item.kind === 'edge')
  const shown = result ?? saved

  useEffect(() => {
    if (!dirty && status) {
      setSelected(status.selected_environment_ids)
    }
  }, [status, dirty])

  const toggle = (id: number) => {
    setDirty(true)
    setSelected(current => current.includes(id)
      ? current.filter(value => value !== id) : [...current, id])
  }

  async function submit() {
    setSaving(true)
    try {
      const reply = await onSave(selected)
      setResult(reply)
      setDirty(false)
      await onRefresh()
    } catch (error) {
      setResult({ saved: false, error: error instanceof Error ? error.message : '保存失败，请稍后重试。' })
    } finally {
      setSaving(false)
    }
  }

  async function uploadProfile(environment: Environment, file?: File) {
    if (!file) return
    setProfileState(current => ({ ...current, [environment.id]: '上传中…' }))
    try {
      const form = new FormData()
      form.set('environment_id', String(environment.id))
      form.set('archive', file)
      const response = await fetch('/api/collector/runner/profile/' + encodeURIComponent(environment.external_id), {
        method: 'POST', body: form, credentials: 'same-origin', cache: 'no-store',
        headers: { 'X-GM-Request': '1' },
      })
      const body = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(body.detail || '浏览器配置上传失败。')
      setProfileState(current => ({ ...current, [environment.id]: '已上传，云端运行器可直接加载' }))
      await onRefresh()
    } catch (error) {
      setProfileState(current => ({ ...current, [environment.id]: error instanceof Error ? error.message : '上传失败' }))
    }
  }

  async function saveProxyCredential(proxyId: number) {
    const draft = credDrafts[proxyId]
    if (!draft?.username.trim() || !draft?.password) {
      setCredState(current => ({ ...current, [proxyId]: '请完整填写代理用户名和密码。' }))
      return
    }
    setCredSaving(proxyId)
    setCredState(current => ({ ...current, [proxyId]: '' }))
    try {
      await json('/api/collector/runner/credentials', 'POST', {
        proxy_id: proxyId,
        username: draft.username.trim(),
        password: draft.password,
      })
      setCredDrafts(current => ({ ...current, [proxyId]: { username: draft.username.trim(), password: '' } }))
      setCredState(current => ({ ...current, [proxyId]: '已保存到服务器 0600 凭据文件并自动热生效' }))
      await onRefresh()
    } catch (error) {
      setCredState(current => ({ ...current, [proxyId]: error instanceof Error ? error.message : '凭据保存失败' }))
    } finally {
      setCredSaving(null)
    }
  }

  const savedSelectedIds = new Set(status?.selected_environment_ids ?? [])
  const serverProxies = Array.from(new Map(
    eligible
      .filter(env => savedSelectedIds.has(env.id) && env.proxy)
      .map(env => [env.proxy!.id, env.proxy!]),
  ).values())

  return <section className="panel" aria-labelledby="runner-title">
    <div className="panel-top"><h2 id="runner-title"><Server size={19} /> 服务器运行器</h2>
      <Badge tone={status?.online ? 'green' : status?.configured ? 'orange' : 'gray'}>
        {status?.online ? '运行器在线' : status?.configured ? '配置已保存 · 运行器离线' : '尚未配置'}
      </Badge>
    </div>
    <p>检测、代理试连和静默养号全部由云端运行器在服务器执行；Windows 只做前端管理，关闭电脑不影响后台任务。</p>
    <div className="banner warning-message"><ShieldAlert size={18} />
      <span><strong>浏览器配置按需迁移。</strong>先勾选并保存要交给服务器的环境，再上传对应环境的 profile ZIP 归档。代理密码不进入台账数据库；需要认证代理时，在下方服务器代理凭据区单独保存。</span>
    </div>
    <div className="actions" style={{ marginBlock: 16 }}>
      <Badge tone="blue"><Cloud size={13} /> 运行位置：云端服务器（{status?.worker_id ?? 'server-runner'}）</Badge>
      <Badge tone={status?.online ? 'green' : 'orange'}>
        {status?.online ? `在线 · 最近心跳 ${time(status.last_heartbeat_at)}` : status?.last_heartbeat_at ? `离线 · 上次心跳 ${time(status.last_heartbeat_at)}` : '等待运行器首次心跳'}
      </Badge>
      <Badge tone="gray">保存后自动热生效，无需重启容器</Badge>
    </div>
    <div className="table-scroll"><table><thead><tr><th>选用</th><th>环境</th><th>代理</th><th>服务器资料</th></tr></thead>
      <tbody>{eligible.map(environment => {
        const profileInfo = status?.profiles?.[String(environment.id)]
        const isSaved = savedSelectedIds.has(environment.id)
        return <tr key={environment.id}>
          <td><input type="checkbox" aria-label={'选择服务器环境 ' + environment.name}
            checked={selected.includes(environment.id)} disabled={busy || saving}
            onChange={() => toggle(environment.id)} /></td>
          <td><strong>{environment.name}</strong><small>{environment.kind === 'edge' ? 'Microsoft Edge' : 'Google Chrome'} · {environment.external_id}</small></td>
          <td>{environment.proxy?.name ?? '直连'}<small>{environment.proxy ? `${environment.proxy.protocol} · ${environment.proxy.host}:${environment.proxy.port}` : '服务器直连出口'}</small></td>
          <td>
            <div className="actions" style={{ gap: 8 }}>
              <Badge tone={profileInfo?.uploaded ? 'green' : 'gray'}>{profileInfo?.uploaded ? '资料已就绪' : '未上传资料'}</Badge>
              <label className="secondary" title={isSaved ? '上传该环境的浏览器配置归档' : '请先勾选并保存服务器环境'}>
                <Upload size={14} />上传 profile ZIP
                <input hidden type="file" accept=".zip,.tar,.gz,.tgz" disabled={busy || saving || !isSaved}
                  onChange={event => { void uploadProfile(environment, event.target.files?.[0]); event.currentTarget.value = '' }} />
              </label>
            </div>
            {profileState[environment.id] && <small>{profileState[environment.id]}</small>}
          </td>
        </tr>
      })}
      {!eligible.length && <tr><td colSpan={4}>暂无 Chrome / Edge 环境。请先在环境总览创建桌面环境。</td></tr>}
      </tbody></table></div>
    <div className="actions" style={{ justifyContent: 'space-between', marginTop: 16 }}>
      <small>已选 {selected.length} 个桌面环境。保存后自动同步云端运行器配置，不会复制本机密码。</small>
      <button className="primary" type="button" disabled={busy || saving || !eligible.length}
        onClick={() => void submit()}><Check size={16} />{saving ? '保存中…' : '保存服务器环境'}</button>
    </div>
    {shown && <div className={shown.saved ? 'banner success-message' : 'banner error-message'} role="status">
      {shown.saved
        ? `服务器清单已保存：${shown.count ?? selected.length} 个环境。云端运行器会在下一轮轮询自动热重载配置。`
        : shown.error ?? '保存失败，请稍后重试。'}
    </div>}

    {serverProxies.length > 0 && <div style={{ marginTop: 24 }}>
      <h3 style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}><KeyRound size={16} /> 服务器代理凭据</h3>
      <div className="table-scroll"><table><thead><tr><th>代理</th><th>状态</th><th>用户名 / 密码（仅存服务器 0600 文件）</th><th>操作</th></tr></thead>
        <tbody>{serverProxies.map(proxy => {
          const hasCred = Boolean(status?.proxy_credentials?.[String(proxy.id)])
          const draft = credDrafts[proxy.id] ?? { username: '', password: '' }
          return <tr key={proxy.id}>
            <td><strong>{proxy.name}</strong><small>{proxy.protocol} · {proxy.host}:{proxy.port}</small></td>
            <td><Badge tone={hasCred ? 'green' : 'gray'}>{hasCred ? '已配置凭据' : '未配置（无认证可留空）'}</Badge></td>
            <td>
              <div className="actions" style={{ gap: 8 }}>
                <input type="text" placeholder="代理用户名" autoComplete="off" value={draft.username}
                  disabled={busy || credSaving === proxy.id}
                  onChange={event => setCredDrafts(current => ({ ...current, [proxy.id]: { ...draft, username: event.target.value } }))} />
                <input type="password" placeholder={hasCred ? '输入新密码以更新' : '代理密码'} autoComplete="new-password" value={draft.password}
                  disabled={busy || credSaving === proxy.id}
                  onChange={event => setCredDrafts(current => ({ ...current, [proxy.id]: { ...draft, password: event.target.value } }))} />
              </div>
              {credState[proxy.id] && <small>{credState[proxy.id]}</small>}
            </td>
            <td>
              <button className="secondary" type="button" disabled={busy || credSaving === proxy.id}
                onClick={() => void saveProxyCredential(proxy.id)}>
                {credSaving === proxy.id ? '保存中…' : '保存凭据'}
              </button>
            </td>
          </tr>
        })}</tbody>
      </table></div>
    </div>}

    <p className="footnote"><RefreshCw size={15} />出口测试可在勾选保存后直接执行；Google 核验和自动养号需先上传对应环境的浏览器资料。</p>
  </section>
}
