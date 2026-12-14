import { useEffect, useId, useState } from 'react'
import type { FormEvent } from 'react'
import { ArrowUpRight, Cable, Check, Copy, Link2, Pencil, Smartphone, Trash2, UserRound } from 'lucide-react'
import { Badge, Confirm, Empty, Modal, Source } from './components'
import { AccountTags, normalizeTags } from './account-tags'
import { ProxyNodeSource } from './desktop'
import type { Bridge, ProxyProbe } from './desktop'
import { ProxyFields, ProxyForm, ProxyTest, proxyMetadata, proxyTestRoute, readProxyDraft, storeProxyDraft } from './proxy-fields'
import type { ProxyTestRoute } from './proxy-fields'
import { languageChoices, SearchChoice, timezoneChoices } from './environment-choices'
import { isMobile } from './environment-model'
import type { BoundAccountInput, ConnectionProbeInput, Environment, EnvironmentSaveInput, Observation, ObservationInput } from './environment-model'
import { BROWSERS, accountEmail, country, locationBasis, time } from './model'
import type { Account, BrowserKind, ProxyInput, ProxyRecord } from './model'

// 预置常见地区供快速查找，所有合法的 ISO 两字母代码仍可直接填写。
const countryCodes = ['CN', 'HK', 'MO', 'TW', 'JP', 'SG', 'US', 'GB', 'CA', 'AU', 'NZ', 'DE', 'FR', 'KR', 'MY', 'TH', 'VN', 'IN', 'NL']
const traceUrl = 'https://www.cloudflare.com/cdn-cgi/trace'
const searchUrl = 'https://www.google.com/search?q=我的位置'
const termsUrl = 'https://policies.google.com/terms?hl=zh-CN'

function fields<T>(event: FormEvent<HTMLFormElement>, extract: (data: FormData, value: (name: string) => string) => T): T {
  event.preventDefault()
  const data = new FormData(event.currentTarget)
  return extract(data, name => String(data.get(name) ?? '').trim())
}
function CountryField({ name, label, value }: { name: string; label: string; value?: string | null }) {
  return <label>{label}<input name={name} autoComplete="off" maxLength={2} pattern="[A-Za-z]{2}" list={name + '-choices'} placeholder="例如 JP" defaultValue={value ?? ''} />
    <datalist id={name + '-choices'}>{countryCodes.map(code => <option key={code} value={code}>{country(code)}</option>)}</datalist>
  </label>
}

function SubmitControls({ busy, close, action, disabled = false }: { busy: boolean; close: () => void; action: string; disabled?: boolean }) {
  return <div className="form-actions"><button className="secondary" type="button" onClick={close}>取消</button><button className="primary" disabled={busy || disabled}>{busy ? '正在保存…' : action}</button></div>
}

type CommonForm = { close: () => void }
type ProxyMode = 'direct' | 'saved' | 'custom' | 'api' | 'subscription'
const proxyRouteFields = new Set(['proxy_mode_choice', 'proxy_id', 'proxy_protocol', 'proxy_host',
  'proxy_port', 'proxy_username', 'proxy_password', 'proxy_host_key'])
export function EnvironmentForm({ environment, initialKind, proxies, bridge, serverMode = false, saveProxy, save, close, onAccount, onDelete, onDetach }: {
  environment?: Environment
  initialKind?: BrowserKind
  proxies: ProxyRecord[]
  bridge?: Bridge
  serverMode?: boolean
  saveProxy: (input: ProxyInput, existing?: ProxyRecord) => Promise<ProxyRecord>
  save: (input: EnvironmentSaveInput) => Promise<void>
  onAccount?: () => void
  onDelete?: () => Promise<void>
  onDetach?: () => Promise<void>
} & CommonForm) {
  const [kind, setKind] = useState(environment?.kind ?? initialKind ?? 'chrome')
  const platformHelp = useId()
  const [detachForPlatform, setDetachForPlatform] = useState(false)
  const platformChanged = Boolean(environment && kind !== environment.kind)
  const platformLocked = Boolean(environment?.active_run || environment?.pending_account)
  const detachRequired = platformChanged && Boolean(environment?.account)
  const [proxy, setProxy] = useState(environment?.proxy_id ?? 0)
  const [mode, setMode] = useState<ProxyMode>(proxy ? 'saved' : 'direct')
  const [protocol, setProtocol] = useState('http')
  const [draft, setDraft] = useState<{ mode: 'api' | 'subscription'; input: ProxyInput }>()
  const [addedProxy, setAddedProxy] = useState<ProxyRecord>()
  const [proxyEditor, setProxyEditor] = useState<ProxyRecord>()
  const [confirming, setConfirming] = useState<'delete' | 'detach'>()
  const [test, setTest] = useState<{ probe: ProxyProbe; route: ProxyTestRoute }>()
  const probe = test?.probe ?? null
  const [testing, setTesting] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(event: FormEvent<HTMLFormElement>) {
    const { data, value } = fields(event, (data, value) => ({ data, value }))
    if (testing) return
    if (platformChanged && (platformLocked || (detachRequired && !detachForPlatform))) {
      setError(platformLocked ? '请先完成或取消当前核验，再切换平台。' : '请先确认解除账号绑定。')
      return
    }
    try {
      setBusy(true); setError('')
      let selectedProxy: ProxyRecord | undefined
      const testedNow = test && JSON.stringify(test.route) === JSON.stringify(proxyTestRoute(proxyRequest(data)))
      if (mode === 'saved') {
        selectedProxy = availableProxies.find(item => item.id === proxy)
        if (!selectedProxy) throw new Error('请选择要绑定的台账代理')
      } else if (mode !== 'direct') {
        let entry = draft?.mode === mode ? draft.input : undefined
        const enteredProxy = mode === 'custom' ? readProxyDraft(data, protocol) : null
        if (enteredProxy) entry = await proxyMetadata(bridge, enteredProxy, {
          name: value('proxy_name'), provider: value('proxy_provider'), expires_on: null,
        }, serverMode)
        if (!entry) throw new Error('请先选择一个代理节点')
        const saved = await saveProxy(entry, addedProxy)
        setAddedProxy(saved)
        if (enteredProxy) await storeProxyDraft(bridge, saved.id, enteredProxy, serverMode)
        selectedProxy = saved
        // 代理创建后如果环境保存遇到错误，下次复用已创建的记录。
        setProxy(saved.id); setMode('saved')
        if (testedNow && probe) setTest({ probe, route: proxyTestRoute({ endpoint: saved, id: saved.id }) })
      }
      // 保存的是对应路线的一次实测。手机仍从真实设备提交自己的出口。
      const connection_probe: ConnectionProbeInput | undefined =
        (kind === 'chrome' || kind === 'edge') && testedNow && probe?.http_ok && probe.exit_ip && probe.exit_country && probe.checked_at
          ? { checked_at: probe.checked_at, exit_ip: probe.exit_ip, exit_country: probe.exit_country,
            endpoint: selectedProxy ? { host: selectedProxy.host, port: selectedProxy.port, protocol: selectedProxy.protocol } : null }
          : undefined
      const externalId = environment?.external_id || value('external_id') || ('env-' + crypto.getRandomValues(new Uint32Array(2)).join('-'))
      await save({ name: value('name'), kind, external_id: externalId, expected_country: null, proxy_id: selectedProxy?.id ?? null, connection_probe,
        detach_account: detachRequired && detachForPlatform ? true : undefined,
        notes: value('notes'), options: { timezone: value('timezone'), interface_language: value('interface_language'),
          page_languages: value('page_languages'), geolocation: value('geolocation'), camera: value('camera'),
          microphone: value('microphone'), notifications: value('notifications') } })
    }
    catch (exception) { setError(exception instanceof Error ? exception.message : '环境保存失败') }
    finally { setBusy(false) }
  }
  const availableProxies = addedProxy && !proxies.some(item => item.id === addedProxy.id) ? [...proxies, addedProxy] : proxies
  const selected = availableProxies.find(item => item.id === proxy)
  function proxyRequest(data: FormData): { endpoint: ReturnType<typeof readProxyDraft> | null; id?: number } {
    const selectedMode = data.get('proxy_mode')
    if (selectedMode === 'direct') return { endpoint: null }
    if (selectedMode === 'custom') return { endpoint: readProxyDraft(data, String(data.get('proxy_protocol'))) }
    const picked = selectedMode === 'saved' ? availableProxies.find(item => item.id === Number(data.get('proxy_id'))) : draft?.input
    if (!picked) throw new Error('请先选择一个代理')
    return { endpoint: { host: picked.host, port: picked.port, protocol: picked.protocol },
      id: 'id' in picked && typeof picked.id === 'number' ? picked.id : undefined }
  }
  return <><form onSubmit={submit} className="form" onChange={event => {
    if (event.target instanceof HTMLElement && proxyRouteFields.has(event.target.getAttribute('name') ?? '')) setTest(undefined)
  }}>
    {error && <p role="alert" className="error-message">{error}</p>}
    <div className="form-grid">
      <label className="span-two">环境名称<input name="name" required maxLength={120} autoFocus defaultValue={environment?.name} placeholder="例如 东京工作环境" /></label>
      <label>平台<select name="kind" value={kind} disabled={platformLocked || busy || testing} aria-describedby={platformHelp} onChange={event => {
        setKind(event.target.value as BrowserKind)
        setDetachForPlatform(false)
        setTest(undefined)
        setError('')
      }}>
        {Object.entries(BROWSERS).filter(([item]) => item !== 'adspower' || environment?.kind === 'adspower' || initialKind === 'adspower')
          .map(([item, label]) => <option key={item} value={item}>{label}</option>)}
      </select></label>
      <label>{kind === 'adspower' ? 'AdsPower 配置 ID' : '环境编号'}
        {environment ? <input name="external_id" readOnly value={platformChanged ? '' : environment.external_id} placeholder="保存后生成新编号" />
          : <input name="external_id" maxLength={64} pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}" required={kind === 'adspower'} placeholder={kind === 'adspower' ? '填写已有配置 ID' : '留空自动生成'} />}
      </label>
      <div id={platformHelp} className="span-two">
        {platformLocked ? <p className="muted">请先完成或取消当前核验，再切换平台。</p>
          : platformChanged && <div className="form">
            <p className="env-info">切换后保留此环境的名称和配置，并分配新的环境编号。旧平台的浏览器资料保留在原位置。</p>
            {detachRequired && <label className="checkbox"><input type="checkbox" name="detach_account" checked={detachForPlatform}
              onChange={event => setDetachForPlatform(event.target.checked)} />确认解除当前 Google 账号绑定。账号台账和以往核验记录会保留。</label>}
          </div>}
      </div>
      <input type="hidden" name="proxy_mode" value={mode} />
      <label className={mode === 'saved' ? '' : 'span-two'}>代理方式<select name="proxy_mode_choice" value={mode} disabled={busy || testing}
        onChange={event => { setMode(event.target.value as ProxyMode); setDraft(undefined); setAddedProxy(undefined) }}>
        <option value="direct">直连（使用当前网络）</option><option value="saved">使用代理台账</option>
        <option value="custom">自定义代理</option><option value="api">代理平台 API 提取</option>
        <option value="subscription">订阅或本地 YAML</option>
      </select></label>
      {mode === 'saved' && <label>台账代理<select name="proxy_id" value={proxy || ''} required onChange={event => setProxy(Number(event.target.value))}>
        <option value="">请选择代理</option>
        {availableProxies.map(item => <option key={item.id} value={item.id}>{item.name} · {item.provider || item.protocol.toUpperCase()}</option>)}
      </select></label>}
      {mode === 'saved' && selected && <div className="span-two env-bound-proxy">
        <span>{selected.host}:{selected.port} · {selected.provider || selected.protocol.toUpperCase()}</span>
        <button type="button" className="secondary" disabled={busy || testing} onClick={() => setProxyEditor(selected)}>
          <Pencil size={14} aria-hidden />编辑此代理
        </button>
      </div>}
      {mode === 'custom' && <ProxyFields protocol={protocol} setProtocol={setProtocol} bridge={bridge} serverMode={serverMode} />}
      {(mode === 'api' || mode === 'subscription') && <>
        <ProxyNodeSource key={mode} mode={mode} bridge={bridge} onSelected={async endpoint => {
          setTest(undefined); setDraft({ mode, input: { ...endpoint, expires_on: null } })
        }} />
        {draft?.mode === mode && <p className="span-two env-info" role="status">已选代理 {draft.input.name}</p>}
      </>}
      {!serverMode && <ProxyTest key={mode + ':' + (draft?.input.host ?? '') + ':' + (draft?.input.port ?? '')}
        bridge={bridge} result={probe} onTesting={setTesting}
        setResult={(next, route) => setTest(next && route ? { probe: next, route } : undefined)}
        disabled={busy || (mode === 'saved' && !proxy) ||
          ((mode === 'api' || mode === 'subscription') && draft?.mode !== mode)}
        label={mode === 'direct' ? '测试当前网络' : '测试连接'} read={proxyRequest} />}
      <SearchChoice name="timezone" label="时区" choices={timezoneChoices} initial={environment ? environment.options?.timezone ?? '' : undefined} preview={probe?.timezone} />
      <SearchChoice name="interface_language" label="界面语言" choices={languageChoices} initial={environment ? environment.options?.interface_language ?? '' : undefined} preview={probe?.interface_language} />
      <SearchChoice name="page_languages" label="网页首选语言" choices={languageChoices} initial={environment ? environment.options?.page_languages ?? '' : undefined} preview={probe?.page_languages} multiple />
      {([['geolocation', '位置权限'], ['camera', '摄像头'], ['microphone', '麦克风'], ['notifications', '通知权限']] as const).map(([key, label]) =>
        <label key={key}>{label}<select name={key} defaultValue={environment?.options?.[key] ?? 'ask'}>
          <option value="ask">询问</option><option value="block">阻止</option><option value="allow">允许</option>
        </select></label>
      )}
      <p className="span-two muted">Windows 独立浏览器应用这些设置。手机和外部浏览器请在对应设备或客户端中设置。</p>
      <label className="span-two">备注<textarea name="notes" maxLength={1000} rows={2} defaultValue={environment?.notes} /></label>
    </div>
    {isMobile(kind) && <p className="env-info"><Smartphone size={17} aria-hidden />在实体设备上打开核验链接并记录。代理由该设备连接，后台保存对应关系。</p>}
    {kind === 'adspower' && <p className="env-info"><LaptopLabel />使用本机 AdsPower 中已经建立的配置。代理需与该配置内设置对应。</p>}
    {environment?.account && <div className="env-edit-actions">
      <span>Google 账号 {accountEmail(environment.account)}</span>
      <button className="text-button" type="button" onClick={onAccount}>编辑账号</button>
      <button className="text-button" type="button" disabled={busy || Boolean(environment.active_run)}
        onClick={() => setConfirming('detach')}>解除绑定</button>
    </div>}
    <div className="env-edit-footer">
      {environment && <button type="button" className="text-button danger-text" disabled={busy || Boolean(environment.account)}
        title={environment.account ? '先解除 Google 账号绑定' : undefined} onClick={() => setConfirming('delete')}>
        <Trash2 size={15} aria-hidden />删除环境
      </button>}
      <SubmitControls busy={busy} disabled={testing || (detachRequired && !detachForPlatform)} close={close} action={environment ? '保存环境' : '创建环境'} />
    </div>
  </form>
  {proxyEditor && <Modal title="编辑台账代理" close={() => setProxyEditor(undefined)}>
    <p className="proxy-edit-note muted">保存代理后，使用这条台账代理的环境都会应用修改。</p>
    <ProxyForm proxy={proxyEditor} bridge={bridge} serverMode={serverMode} close={() => setProxyEditor(undefined)} save={saveProxy} saved={async (record, report) => {
      setTest(report ? { probe: report, route: proxyTestRoute({ endpoint: record, id: record.id }) } : undefined)
      setProxyEditor(undefined)
    }} />
  </Modal>}
  {confirming && environment && <Modal title={confirming === 'delete' ? '删除环境' : '解除账号绑定'} close={() => setConfirming(undefined)}>
    <Confirm label={environment.name} color={confirming === 'delete' ? 'danger' : 'secondary'}
      action={confirming === 'delete' ? '确认删除环境' : '解除绑定'}
      prompt={confirming === 'detach' ? '解除后可在其他环境重新绑定同一账号。' : undefined}
      close={() => setConfirming(undefined)} confirm={async () => {
        await (confirming === 'delete' ? onDelete?.() : onDetach?.())
        setConfirming(undefined)
      }} />
  </Modal>}
  </>
}
function LaptopLabel() { return <Cable size={17} aria-hidden /> }

const bindDraftKey = (environmentId: number) => `gm_bind_draft_${environmentId}`

function loadBindDraft(environmentId: number): Partial<BoundAccountInput> | null {
  try {
    const raw = window.localStorage.getItem(bindDraftKey(environmentId))
    if (!raw) return null
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? parsed : null
  } catch {
    return null
  }
}

function saveBindDraft(environmentId: number, draft: BoundAccountInput): void {
  try {
    window.localStorage.setItem(bindDraftKey(environmentId), JSON.stringify({
      email: draft.email ?? '',
      tags: Array.isArray(draft.tags) ? draft.tags : [],
      notes: draft.notes ?? '',
      weekly_enabled: Boolean(draft.weekly_enabled),
    }))
  } catch {}
}

function clearBindDraft(environmentId: number): void {
  try {
    window.localStorage.removeItem(bindDraftKey(environmentId))
  } catch {}
}

export function BoundAccountForm({ environment, currentAccount, save, close, opensGoogle }: {
  environment?: Environment
  currentAccount?: Account
  save: (input: BoundAccountInput) => Promise<void>
  opensGoogle?: boolean
} & CommonForm) {
  const account = currentAccount ?? environment?.account
  const draft = !account && environment ? loadBindDraft(environment.id) : null
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [tags, setTags] = useState(account?.tags ?? (Array.isArray(draft?.tags) ? draft.tags : []))
  const [newTag, setNewTag] = useState('')
  useEffect(() => {
    if (account && environment) clearBindDraft(environment.id)
  }, [account, environment])
  function validateTags() {
    const updated = normalizeTags([...tags, newTag])
    if (updated.length > 12 || updated.some(tag => Array.from(tag).length > 32)) {
      throw new Error('最多添加 12 个标签，每个最多 32 个字符。')
    }
    return updated
  }
  function addTags() {
    try {
      setTags(validateTags())
      setNewTag('')
      setError('')
    } catch (exception) { setError(exception instanceof Error ? exception.message : '无法添加标签。') }
  }
  async function commit(action: () => Promise<void>) {
    try { setBusy(true); setError(''); await action() }
    catch (exception) { setError(exception instanceof Error ? exception.message : '账号保存失败') }
    finally { setBusy(false) }
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    const data = fields(event, (data, value) => ({
      email: value('email') || undefined, notes: value('notes'),
      weekly_enabled: environment && !isMobile(environment.kind) ? data.has('weekly_enabled') : account?.weekly_enabled,
    }))
    const payload: BoundAccountInput = { ...data, tags: validateTags() }
    if (!account && environment) saveBindDraft(environment.id, payload)
    await commit(() => save(payload))
  }
  return <div className="form">
    {environment && <p className="env-info"><UserRound size={17} aria-hidden />{environment.name} · {BROWSERS[environment.kind]}</p>}
    {error && <p role="alert" className="error-message">{error}</p>}
    {!account && <p className="muted">Google 登录通过核验后，账号才会显示在环境和台账中。</p>}
    <form className="form" onSubmit={submit}>
      <div className="form-grid">
        {account?.email ? <label className="span-two">Google 邮箱<input readOnly value={account.email} /><small>如需更换账号，解除现有绑定后发起新的登录核验。</small></label>
          : <label className="span-two">{account ? '补全邮箱' : 'Google 邮箱'}<input name="email" type="email" required={!account}
            defaultValue={!account ? (draft?.email ?? '') : undefined}
            placeholder={account?.email_masked ?? 'name@example.com'} autoComplete="off" maxLength={254} />
            {account && <small>选填。填写这条记录的原有邮箱，验证一致后显示完整地址。</small>}</label>}
        <div className="span-two account-tag-editor">
          <label htmlFor="account-tag-input">标签</label>
          <AccountTags tags={tags} onRemove={tag => setTags(current => current.filter(item => item !== tag))} />
          <div className="account-tag-actions">
            <input id="account-tag-input" value={newTag} onChange={event => setNewTag(event.target.value)}
              placeholder="输入标签，支持用逗号分隔" maxLength={400} onKeyDown={event => {
                if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  addTags()
                }
              }} />
            <button className="secondary" type="button" disabled={!newTag.trim() || busy} onClick={addTags}>添加标签</button>
          </div>
        </div>
        <label className="span-two">备注<textarea name="notes" maxLength={1000} rows={2} defaultValue={account?.notes ?? draft?.notes ?? ''} /></label>
        {environment && !isMobile(environment.kind) && <label className="checkbox span-two"><input name="weekly_enabled" type="checkbox" defaultChecked={account ? account.weekly_enabled : Boolean(draft?.weekly_enabled)} />每周核验</label>}
      </div>
      <SubmitControls busy={busy} close={close} action={account ? '保存账号' : opensGoogle ? '开始 Google 登录核验' : '继续登录核验'} />
    </form>
  </div>
}

function localInputTime() {
  // datetime-local 需要本地墙钟时间，提交时统一转换成附有时区的 ISO 时间。
  const now = new Date()
  return new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
}
export function ObservationForm({ environment, save, close }: {
  environment: Environment
  save: (input: ObservationInput) => Promise<void>
} & CommonForm) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(event: FormEvent<HTMLFormElement>) {
    const data = fields(event, (_data, value) => ({
      observed_at: new Date(value('observed_at')).toISOString(),
      exit_ip: value('exit_ip') || null, exit_country: value('exit_country').toUpperCase() || null,
      search_location: value('search_location') || null, search_source_original: value('search_source_original') || null,
      terms_country_original: value('terms_country_original') || null, terms_effective_date: value('terms_effective_date') || null,
      notes: value('notes'),
    }))
    try { setBusy(true); setError(''); await save(data) }
    catch (exception) { setError(exception instanceof Error ? exception.message : '核验记录保存失败') }
    finally { setBusy(false) }
  }
  return <form onSubmit={submit} className="form">
    <p className="env-info"><Smartphone size={17} aria-hidden />使用 {BROWSERS[environment.kind]} 设备实际看到的结果。提交结果保留「手工记录」来源。</p>
    <div className="env-links"><Source url={traceUrl}>查看设备出口</Source><Source url={searchUrl}>Google 我的位置</Source><Source url={termsUrl}>Google 服务条款</Source></div>
    {error && <p role="alert" className="error-message">{error}</p>}
    <div className="form-grid">
      <label className="span-two">观察时间<input name="observed_at" type="datetime-local" required defaultValue={localInputTime()} /></label>
      <label>设备出口 IP<input name="exit_ip" maxLength={45} placeholder="填入详情页的 ip 一行" /></label>
      <CountryField name="exit_country" label="设备出口国家/地区" />
      <label>Google 我的位置<input name="search_location" maxLength={240} placeholder="例如 Tokyo, Japan" /></label>
      <label>估算依据原文<input name="search_source_original" maxLength={240} placeholder="例如 From your IP address" /></label>
      <label>Google 服务条款所示地区<input name="terms_country_original" maxLength={160} placeholder="例如 日本" /></label>
      <label>条款生效日期<input name="terms_effective_date" type="date" /></label>
      <label className="span-two">备注<textarea name="notes" maxLength={1000} rows={2} /></label>
    </div>
    <SubmitControls busy={busy} close={close} action="保存观察记录" />
  </form>
}

function MobileAccess({ issueTicket }: { issueTicket: () => Promise<{ token: string; expires_at: string }> }) {
  const [ticket, setTicket] = useState<{ link: string; expiresAt: string }>()
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState('')
  function expired() { return ticket ? Date.parse(ticket.expiresAt) <= Date.now() : false }
  async function issue() {
    try {
      setBusy(true); setError(''); setCopied(false)
      const result = await issueTicket()
      const link = window.location.origin + '/mobile/#' + encodeURIComponent(result.token)
      setTicket({ link, expiresAt: result.expires_at })
    } catch (exception) { setError(exception instanceof Error ? exception.message : '手机链接生成失败') }
    finally { setBusy(false) }
  }
  async function copy() {
    if (!ticket || expired()) return
    try { await navigator.clipboard.writeText(ticket.link); setCopied(true) }
    catch { setError('请选中链接手动复制。') }
  }
  return <div className="env-ticket">
    <button type="button" className="primary" disabled={busy} onClick={() => void issue()}><Link2 size={16} aria-hidden />{busy ? '正在生成…' : ticket ? '重新生成手机链接' : '生成手机核验链接'}</button>
    <small>在对应手机浏览器打开，20 分钟内可提交一次。</small>
    {ticket && !expired() && <div className="env-ticket-controls"><input readOnly aria-label="手机核验链接" value={ticket.link} onFocus={event => event.currentTarget.select()} /><button className="secondary" type="button" onClick={() => void copy()}>{copied ? <Check size={15} /> : <Copy size={15} />}{copied ? '已复制' : '复制'}</button>
      <a className="secondary" href={ticket.link} target="_blank" rel="noopener noreferrer">在此设备打开 <ArrowUpRight size={15} /></a>
    </div>}
    {error && <p role="alert" className="error-message">{error}</p>}
  </div>
}

function ObservationHistory({ observations }: { observations: Observation[] }) {
  return <section className="env-observations"><h3>手机观察记录</h3>
    {observations.length ? observations.map(observation => <details key={observation.id} className="detail-card"><summary>{time(observation.observed_at)} <Badge tone="blue">手工记录</Badge></summary><dl>
      <dt>设备出口</dt><dd>{country(observation.exit_country)}{observation.exit_ip ? ' · ' + observation.exit_ip : ''}</dd>
      <dt>Google 我的位置</dt><dd>{observation.search_location || '—'}</dd><dt>定位依据</dt><dd>{locationBasis(observation.search_source_original, observation.search_source_chinese) || '—'}</dd>
      <dt>Google 服务条款</dt><dd>{observation.terms_country_original || '—'}{observation.terms_effective_date ? ' · ' + observation.terms_effective_date : ''}</dd>
      {observation.notes && <><dt>备注</dt><dd>{observation.notes}</dd></>}
    </dl></details>) : <Empty>暂无手机观察记录。</Empty>}
  </section>
}

export function MobileEnvironmentPanel({ observations, issueTicket, onObserve }: {
  observations: Observation[]
  issueTicket: () => Promise<{ token: string; expires_at: string }>
  onObserve: () => void
}) {
  return <div className="form">
    <section className="env-instructions">
      <p>用对应手机打开核验链接，检测实际出口并填写观察结果。手机结果标记为手工记录。</p>
      <MobileAccess issueTicket={issueTicket} />
      <button type="button" className="text-button" onClick={onObserve}>录入已有结果</button>
    </section>
    <ObservationHistory observations={observations} />
  </div>
}
