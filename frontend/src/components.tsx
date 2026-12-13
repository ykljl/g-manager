import { useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { ExternalLink, Image, X } from 'lucide-react'
import { request, sourceLink } from './api'
import { ACCOUNT_TYPES, BROWSERS, PRODUCT_STATUS, country, time } from './model'
import type { Account, AccountInput, Product, ProxyRecord, Tone } from './model'

export function Badge({ tone = 'gray', children }: { tone?: Tone; children: ReactNode }) {
  return <span className={'badge ' + tone}><span className="dot" />{children}</span>
}
export function Source({ url, children = '官方来源', onOpen }: { url?: string | null; children?: ReactNode; onOpen?: (url: string) => void }) {
  const href = sourceLink(url)
  if (!href) return null
  if (onOpen) {
    return <button type="button" className="text-button source" title="在对应环境的独立浏览器中打开"
      onClick={() => onOpen(href)}>{children}<ExternalLink size={12} /></button>
  }
  return <a className="source" href={href} target="_blank" rel="noopener noreferrer">{children}<ExternalLink size={12} /></a>
}
export function ProductBadge({ product }: { product?: Product }) {
  if (!product) return <Badge>待核验</Badge>
  const [label, tone] = PRODUCT_STATUS[product.status] ?? PRODUCT_STATUS.unknown
  return <Badge tone={tone}>{label}</Badge>
}
export function ProductDetails({ product }: { product: Product }) {
  return <div className="product-details">
    <ProductBadge product={product} />
    <p>{product.reason}</p>
    <small>名单核验时间 {time(product.fetched_at)} · {ACCOUNT_TYPES[product.account_type ?? 'unknown']}</small>
    <Source url={product.source_url} />
  </div>
}
export function Empty({ children }: { children: ReactNode }) { return <div className="empty">{children}</div> }

// 原生模态框负责键盘焦点与 Esc。关闭后浏览器会把焦点还给原来的按钮。
export function Modal({ title, close, children, wide = false }: { title: string; close: () => void; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current
    if (dialog && !dialog.open) dialog.showModal()
    return () => dialog?.close()
  }, [])
  return <dialog ref={ref} className={wide ? 'modal wide' : 'modal'} aria-label={title}
    onCancel={event => { event.preventDefault(); event.stopPropagation(); close() }}>
    <header className="modal-head"><h2>{title}</h2><button className="icon-button" aria-label="关闭" onClick={close}><X size={20} /></button></header>
    <div className="modal-body">{children}</div>
  </dialog>
}

export function Confirm({ label, color, action = '删除记录', prompt, close, confirm }: {
  label: string; color: string; action?: string; prompt?: string; close: () => void; confirm: () => Promise<void>
}) {
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  return <div className="form">
    <p>{prompt ?? ('确认删除「' + label + '」的台账记录？')}</p>
    {error && <p className="error-message" role="alert">{error}</p>}
    <div className="form-actions">
      <button className="secondary" type="button" disabled={pending} onClick={close}>取消</button>
      <button className={color} type="button" disabled={pending} onClick={async () => {
        try { setError(''); setPending(true); await confirm() }
        catch (exception) { setError(exception instanceof Error ? exception.message : '操作失败') }
        finally { setPending(false) }
      }}>{pending ? '处理中…' : action}</button>
    </div>
  </div>
}

// 截图先走受保护的 API，再转换成只在当前页面有效的 URL。卸载时释放，且永远不把令牌嵌入链接。
export function Evidence({ path, label }: { path?: string | null; label: string }) {
  const [opened, setOpened] = useState(false)
  const [url, setUrl] = useState('')
  const [error, setError] = useState('')
  useEffect(() => {
    if (!opened || !path || !/^\/api\/evidence\/[a-z0-9-]+$/i.test(path)) return
    const controller = new AbortController()
    let objectUrl = ''
    request(path, { signal: controller.signal }).then(async response => {
      if (response.headers.get('content-type')?.split(';')[0] !== 'image/png') throw new Error('截图格式无效')
      const blob = await response.blob()
      if (controller.signal.aborted) return
      objectUrl = URL.createObjectURL(blob)
      setUrl(objectUrl)
    }).catch(() => { if (!controller.signal.aborted) setError('无法加载截图，请检查采集结果或访问权限。') })
    return () => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl) }
  }, [opened, path])
  if (!path) return <small>截图未采集</small>
  return <div className="evidence">
    <button type="button" className="text-button" onClick={() => { setUrl(''); setError(''); setOpened(!opened) }}><Image size={15} />{opened ? '收起截图' : '查看证据截图'}</button>
    {opened && (error ? <p role="alert">{error}</p> : url ? <img src={url} alt={label} /> : <p role="status">正在加载截图…</p>)}
  </div>
}

export function AccountForm({ account, proxies, save, close }: { account?: Account; proxies: ProxyRecord[]; save: (input: AccountInput) => Promise<void>; close: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const value = (key: string) => String(data.get(key) ?? '').trim()
    const proxyId = value('proxy_id')
    const input: AccountInput = {
      code: value('code'), name: value('name'), account_type: value('account_type') as AccountInput['account_type'],
      group_name: value('group_name'), notes: value('notes'), browser_kind: value('browser_kind') as AccountInput['browser_kind'],
      browser_profile_id: value('browser_profile_id'), proxy_id: proxyId ? Number(proxyId) : null, weekly_enabled: data.has('weekly_enabled'),
    }
    if (value('email')) input.email = value('email')
    try { setBusy(true); setError(''); await save(input) }
    catch (exception) { setError(exception instanceof Error ? exception.message : '账号保存失败') }
    finally { setBusy(false) }
  }
  return <form onSubmit={submit} className="form">
    {error && <p role="alert" className="error-message">{error}</p>}
    <div className="form-grid">
      <label>账号编号<input name="code" required maxLength={48} defaultValue={account?.code} /></label>
      <label>备注名称<input name="name" required maxLength={120} defaultValue={account?.name} /></label>
      <label>Google 邮箱<input name="email" type="email" autoComplete="off" maxLength={254} required={!account} placeholder={account?.email_masked ?? 'name@example.com'} /><small>{account ? '留空以保留原邮箱' : '后台仅显示脱敏邮箱'}</small></label>
      <label>账号类型<select name="account_type" defaultValue={account?.account_type ?? 'unknown'}>{Object.entries(ACCOUNT_TYPES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      <label>浏览器<select name="browser_kind" defaultValue={account?.browser_kind ?? 'chrome'}>{Object.entries(BROWSERS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      <label>配置文件 ID<input name="browser_profile_id" required maxLength={128} defaultValue={account?.browser_profile_id ?? undefined} /></label>
      <label>分组<input name="group_name" maxLength={80} defaultValue={account?.group_name} /></label>
      <label>绑定代理<select name="proxy_id" defaultValue={account?.proxy_id ?? ''}><option value="">未绑定</option>{proxies.map(proxy => <option key={proxy.id} value={proxy.id}>{proxy.name} · {proxy.provider || proxy.protocol.toUpperCase()}</option>)}</select></label>
      <label className="span-two">备注<textarea name="notes" maxLength={1000} rows={3} defaultValue={account?.notes} /></label>
      <label className="checkbox span-two"><input name="weekly_enabled" type="checkbox" defaultChecked={account?.weekly_enabled} />每周核验</label>
    </div>
    <div className="form-actions"><button className="secondary" type="button" onClick={close}>取消</button><button className="primary" disabled={busy}>{busy ? '保存中…' : '保存账号'}</button></div>
  </form>
}
