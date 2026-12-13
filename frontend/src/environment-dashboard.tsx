import { useState } from 'react'
import { AppWindow, Cable, CircleAlert, Clock3, Globe2, Laptop, ListFilter, Loader2, Pencil, Plus, RefreshCw, Search, Smartphone, Unplug, UserRoundCheck, Workflow } from 'lucide-react'
import { Badge, Empty, Source } from './components'
import type { ProxyProbe } from './desktop'
import { AccountTags } from './account-tags'
import { languageLabel } from './environment-choices'
import { GoogleLoginBadge, needsGoogleLogin } from './google-verification'
import { measuredExit, environmentConsistency, desktopRun, isMobile, latestObservation } from './environment-model'
import type { Environment } from './environment-model'
import { BROWSERS, RUN_STATUS, accountEmail, country, locationBasis, time } from './model'
import type { Account, BrowserKind } from './model'
import { EMPTY_WARMUP, WarmupSignal } from './warmup-panel'

const platforms = [
  { kind: 'chrome', title: 'Windows 浏览器', caption: 'Chrome、Edge 独立用户目录', icon: Laptop },
  { kind: 'android', title: 'Android 设备', caption: '以实体 Android 设备核验', icon: Smartphone },
  { kind: 'ios', title: 'iPhone / iPad', caption: '以实体 iPhone 或 iPad 核验', icon: Smartphone },
] as const

export function PlatformIcon({ kind }: { kind: BrowserKind }) {
  const Icon = isMobile(kind) ? Smartphone : kind === 'adspower' ? Laptop : AppWindow
  return <span className={'platform-icon platform-' + kind}><Icon size={18} strokeWidth={1.9} aria-hidden /></span>
}

function googleCountry(environment: Environment) {
  return latestObservation(environment)?.search_country ?? desktopRun(environment)?.search?.estimated_country
}

function exitCountry(environment: Environment) {
  // 优先读实体设备记录，或这条环境的最新浏览器与连接测试结果。
  return latestObservation(environment)?.exit_country ?? measuredExit(environment)?.exit_country
}

type TestConnection = (environment: Environment) => Promise<ProxyProbe> | void

export function ExitSignal({ environment, onTest }: { environment: Environment; onTest?: TestConnection; busy?: boolean }) {
  // 每行独立反馈。切换环境配置时由外层 key 重置，后续更新的出口实测也会取代旧提示。
  const [testing, setTesting] = useState(false)
  const [feedback, setFeedback] = useState<{ checkedAt: number; report?: ProxyProbe; error?: string }>()
  const observation = latestObservation(environment)
  const network = measuredExit(environment)
  const actual = exitCountry(environment)
  const ip = observation?.exit_ip ?? network?.exit_ip
  const source = network && 'source' in network ? network.source : 'browser'
  const label = source === 'proxy_test' ? '代理测试' : source === 'direct_test' ? '直连测试' : '浏览器实测'
  const local = environment.kind === 'chrome' || environment.kind === 'edge'
  const action = environment.proxy_id ? '测试代理' : '测试直连'
  const latest = feedback && network && feedback.checkedAt < Date.parse(network.checked_at) ? undefined : feedback
  async function test() {
    if (testing || !onTest) return
    setTesting(true)
    setFeedback(undefined)
    try {
      const report = await onTest(environment)
      if (report) setFeedback({ report, checkedAt: Date.parse(report.checked_at) })
    } catch (exception) {
      setFeedback({ error: exception instanceof Error ? exception.message : '测试失败，请重试。', checkedAt: Date.now() })
    } finally { setTesting(false) }
  }
  return <div className="env-signal">
    {actual ? <strong>{country(actual)}</strong> : <span className="env-unknown">待检测</span>}
    {observation && (actual || ip) && <small>设备手工记录</small>}
    {!observation && network && (actual || ip) && <small title={time(network.checked_at)}>{latest?.error && '上次记录 · '}{ip ? ip + ' · ' : ''}{label}</small>}
    {network && 'exit_matches_proxy' in network && network.exit_matches_proxy === false && <small className="env-warning">浏览器与代理试连出口不同</small>}
    {observation && ip && <small>{ip}</small>}
    {environment.proxy && <small className="env-proxy" title={environment.proxy.name}>{environment.proxy.name} · {environment.proxy.provider || environment.proxy.protocol.toUpperCase()}</small>}
    {!actual && !ip && !testing && !latest && <small>{(desktopRun(environment)?.browser_network || environment.latest_observation) && !network && !observation ? '配置更新后待复查' : '等待出口记录'}</small>}
    {(local || environment.proxy_id !== null) && <button type="button" className="text-button env-open"
      aria-label={action + ' ' + environment.name} aria-busy={testing} disabled={!onTest || testing || environment.active_network_check?.status === 'queued' || environment.active_network_check?.status === 'running'}
      title={onTest ? '在云端服务器通过该环境的代理测试出口' : '请在服务器运行器页先选择该环境'} onClick={test}>
      <Cable size={13} aria-hidden />{testing ? '测试中…' : environment.active_network_check?.status === 'queued' ? '测试排队中' : action}
    </button>}
    {latest?.error && <small role="alert" className="env-warning">{latest.error}</small>}
    {latest?.report && <div role="status">
      <Badge tone={latest.report.http_ok === true ? 'green' : 'blue'}>{latest.report.http_ok === true ? (local ? '连接成功' : '服务器试连成功') : '已提交服务器检测'}</Badge>
      {latest.report.http_ok === true && <small>{country(latest.report.exit_country)} · {latest.report.exit_ip}</small>}
    </div>}
  </div>
}

type SectionProps = {
  environment: Environment
  onRecheck?: (environment: Environment, scope: 'location' | 'terms') => void
  onOpenUrl?: (environment: Environment, url: string) => void
  busy?: boolean
  browserRunning?: boolean
}
function SectionAction({ environment, scope, busy, browserRunning, onRecheck, checkedAt }: SectionProps & {
  scope: 'location' | 'terms'; checkedAt?: string
}) {
  const label = scope === 'location' ? '检测位置' : '检测条款'
  const active = environment.active_run
  const own = active?.scope === scope
  const last = desktopRun(environment)
  const failed = last?.scope === scope && !active && last.status !== 'completed'
  return <>
    {checkedAt && <small>{time(checkedAt)}</small>}
    {failed && <small className="env-warning">{last.reason || '本次检测未完成'}</small>}
    {onRecheck && environment.account && !isMobile(environment.kind) && <button type="button" className="text-button env-open"
      aria-label={label + ' ' + environment.name} aria-busy={own}
      title={browserRunning ? '请先关闭已打开的独立浏览器再检测' : active ? '该环境已有任务，请等待完成或取消排队' : '仅' + label + '，不更新其他 Google 项和语言'}
      disabled={busy || !!active || !!browserRunning} onClick={() => onRecheck(environment, scope)}>
      <RefreshCw size={13} aria-hidden />{own
        ? (active.status === 'queued' ? (scope === 'location' ? '位置排队中' : '条款排队中')
          : (scope === 'location' ? '位置检测中…' : '条款检测中…'))
        : label}
    </button>}
  </>
}

export function SearchSignal({ environment, onRecheck, onOpenUrl, busy, browserRunning }: SectionProps) {
  const manual = latestObservation(environment)
  const run = desktopRun(environment)
  const search = run?.search
  const code = googleCountry(environment)
  const label = manual?.search_location ?? search?.estimated_location
  const original = manual?.search_source_original ?? search?.source_label_original
  const basis = locationBasis(original, manual?.search_source_chinese ?? search?.source_label_chinese)
  const evidence = manual ? undefined : search?.evidence_url
  // 出口或登录检查提前停止时，本轮尚未读取 Google 的位置页面。
  const pending = run?.completed_at ? '本次未检测' : '待检测'
  const openSource = !isMobile(environment.kind) && onOpenUrl ? (url: string) => onOpenUrl(environment, url) : undefined
  return <div className="env-signal">
    {label ? <strong>{label}</strong> : !code && <span className="env-unknown">{search ? '未读取到位置' : pending}</span>}
    {code === 'CN' ? <Badge tone="red">估算为中国大陆</Badge> : code && (label ? <small>{country(code)}</small> : <strong>{country(code)}</strong>)}
    {basis && <small title={original || undefined}>{basis}</small>}
    {search && label && !basis && <small>未读取到定位依据</small>}
    {manual && (label || code) && <small>手工记录</small>}
    {evidence && <Source url={evidence} onOpen={openSource}>Google 来源</Source>}
    <SectionAction environment={environment} scope="location" checkedAt={search?.checked_at} onRecheck={onRecheck} busy={busy} browserRunning={browserRunning} />
  </div>
}

export function TermsSignal({ environment, onRecheck, onOpenUrl, busy, browserRunning }: SectionProps) {
  const manual = latestObservation(environment)
  const terms = desktopRun(environment)?.terms
  const verified = terms?.signed_in_verified && (terms.terms_country_chinese || terms.terms_country_original)
  const openSource = !isMobile(environment.kind) && onOpenUrl ? (url: string) => onOpenUrl(environment, url) : undefined
  return <div className="env-signal">
    {verified ? <>{terms.terms_country_code === 'CN' ? <Badge tone="red">中国大陆</Badge> : <strong>{verified}</strong>}<Source url={terms.terms_url} onOpen={openSource}>Google 条款</Source></>
      : manual?.terms_country_original ? <><strong>{manual.terms_country_original}</strong><small>手工记录 · 登录未核验</small></>
      : <span className="env-unknown">待检测</span>}
    <SectionAction environment={environment} scope="terms" checkedAt={terms?.checked_at} onRecheck={onRecheck} busy={busy} browserRunning={browserRunning} />
  </div>
}

function EnvironmentStatus({ environment }: { environment: Environment }) {
  if (isMobile(environment.kind)) return latestObservation(environment) ? <Badge tone="blue">已手工记录</Badge> : <Badge>待手机核验</Badge>
  const attempt = environment.pending_account
  if (attempt) {
    const labels = { awaiting_login: '待确认登录', queued: RUN_STATUS.queued[0], running: RUN_STATUS.running[0] }
    return <Badge tone={attempt.status === 'awaiting_login' ? 'orange' : 'blue'}>{labels[attempt.status]}</Badge>
  }
  if (!environment.account) return environment.binding_failure ? <Badge tone="orange">绑定未通过</Badge> : <Badge>待绑定账号</Badge>
  const active = environment.active_run
  if (active && (!active.scope || active.scope === 'all')) return <Badge tone="blue">{active.status === 'queued' ? '排队中' : '检测中'}</Badge>
  const result = environmentConsistency(environment)
  return <><Badge tone={result.tone}>{result.label}</Badge>
    {result.detail && <small className={result.tone === 'red' ? 'env-warning' : undefined}>{result.detail}</small>}
  </>
}

type EnvironmentFilter = 'all' | 'bound' | 'warmup' | 'mainland' | 'pending'
const filters: Record<EnvironmentFilter, string> = {
  all: '所有状态', bound: '已绑定账号', warmup: '自动保活中', mainland: '估算为中国大陆', pending: '出口待核验',
}

function BrowserRuntime({ environment, runtime }: { environment: Environment; runtime?: 'running' | 'closed' | 'unknown' }) {
  if (isMobile(environment.kind)) return <Badge>实体设备</Badge>
  if (environment.active_run?.status === 'running' || environment.pending_account?.status === 'running') return <Badge tone="blue">后台采集</Badge>
  if (runtime === 'running') return <Badge tone="green">运行中</Badge>
  if (runtime === 'closed') return <Badge>已关闭</Badge>
  return <Badge>状态未知</Badge>
}

function BrowserLocale({ environment }: { environment: Environment }) {
  const measured = environment.browser_locale
  const missing = measured ? '未读到' : '未检测'
  const ui = measured?.interface_language
  const pages = measured?.page_languages ?? []
  const first = pages[0]
  const zoneTime = measured?.timezone_checked_at ?? measured?.checked_at
  return <>
    <small className="env-locale"><span>时区</span><span title={measured?.timezone ? `${measured.timezone} · 实测 ${time(zoneTime)}` : undefined}>{measured?.timezone || (measured?.timezone_checked_at === null ? '未检测' : missing)}</span></small>
    <small className="env-locale"><span>界面</span><span title={ui ? `${languageLabel(ui)} (${ui})` : undefined}>{ui || missing}</span></small>
    <small className="env-locale"><span>网页</span><span title={pages.map(tag => `${languageLabel(tag)} (${tag})`).join(' → ')}>
      {first || missing}{pages.length > 1 && ` +${pages.length - 1}`}</span></small>
    {measured && <small className="env-measured" title={`语言实测 · ${time(measured.checked_at)}`}>语言 {time(measured.checked_at)}</small>}
  </>
}

export function EnvironmentDashboard({ environments, loading, onCreate, onBrowser, onOpenUrl, onMobile, onAccount, onGoogleSignIn, onCheck, onRecheck, onWeekly, onWarmup, onWarmupPlan, onWarmupRun, onWarmupInspect, onTestConnection, onLocale, onNetworkCheck, onEdit, runtimes, busy, openingEnvId }: {
  environments: Environment[]
  loading: boolean
  busy: boolean
  openingEnvId?: number | null
  runtimes: Record<number, 'running' | 'closed' | 'unknown'>
  onCreate: (kind?: BrowserKind) => void
  onBrowser?: (environment: Environment) => void
  onOpenUrl?: (environment: Environment, url: string) => void
  onMobile: (environment: Environment) => void
  onAccount: (environment: Environment) => void
  onGoogleSignIn: (environment: Environment) => void
  onCheck: (environment: Environment) => void
  onRecheck?: (environment: Environment, scope: 'location' | 'terms') => void
  onLocale?: (environment: Environment) => void
  onNetworkCheck?: (environment: Environment) => Promise<ProxyProbe> | void
  onWeekly: (account: Account, enabled: boolean) => void
  onWarmup: (account: Account, enabled: boolean) => void
  onWarmupPlan: (account: Account) => void
  onWarmupRun: (account: Account) => void
  onWarmupInspect?: (account: Account) => void
  onTestConnection?: TestConnection
  onEdit: (environment: Environment) => void
}) {
  const [languageId, setLanguageId] = useState<number>()
  const [query, setQuery] = useState('')
  const [platform, setPlatform] = useState('')
  const [filter, setFilter] = useState<EnvironmentFilter>('all')
  const bound = environments.filter(environment => Boolean(environment.account)).length
  const warm = environments.filter(environment => environment.account?.warmup?.enabled).length
  const mainland = environments.filter(environment => googleCountry(environment) === 'CN').length
  const pending = environments.filter(environment => !exitCountry(environment)).length
  const keyword = query.trim().toLocaleLowerCase()
  const visible = environments.filter(environment => {
    if (platform && environment.kind !== platform) return false
    if (filter === 'bound' && !environment.account) return false
    if (filter === 'warmup' && !environment.account?.warmup?.enabled) return false
    if (filter === 'mainland' && googleCountry(environment) !== 'CN') return false
    if (filter === 'pending' && exitCountry(environment)) return false
    return !keyword || [environment.name, environment.external_id, environment.account?.email, environment.account?.email_masked, environment.account?.notes,
      environment.proxy?.name, ...(environment.account?.tags ?? [])]
      .some(value => value?.toLocaleLowerCase().includes(keyword))
  })
  const overview = [
    { id: 'all', label: '全部环境', count: environments.length, icon: Workflow, color: 'blue' },
    { id: 'bound', label: '已绑定账号', count: bound, icon: UserRoundCheck, color: 'green' },
    { id: 'warmup', label: '自动保活中', count: warm, icon: Clock3, color: 'blue' },
    { id: 'mainland', label: '中国大陆估算', count: mainland, icon: CircleAlert, color: 'red' },
    { id: 'pending', label: '出口待核验', count: pending, icon: Unplug, color: 'orange' },
  ] as const

  return <div className="environment-dashboard">
    <div className="env-overview" aria-label="环境状态统计">{overview.map(item =>
      <button key={item.id} type="button" className="env-metric" aria-pressed={filter === item.id} onClick={() => setFilter(item.id)}>
        <span className="env-metric-copy"><span>{item.label}</span><strong>{item.count}</strong></span>
        <span className={'stat-icon ' + item.color}><item.icon size={20} aria-hidden /></span>
      </button>
    )}</div>
    <section className="panel env-panel" aria-labelledby="environment-list-title">
      <div className="env-list-header">
        <div><h2 id="environment-list-title">环境列表</h2><span>{visible.length} 个环境</span></div>
        <div className="env-filterbar">
          <label className="search"><Search size={17} aria-hidden /><input aria-label="搜索环境" placeholder="搜索环境、账号或代理" value={query} onChange={event => setQuery(event.target.value)} /></label>
          <select aria-label="平台筛选" value={platform} onChange={event => setPlatform(event.target.value)}>
            <option value="">全部平台</option>
            {Object.entries(BROWSERS).filter(([kind]) => kind !== 'adspower' || environments.some(item => item.kind === kind))
              .map(([kind, name]) => <option key={kind} value={kind}>{name}</option>)}
          </select>
          <select aria-label="状态筛选" value={filter} onChange={event => setFilter(event.target.value as EnvironmentFilter)}>
            {Object.entries(filters).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
          </select>
        </div>
      </div>
      {visible.length > 0 ? <table className="environment-table">
        <thead><tr><th scope="col">环境</th><th scope="col">Google 账号</th><th scope="col">环境出口国家/地区</th><th scope="col">Google 我的位置</th><th scope="col">条款关联地区</th><th scope="col">浏览器状态</th><th scope="col">自动保活养号</th><th scope="col">环境一致性</th><th scope="col">编辑</th><th scope="col">打开</th></tr></thead>
        <tbody>{visible.map(environment => {
          const browserRunning = runtimes[environment.id] === 'running'
          return <tr key={environment.id}>
          <th scope="row" data-label="环境"><div className="env-name">
            <div className="env-identity"><PlatformIcon kind={environment.kind} /><span><strong>{environment.name}</strong><small title={`${BROWSERS[environment.kind]} · ${environment.external_id}`}>{BROWSERS[environment.kind]} · {environment.external_id}</small></span></div>
              {!isMobile(environment.kind) && <BrowserLocale environment={environment} />}
              {onLocale && ['chrome', 'edge'].includes(environment.kind) && <button type="button" className="text-button env-open"
                disabled={busy || !!environment.active_run || browserRunning}
                title={browserRunning ? '请先关闭已打开的独立浏览器再检测' : '服务器只检测界面和网页语言，不更新时区、位置或条款'}
                onClick={() => { setLanguageId(environment.id); onLocale(environment); window.setTimeout(() => setLanguageId(undefined), 1800) }}><RefreshCw size={12} aria-hidden />{languageId === environment.id ? '已排队…' : '检测语言'}</button>}
          </div></th>
          <td data-label="Google 账号"><div className="env-signal">
            {environment.account ? <>
              <button type="button" className="text-button env-account" onClick={() => onAccount(environment)}
                aria-label={'编辑账号 ' + accountEmail(environment.account)}>{accountEmail(environment.account)}
              </button>
              <GoogleLoginBadge account={environment.account} run={desktopRun(environment)}
                onRelogin={!isMobile(environment.kind) ? () => onGoogleSignIn(environment) : undefined} />
              {environment.account.notes && <small>{environment.account.notes}</small>}
              <AccountTags tags={environment.account.tags} />
            </> : environment.pending_account ? <button type="button" className="text-button" onClick={() => onGoogleSignIn(environment)}>查看待核验</button>
              : isMobile(environment.kind) ? <span className="env-unknown">手工核验</span>
              : <button type="button" className="text-button" onClick={() => onAccount(environment)}>{environment.binding_failure ? '重新验证账号' : '绑定账号'}</button>}
          </div></td>
          <td data-label="环境出口国家/地区"><ExitSignal key={environment.updated_at} environment={environment} onTest={environment.kind === 'chrome' || environment.kind === 'edge' ? async item => {
            if (!onNetworkCheck) throw new Error('请先在服务器运行器页选择该环境。')
            const report = await onNetworkCheck(item)
            return report ?? { checked_at: new Date().toISOString(), http_ok: null, dns_ok: null, tcp_ok: null, exit_country: null, exit_ip: null, reason: '已提交服务器出口检测。' }
          } : undefined} /></td>
          <td data-label="Google 我的位置"><SearchSignal environment={environment} onRecheck={onRecheck} onOpenUrl={onOpenUrl} busy={busy} browserRunning={browserRunning} /></td>
          <td data-label="条款关联地区"><TermsSignal environment={environment} onRecheck={onRecheck} onOpenUrl={onOpenUrl} busy={busy} browserRunning={browserRunning} /></td>
          <td data-label="浏览器状态"><BrowserRuntime environment={environment} runtime={runtimes[environment.id]} />
            {environment.account && !isMobile(environment.kind) && <label className="weekly-control" title="每周检测环境一致性，由云端服务器定期执行">
              <input type="checkbox" role="switch" aria-label={'每周检测 ' + environment.name}
                checked={environment.account.weekly_enabled} disabled={busy || !!environment.active_run}
                onChange={event => { if (environment.account) onWeekly(environment.account, event.target.checked) }} />
              每周检测
            </label>}
            {environment.active_run?.trigger === 'weekly' && <small>{environment.active_run.status === 'running' ? '周检执行中' : '周检排队中'}</small>}
          </td>
          <td data-label="自动保活养号">{environment.account && !isMobile(environment.kind)
            ? <WarmupSignal account={environment.account} warmup={environment.account.warmup ?? EMPTY_WARMUP}
              busy={busy} browserRunning={browserRunning}
              onToggle={enabled => { if (environment.account) onWarmup(environment.account, enabled) }}
              onPlan={() => { if (environment.account) onWarmupPlan(environment.account) }}
              onRun={() => { if (environment.account) onWarmupRun(environment.account) }}
              onInspect={onWarmupInspect ? () => { if (environment.account) onWarmupInspect(environment.account) } : undefined} />
            : <span className="env-unknown">{isMobile(environment.kind) ? '实体设备' : '待绑定账号'}</span>}
          </td>
          <td data-label="环境一致性"><div className="env-signal env-consistency"><EnvironmentStatus environment={environment} />
            {latestObservation(environment) && <small>{time(latestObservation(environment)?.observed_at)}</small>}
            {environment.latest?.scope === 'all' && environment.latest.completed_at && <small>全检 {time(environment.latest.completed_at)}</small>}
            {!environment.pending_account && !environment.account && environment.binding_failure &&
              <small className="env-warning">{environment.binding_failure.reason}</small>}
            {!environment.active_run && desktopRun(environment)?.scope === 'all' && desktopRun(environment)?.reason &&
              <small className="env-warning env-run-reason">{desktopRun(environment)?.reason}</small>}
            {!isMobile(environment.kind) && environment.account && !environment.active_run &&
              needsGoogleLogin(environment.account, desktopRun(environment)) &&
              <button type="button" className="text-button env-open" disabled={busy}
                onClick={() => onGoogleSignIn(environment)}>登录 Google</button>}
            {!isMobile(environment.kind) && environment.account &&
              (!environment.active_run || environment.active_run.status === 'queued') &&
              <button type="button" className="text-button env-open" disabled={busy || (!environment.active_run && browserRunning)}
                title={browserRunning ? '请先关闭已打开的独立浏览器再检测' : '重新检测出口、位置、条款及浏览器语言和时区，并比较结果'}
                onClick={() => onCheck(environment)}>{environment.active_run ? '取消排队' : '检测环境是否一致'}</button>}
          </div></td>
          <td data-label="编辑"><div className="env-row-actions">
            <button type="button" className="secondary env-row-edit" onClick={() => onEdit(environment)}
              aria-label={'编辑环境 ' + environment.name}><Pencil size={13} aria-hidden />编辑环境</button>
          </div></td>
          <td data-label="打开"><div className="env-row-actions env-launch-actions">
            {isMobile(environment.kind) ? <button type="button" className="secondary env-row-edit" disabled={busy}
              onClick={() => onMobile(environment)}><Smartphone size={14} aria-hidden />手机核验</button>
            : (environment.kind === 'chrome' || environment.kind === 'edge') && (() => {
              const opening = openingEnvId === environment.id
              const backgroundRunning = Boolean(environment.active_run)
                || environment.account?.warmup?.state === 'running'
                || ['queued', 'running'].includes(environment.pending_account?.status ?? '')
              const userOpened = runtimes[environment.id] === 'running' && !backgroundRunning
              return <button type="button" className={opening ? 'primary env-row-edit btn-loading' : 'primary env-row-edit'}
                disabled={!onBrowser || opening || backgroundRunning}
                title={opening ? '正在打开独立浏览器…'
                  : backgroundRunning ? '该环境正在后台执行养号或核验，完成后即可打开；也可点左侧自动保活状态手动停止'
                  : userOpened ? '该环境浏览器已打开；各环境相互独立，可直接打开其他环境'
                  : '打开该环境的独立浏览器'}
                onClick={() => onBrowser?.(environment)}>
                {opening ? <><Loader2 size={14} className="spin" aria-hidden />打开中…</>
                  : backgroundRunning ? <><Loader2 size={14} className="spin" aria-hidden />后台运行中</>
                  : <><AppWindow size={14} aria-hidden />{userOpened ? '已打开' : '打开浏览器'}</>}
              </button>
            })()}
          </div></td>
        </tr>
        })}</tbody>
      </table> : loading ? <Empty>正在读取环境…</Empty> : environments.length > 0 ? <Empty><ListFilter size={23} /><strong>没有匹配的环境</strong><button type="button" className="secondary" onClick={() => { setQuery(''); setPlatform(''); setFilter('all') }}>清除筛选</button></Empty>
        : <div className="env-empty">
          <span className="env-empty-icon"><Workflow size={27} aria-hidden /></span><h3>新建第一个环境</h3>
          <p>选择要使用的平台，创建后可绑定 Google 账号和代理。</p>
          <div className="env-starters">{platforms.map(item => <button type="button" key={item.kind} onClick={() => onCreate(item.kind)}>
            <item.icon size={22} aria-hidden /><span><strong>{item.title}</strong><small>{item.caption}</small></span><Plus size={15} aria-hidden />
          </button>)}</div>
        </div>}
    </section>
    <p className="footnote"><Globe2 size={16} aria-hidden /> 一致性按当前配置下的出口、Google 位置和条款地区判断。指定了语言或时区时，还会与实测值对比。历史数据不参与判断。</p>
  </div>
}
