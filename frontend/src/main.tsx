import { StrictMode, useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { Bell, BookOpen, ChevronRight, CircleAlert, CircleCheck, CircleHelp, Download, ExternalLink, Globe, History, Info, Loader2, Workflow, ListChecks, LogOut, Network, Play, Plus, Radar, RefreshCw, Search, ShieldCheck, Trash2, Upload, Users } from 'lucide-react'
import { native, useDesktop } from './desktop'
import type { ProxyProbe } from './desktop'
import { ApiError, json, request, systemMode, systemUpdate } from './api'
import { Badge, Confirm, Empty, Modal, ProductBadge, Source } from './components'
import { AccountTags } from './account-tags'
import { GoogleLoginBadge, needsGoogleLogin } from './google-verification'
import { MihomoForm, ProxyForm } from './proxy-fields'
import { LoginForm } from './login-form'
import { parseAccounts } from './csv'
import { AccountDetails, RunSummary } from './details'
import { EnvironmentDashboard } from './environment-dashboard'
import { BoundAccountForm, EnvironmentForm, MobileEnvironmentPanel, ObservationForm } from './environment-panels'
import { desktopRun, isMobile } from './environment-model'
import type { BoundAccountInput, Environment, EnvironmentDetailsResponse, EnvironmentSaveInput, PendingAccount } from './environment-model'
import { BROWSERS, PRODUCTS, RUN_STATUS, accountEmail, country, locationBasis, time, tone } from './model'
import type { Account, AccountInput, AuditLog, BrowserKind, CatalogItem, Notice, Product, ProxyInput, ProxyRecord, Run, Snapshot, SystemInfo, SystemUpdateInfo } from './model'
import { EMPTY_WARMUP, WarmupDetailPanel, WarmupPlanForm } from './warmup-panel'
import './style.css'
import './environment.css'

type Page = 'environments' | 'accounts' | 'proxies' | 'catalog' | 'notifications' | 'audit'
type GoogleSignInDialog = {
  type: 'google-sign-in'
  environment: Environment
  provisional: boolean
  pending?: boolean
  message?: string
  error?: string
}
type LoginWatchEntry = {
  stage: 'launching' | 'opened' | 'verifying'
  startedAt: number
  openedAt?: number
  sawActiveRun?: boolean
}
type Dialog = { type: 'mihomo' } | { type: 'account-edit'; account: Account }
  | { type: 'warmup-plan'; account: Account }
  | { type: 'warmup-detail'; account: Account }
  | { type: 'about' }
  | GoogleSignInDialog
  | { type: 'environment-edit'; environment?: Environment; initialKind?: BrowserKind }
  | { type: 'environment-mobile'; info: EnvironmentDetailsResponse }
  | { type: 'environment-observe' | 'environment-bind'; environment: Environment } | { type: 'account-detail'; account: Account; history: Run[]; beforeId?: number | null }
  | { type: 'proxy-edit'; proxy?: ProxyRecord } | { type: 'catalog-history'; catalog: CatalogItem; snapshots: Snapshot[] }
  | { type: 'account-delete'; account: Account } | { type: 'proxy-delete'; proxy: ProxyRecord } | { type: 'import' }
  | { type: 'notifications-clear' } | { type: 'audit-clear' }
  | { type: 'remote-browser'; environment: Environment; vncUrl: string }
const pages = [
  { key: 'environments', title: '环境总览', icon: Workflow },
  { key: 'accounts', title: '账号台账', icon: Users },
  { key: 'proxies', title: '代理管理', icon: Network },
  { key: 'catalog', title: '官方支持名单', icon: BookOpen },
  { key: 'notifications', title: '通知中心', icon: Bell },
  { key: 'audit', title: '审计日志', icon: History },
] as const
const messages = {
  environments: '管理独立浏览器与实体设备，核对环境出口、Google 我的位置和条款关联地区。',
  accounts: '查看每个账号的地区信号、定位依据和 Google 产品支持状态。',
  proxies: '管理环境可用的代理，查看代理连通性和出口试连。',
  catalog: 'Google 官方名单独立更新。记录每次成功核验及名单变更。',
  notifications: '查看安全验证、地区变化和采集异常。',
  audit: '查看台账、代理和检测任务的操作记录。',
}
const getProducts = (account: Account) => account.products ?? account.latest?.products ?? []
const risk = (account: Account) => account.latest?.search?.estimated_country === 'CN'
  || (account.latest?.terms?.signed_in_verified && account.latest.terms.terms_country_code === 'CN')
  || getProducts(account).some(product => product.status === 'unsupported')
  || account.indicators?.some(item => tone(item.level) === 'red')
const ready = (account: Account) => account.latest?.terms?.signed_in_verified && PRODUCTS.every(product =>
  getProducts(account).some(entry => product.id === entry.product_id && entry.status === 'supported')) &&
  !account.indicators?.some(item => ['orange', 'red', 'yellow'].includes(tone(item.level)))
const queueing = (account: Account) => ['queued', 'pending', 'running'].includes(account.status) || ['queued', 'pending', 'running'].includes(account.latest?.status ?? '')
const unread = (notice: Notice) => notice.is_read === undefined ? !notice.read_at : !notice.is_read

function App() {
  const desktop = useDesktop()
  // 会话由浏览器 Cookie 保存，页面本身只维护是否已登录。
  const [signedIn, setSignedIn] = useState(false)
  const [sessionChecked, setSessionChecked] = useState(false)
  const [environments, setEnvironments] = useState<Environment[]>([])
  const [runtimes, setRuntimes] = useState<Record<number, 'running' | 'closed' | 'unknown'>>({})
  const [systemInfo, setSystemInfo] = useState<SystemInfo>({ mode: 'local' })
  const [updateInfo, setUpdateInfo] = useState<SystemUpdateInfo | null>(null)
  const [updateDismissed, setUpdateDismissed] = useState(false)
  const [checkingUpdate, setCheckingUpdate] = useState(false)
  const deployMode = systemInfo.mode === 'server' ? 'server' : 'local'
  const [accounts, setAccounts] = useState<Account[]>([])
  const [proxies, setProxies] = useState<ProxyRecord[]>([])
  const [catalog, setCatalog] = useState<CatalogItem[]>([])
  const [notices, setNotices] = useState<Notice[]>([])
  const [noticeCount, setNoticeCount] = useState(0)
  const [logs, setLogs] = useState<AuditLog[]>([])
  const [page, setPage] = useState<Page>('environments')
  const [query, setQuery] = useState('')
  const [tag, setTag] = useState('')
  const [filter, setFilter] = useState('')
  const [selected, setSelected] = useState<number[]>([])
  const [dialog, setDialog] = useState<Dialog>()
  // 代理不通的确认放在页面中心的模态框里，不用浏览器自带的 confirm。
  const [proxyPrompt, setProxyPrompt] = useState<{ message: string; resolve: (open: boolean) => void }>()
  function askProxyConfirm(message: string) {
    return new Promise<boolean>(resolve => setProxyPrompt({ message, resolve }))
  }
  function answerProxy(open: boolean) {
    proxyPrompt?.resolve(open)
    setProxyPrompt(undefined)
  }
  const [pending, setPending] = useState(false)
  const [openingEnvId, setOpeningEnvId] = useState<number | null>(null)
  const [loginWatch, setLoginWatch] = useState<Record<number, LoginWatchEntry>>({})
  const loginWatchRef = useRef<Record<number, LoginWatchEntry>>({})
  loginWatchRef.current = loginWatch
  const queuedAutoVerifyRef = useRef<Set<number>>(new Set())
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const close = () => setDialog(undefined)
  const checkUpdate = useCallback(async (force = false) => {
    setCheckingUpdate(true)
    try {
      const data = await systemUpdate(force)
      setUpdateInfo(data)
      if (data.has_update) setUpdateDismissed(false)
    } catch { /* 网络离线时不打断正常工作台。 */ }
    finally { setCheckingUpdate(false) }
  }, [])
  const watchingBinding = dialog?.type === 'google-sign-in' && dialog.provisional
  const watchingLogin = Object.keys(loginWatch).length > 0
  const weeklyEnabled = environments.some(item => item.account?.weekly_enabled)
  const warmupEnabled = environments.some(item => item.account?.warmup?.enabled)
  const watchLoginEnv = useCallback((envId: number, stage: 'launching' | 'opened') => {
    queuedAutoVerifyRef.current.delete(envId)
    setLoginWatch(current => ({
      ...current,
      [envId]: {
        stage,
        startedAt: Date.now(),
        openedAt: stage === 'opened' ? Date.now() : undefined,
      },
    }))
  }, [])
  const logout = useCallback(() => {
    queuedAutoVerifyRef.current.clear()
    setLoginWatch({})
    setOpeningEnvId(null)
    setSignedIn(false); setAccounts([]); setEnvironments([]); setProxies([]); setCatalog([]); setNotices([]); setNoticeCount(0); setLogs([]); setSelected([]); setDialog(undefined)
    setPage('environments'); setQuery(''); setTag(''); setFilter(''); setMessage('')
  }, [])

  const refresh = useCallback(async (currentPage: Page) => {
    // 环境、账号、代理和通知并行读取，官方目录与审计仅按需读取。
    const [environmentData, accountData, proxyData, notificationData, modeData, browserData] = await Promise.all([
      json<{ environments: Environment[] }>('/api/environments'),
      json<{ accounts: Account[] }>('/api/accounts'),
      json<{ proxies: ProxyRecord[] }>('/api/proxies'),
      json<{ notifications: Notice[]; unread_count?: number }>('/api/notifications'),
      systemMode().catch(() => ({ mode: 'local' as const })),
      json<{ runtimes: Record<number, 'running' | 'closed' | 'unknown'> }>('/api/environments/browsers').catch(() => ({ runtimes: {} })),
    ])
    const mergedRuntimes: Record<number, 'running' | 'closed' | 'unknown'> = { ...(browserData.runtimes ?? {}) }
    if (modeData.mode !== 'server' && desktop?.environment_runtime) {
      const profiles = environmentData.environments
        .filter(item => item.kind === 'chrome' || item.kind === 'edge')
        .map(item => ({ id: item.id, kind: item.kind, profile: item.external_id }))
      if (profiles.length) {
        const localRuntimes = await native(desktop.environment_runtime(profiles)).catch(
          () => ({} as Record<number, 'running' | 'closed' | 'unknown'>),
        )
        for (const [idText, status] of Object.entries(localRuntimes)) {
          const numericId = Number(idText)
          if (status === 'running' || !mergedRuntimes[numericId]) {
            mergedRuntimes[numericId] = status
          }
        }
      }
    }
    setSystemInfo(modeData)
    setRuntimes(mergedRuntimes)
    setEnvironments(environmentData.environments); setAccounts(accountData.accounts); setProxies(proxyData.proxies); setNotices(notificationData.notifications)
    setNoticeCount(notificationData.unread_count ?? notificationData.notifications.filter(unread).length)
    if (currentPage === 'catalog') setCatalog((await json<{ catalog: CatalogItem[] }>('/api/catalog')).catalog)
    if (currentPage === 'audit') setLogs((await json<{ logs: AuditLog[] }>('/api/audit')).logs)
    setError(current => (current === '暂时无法连接服务，正在自动重试…' || current === 'Failed to fetch') ? '' : current)
  }, [desktop])
  const handleError = useCallback((exception: unknown) => {
    if (exception instanceof ApiError && exception.status === 401) logout()
    const raw = exception instanceof Error ? exception.message : '操作失败'
    if (raw === 'Failed to fetch' || raw === 'Load failed' || raw.includes('NetworkError')) {
      setError('暂时无法连接服务，正在自动重试…')
      return
    }
    setError(raw)
  }, [logout])
  useEffect(() => {
    if (!signedIn) return
    // 登录和切换页面时立即取数。最小化期间暂停定时刷新，回到工作台时立即同步后台核验结果。
    const update = () => { void refresh(page).catch(handleError) }
    const tick = () => { if (!document.hidden) update() }
    update()
    document.addEventListener('visibilitychange', tick)
    const interval = window.setInterval(tick, watchingLogin ? 1800 : watchingBinding ? 3000 : 15000)
    return () => {
      document.removeEventListener('visibilitychange', tick)
      window.clearInterval(interval)
    }
  }, [signedIn, page, refresh, handleError, watchingBinding, watchingLogin])

  useEffect(() => {
    if (!signedIn) return
    void checkUpdate(false)
  }, [signedIn, checkUpdate])

  useEffect(() => {
    let active = true
    void json('/api/auth/session').then(() => {
      if (active) setSignedIn(true)
    }).catch(() => {}).finally(() => { if (active) setSessionChecked(true) })
    return () => { active = false }
  }, [])

  async function operate(action: () => Promise<string | void>) {
    setError(''); setMessage(''); setPending(true)
    try {
      const info = await action()
      if (info) setMessage(info)
    } catch (exception) { handleError(exception) }
    finally { setPending(false) }
  }
  async function enqueue(ids: number[]) {
    await operate(async () => {
      const data = await json<{ queued: unknown[]; skipped: unknown[] }>('/api/checks', 'POST', { account_ids: ids })
      setSelected([])
      await refresh(page)
      return '已排队 ' + data.queued.length + ' 个账号。' + (data.skipped.length ? '跳过 ' + data.skipped.length + ' 个已有任务的账号。' : '')
    })
  }
  async function saveAccount(input: BoundAccountInput, account: Account) {
    await json<Account>('/api/accounts/' + account.id, 'PATCH', input)
    close()
    setMessage('账号已更新。')
    await refresh(page).catch(handleError)
  }

  function environmentPath(id: number) {
    return '/api/environments/' + id
  }
  function queueEnvironmentLocale(environment: Environment) {
    if (runtimes[environment.id] === 'running') {
      setError('该环境的独立浏览器正在打开中，请先关闭浏览器后再执行检测或保活。')
      return
    }
    void operate(async () => {
      const path = deployMode === 'server' ? '/server-locale' : '/locale-check'
      const result = await json<{ queued?: { id: number; status: string }[]; skipped?: number[] }>(
        environmentPath(environment.id) + path, 'POST')
      await refresh(page)
      if (result.queued?.length) return '语言检测已排队。'
      if (result.skipped?.length) return '该环境已有检测任务在排队或执行。'
      return '语言检测未能入队。'
    })
  }
  async function queueEnvironmentNetwork(environment: Environment): Promise<ProxyProbe> {
    if (deployMode === 'local' && desktop?.test_proxy) {
      const route = environment.proxy ? { host: environment.proxy.host, port: environment.proxy.port, protocol: environment.proxy.protocol } : null
      const report = await native(desktop.test_proxy(route, environment.proxy?.id ?? null))
      if (report.http_ok && report.exit_ip && report.exit_country) {
        await json(environmentPath(environment.id) + '/connection-probe', 'POST', {
          configuration_at: environment.updated_at,
          proxy_id: environment.proxy_id,
          endpoint: route,
          checked_at: report.checked_at,
          exit_ip: report.exit_ip,
          exit_country: report.exit_country,
        })
        await refresh(page)
      }
      return report
    }
    const path = deployMode === 'server' ? '/server-network' : '/network-check'
    const result = await json<{ id: number; status: string; skipped?: boolean }>(
      environmentPath(environment.id) + path, 'POST')
    await refresh(page)
    return {
      checked_at: new Date().toISOString(),
      http_ok: null,
      dns_ok: null,
      tcp_ok: null,
      exit_country: null,
      exit_ip: null,
      reason: result.skipped ? '该环境已有出口检测正在执行。' : '已提交出口检测。',
    }
  }
  function openMobile(environment: Environment) {
    void operate(async () => {
      const info = await json<EnvironmentDetailsResponse>(environmentPath(environment.id))
      setDialog({ type: 'environment-mobile', info })
    })
  }
  function proxyBlocked(reply: unknown) {
    // 桥接层先试连代理；不通时回传提示，由用户决定是否照样打开。
    if (!reply || typeof reply !== 'object' || !('proxy_unreachable' in reply)) return ''
    return String((reply as { message?: string }).message || '环境代理当前不通。')
  }
  function openEnvironment(environment: Environment, url?: string) {
    void (async () => {
      setError('')
      setMessage('')
      setOpeningEnvId(environment.id)
      const shouldWatchLogin = !url && (
        Boolean(environment.pending_account) ||
        Boolean(environment.account && needsGoogleLogin(environment.account, desktopRun(environment)))
      )
      try {
        if (deployMode === 'local' && desktop) {
          let opened = await native(desktop.open_environment(environment.id, shouldWatchLogin))
          const warning = proxyBlocked(opened)
          if (warning) {
            if (!await askProxyConfirm(warning)) return
            opened = await native(desktop.open_environment(environment.id, shouldWatchLogin, true))
          }
          if (opened === true && shouldWatchLogin) watchLoginEnv(environment.id, 'launching')
          await refresh(page)
          setMessage(shouldWatchLogin ? '已打开独立浏览器，登录完成后关闭窗口将自动核验。' : '已在独立环境浏览器中打开。')
          return
        }
        const reply = await json<{ mode: 'remote' | 'local'; vnc_url?: string }>(
          environmentPath(environment.id) + '/browser/open', 'POST', url ? { url } : {},
        )
        if (reply.mode === 'remote' && reply.vnc_url) {
          if (shouldWatchLogin) watchLoginEnv(environment.id, 'opened')
          await refresh(page)
          setDialog({ type: 'remote-browser', environment, vncUrl: reply.vnc_url })
          return
        }
        if (shouldWatchLogin) watchLoginEnv(environment.id, 'launching')
        await new Promise(resolve => window.setTimeout(resolve, 1200))
        await refresh(page)
        setMessage(shouldWatchLogin ? '已打开独立浏览器，登录完成后关闭窗口将自动核验。' : '已在独立环境浏览器中打开。')
      } catch (exception) {
        handleError(exception)
      } finally {
        setOpeningEnvId(current => (current === environment.id ? null : current))
      }
    })()
  }
  async function closeRemoteBrowser(environment: Environment) {
    const hadLoginWatch = Boolean(loginWatchRef.current[environment.id])
    await operate(async () => {
      await json(environmentPath(environment.id) + '/browser/close', 'POST')
      close()
      if (hadLoginWatch) {
        queuedAutoVerifyRef.current.add(environment.id)
        setLoginWatch(current => ({
          ...current,
          [environment.id]: { stage: 'verifying', startedAt: Date.now(), sawActiveRun: false },
        }))
        try {
          await queueEnvironmentCheck(environment)
          await refresh(page)
          return '已关闭云端浏览器，正在自动核验 Google 登录…'
        } catch (exception) {
          queuedAutoVerifyRef.current.delete(environment.id)
          setLoginWatch(current => {
            const next = { ...current }
            delete next[environment.id]
            return next
          })
          throw exception
        }
      }
      await refresh(page)
      return '已关闭该环境的云端浏览器。'
    })
  }
  function canOpenGoogle(environment: Environment) {
    return environment.kind === 'chrome' || environment.kind === 'edge'
  }
  function updateGoogleDialog(id: number, state: Partial<Pick<GoogleSignInDialog, 'pending' | 'message' | 'error'>>) {
    setDialog(current => current?.type === 'google-sign-in' && current.environment.id === id
      ? { ...current, ...state } : current)
  }
  async function launchGoogleSignIn(environment: Environment) {
    if (!canOpenGoogle(environment)) return
    setOpeningEnvId(environment.id)
    updateGoogleDialog(environment.id, { pending: true, message: undefined, error: undefined })
    try {
      if (deployMode === 'local' && desktop) {
        let opened = await native(desktop.open_environment(environment.id, true))
        const warning = proxyBlocked(opened)
        if (warning) {
          if (!await askProxyConfirm(warning)) {
            updateGoogleDialog(environment.id, { error: '代理不通，已取消打开浏览器。请先修好代理再登录。' })
            return
          }
          opened = await native(desktop.open_environment(environment.id, true, true))
        }
        if (opened === true) {
          watchLoginEnv(environment.id, 'launching')
          updateGoogleDialog(environment.id, { message: '已打开独立浏览器，请完成登录后直接关闭窗口，系统将自动核验。' })
          await refresh(page).catch(() => {})
        }
        return
      }
      const reply = await json<{ mode: 'remote' | 'local'; vnc_url?: string }>(
        environmentPath(environment.id) + '/browser/open', 'POST', { google_sign_in: true },
      )
      if (reply.mode === 'remote' && reply.vnc_url) {
        watchLoginEnv(environment.id, 'opened')
        await refresh(page).catch(() => {})
        setDialog({ type: 'remote-browser', environment, vncUrl: reply.vnc_url })
      } else {
        watchLoginEnv(environment.id, 'launching')
        updateGoogleDialog(environment.id, { message: '已打开独立浏览器，请完成登录后直接关闭窗口，系统将自动核验。' })
        await new Promise(resolve => window.setTimeout(resolve, 1200))
        await refresh(page).catch(() => {})
      }
    } catch (exception) {
      updateGoogleDialog(environment.id, { error: exception instanceof Error ? exception.message : '打开 Google 登录页失败。' })
    } finally {
      setOpeningEnvId(current => (current === environment.id ? null : current))
      updateGoogleDialog(environment.id, { pending: false })
    }
  }
  function beginGoogleSignIn(environment: Environment, autoOpen = false) {
    if (isMobile(environment.kind)) {
      openMobile(environment)
      return
    }
    setDialog({ type: 'google-sign-in', environment, provisional: !environment.account })
    // 首次确认才自动打开。用户返回等待记录时，可以直接在关窗后发起检查。
    if (autoOpen && canOpenGoogle(environment) && !environment.active_run && runtimes[environment.id] !== 'running') {
      void launchGoogleSignIn(environment)
    }
  }
  async function queueEnvironmentCheck(environment: Environment) {
    const path = deployMode === 'server' ? '/server-check' : '/check'
    const result = await json<{ queued?: { id: number; status: string }[]; skipped?: number[]; id?: number; run_id?: number; status?: string }>(
      environmentPath(environment.id) + path, 'POST')
    const run = result.queued?.[0] ?? (result.run_id || result.id
      ? { id: (result.run_id ?? result.id)!, status: result.status ?? 'queued' } : undefined)
    if (!run) {
      if (result.skipped?.length) throw new Error('该环境已有检测任务在排队或执行。')
      throw new Error('该环境当前已有任务在排队或执行。')
    }
    if (run.status === 'queued' || run.status === 'running') {
      // 先展示已经得到服务端确认的排队状态，随后用轮询继续更新。
      const status = run.status
      setEnvironments(current => current.map(item => item.id === environment.id ? {
        ...item,
        active_run: run,
        pending_account: item.pending_account ? { ...item.pending_account, status } : item.pending_account,
      } : item))
    }
  }
  useEffect(() => {
    const entries = Object.entries(loginWatch)
    if (!entries.length) return
    const now = Date.now()
    for (const [idText, entry] of entries) {
      const envId = Number(idText)
      const env = environments.find(item => item.id === envId)
      if (!env) {
        queuedAutoVerifyRef.current.delete(envId)
        setLoginWatch(current => {
          if (!(envId in current)) return current
          const next = { ...current }
          delete next[envId]
          return next
        })
        continue
      }
      const runningBrowser = runtimes[envId] === 'running'
      const isCheckActive = Boolean(env.active_run) || ['queued', 'running'].includes(env.pending_account?.status ?? '')
      if (entry.stage === 'launching') {
        if (runningBrowser) {
          setLoginWatch(current => current[envId]?.stage === 'launching'
            ? { ...current, [envId]: { ...current[envId], stage: 'opened', openedAt: now } }
            : current)
          continue
        }
        if (deployMode !== 'server' && now - entry.startedAt > 9000 && !queuedAutoVerifyRef.current.has(envId)) {
          if (isCheckActive) {
            setLoginWatch(current => current[envId]?.stage === 'launching'
              ? { ...current, [envId]: { stage: 'verifying', startedAt: now, sawActiveRun: true } }
              : current)
          } else {
            queuedAutoVerifyRef.current.add(envId)
            setLoginWatch(current => ({
              ...current,
              [envId]: { stage: 'verifying', startedAt: now, sawActiveRun: false },
            }))
            updateGoogleDialog(envId, { message: '正在自动核验 Google 登录…', error: undefined })
            void queueEnvironmentCheck(env).then(() => refresh(page)).catch(exception => {
              queuedAutoVerifyRef.current.delete(envId)
              setLoginWatch(current => {
                const next = { ...current }
                delete next[envId]
                return next
              })
              const reason = exception instanceof Error ? exception.message : '自动提交登录核验失败。'
              updateGoogleDialog(envId, { error: reason })
              setError(reason)
            })
          }
        }
        continue
      }
      if (entry.stage === 'opened') {
        if (deployMode !== 'server' && !runningBrowser && now - (entry.openedAt ?? entry.startedAt) > 1200) {
          if (isCheckActive) {
            setLoginWatch(current => current[envId]?.stage === 'opened'
              ? { ...current, [envId]: { stage: 'verifying', startedAt: now, sawActiveRun: true } }
              : current)
            continue
          }
          if (!queuedAutoVerifyRef.current.has(envId)) {
            queuedAutoVerifyRef.current.add(envId)
            setLoginWatch(current => ({
              ...current,
              [envId]: { stage: 'verifying', startedAt: now, sawActiveRun: false },
            }))
            updateGoogleDialog(envId, { message: '已检测到浏览器关闭，正在自动核验 Google 登录…', error: undefined })
            void queueEnvironmentCheck(env).then(() => refresh(page)).catch(exception => {
              queuedAutoVerifyRef.current.delete(envId)
              setLoginWatch(current => {
                const next = { ...current }
                delete next[envId]
                return next
              })
              const reason = exception instanceof Error ? exception.message : '自动提交登录核验失败。'
              updateGoogleDialog(envId, { error: reason })
              setError(reason)
            })
          }
        }
        continue
      }
      if (entry.stage === 'verifying') {
        if (isCheckActive) {
          if (!entry.sawActiveRun) {
            setLoginWatch(current => current[envId]?.stage === 'verifying'
              ? { ...current, [envId]: { ...current[envId], sawActiveRun: true } }
              : current)
          }
          continue
        }
        const verified = Boolean(env.account && !needsGoogleLogin(env.account, desktopRun(env)))
        if (entry.sawActiveRun || verified || now - entry.startedAt > 15000) {
          queuedAutoVerifyRef.current.delete(envId)
          setLoginWatch(current => {
            if (!(envId in current)) return current
            const next = { ...current }
            delete next[envId]
            return next
          })
          if (verified) {
            setDialog(current => current?.type === 'google-sign-in' && current.environment.id === envId ? undefined : current)
            setError('')
            setMessage('登录成功！已完成 Google 账号核验。')
          } else {
            const reason = env.binding_failure?.reason || desktopRun(env)?.reason || '未检测到有效 Google 登录，请重新打开浏览器登录。'
            updateGoogleDialog(envId, { message: undefined, error: reason })
            setError('登录核验未通过：' + reason)
          }
        }
      }
    }
  }, [environments, runtimes, loginWatch, deployMode, page, refresh])
  async function cancelBinding(environment: Environment) {
    updateGoogleDialog(environment.id, { pending: true, error: undefined })
    try {
      await json(environmentPath(environment.id) + '/pending-account', 'DELETE')
      setEnvironments(current => current.map(item => item.id === environment.id ? { ...item, pending_account: null } : item))
      close()
      setMessage('已取消本次绑定。')
      await refresh(page).catch(handleError)
    } catch (exception) {
      updateGoogleDialog(environment.id, { error: exception instanceof Error ? exception.message : '取消绑定失败。' })
    } finally { updateGoogleDialog(environment.id, { pending: false }) }
  }
  async function saveEnvironment(input: EnvironmentSaveInput, environment?: Environment) {
    const destination = environment ? environmentPath(environment.id) : '/api/environments'
    const updated = await json<Environment>(destination, environment ? 'PATCH' : 'POST', input)
    setEnvironments(current => current.some(item => item.id === updated.id)
      ? current.map(item => item.id === updated.id ? updated : item) : [...current, updated])
    close()
    setMessage(environment && updated.kind !== environment.kind ? '平台已切换，已生成新的环境编号。'
      : input.connection_probe ? '环境已保存，出口测试结果已更新。' : '环境已保存。')
    // 台账已保存后，界面刷新失败不应让用户误以为需要重复提交表单。
    await refresh(page).catch(handleError)
  }
  async function updateBinding(environment: Environment, input: BoundAccountInput) {
    const attempt = await json<PendingAccount>(environmentPath(environment.id) + '/pending-account', 'POST', input)
    const waiting = { ...environment, pending_account: attempt, binding_failure: null }
    setEnvironments(current => current.map(item => item.id === environment.id ? { ...item, pending_account: attempt, binding_failure: null } : item))
    beginGoogleSignIn(waiting, true)
    await refresh(page).catch(handleError)
  }
  function checkEnvironment(environment: Environment) {
    if (!environment.active_run && runtimes[environment.id] === 'running') {
      setError('该环境的独立浏览器正在打开中，请先关闭浏览器后再执行检测或保活。')
      return
    }
    void operate(async () => {
      if (environment.active_run?.status === 'queued') {
        await json('/api/checks/' + environment.active_run.id + '/cancel', 'POST')
        await refresh(page)
        return '已取消排队。'
      }
      await queueEnvironmentCheck(environment)
      await refresh(page)
      return '已提交环境一致性检测。'
    })
  }
  // 单项复检：只重读 Google 我的位置或服务条款地区，另一项沿用历史结果。
  function recheckSection(environment: Environment, scope: 'location' | 'terms') {
    if (runtimes[environment.id] === 'running') {
      setError('该环境的独立浏览器正在打开中，请先关闭浏览器后再执行检测或保活。')
      return
    }
    const name = scope === 'location' ? 'Google 我的位置' : '条款关联地区'
    void operate(async () => {
      const path = deployMode === 'server' ? '/server-check' : '/check'
      const result = await json<{ queued: { id: number; status: string }[]; skipped?: number[] }>(
        environmentPath(environment.id) + path, 'POST', { scope })
      const run = result.queued?.[0]
      if (!run || !(run.status === 'queued' || run.status === 'running')) {
        await refresh(page)
        return '该环境已有检测任务在排队或执行，稍后再试。'
      }
      setEnvironments(current => current.map(item => item.id === environment.id
        ? { ...item, active_run: { ...run, scope } } : item))
      return '已提交单项检测：' + name + '，采集端执行后自动更新。'
    })
  }
  async function saveProxy(input: ProxyInput, proxy?: ProxyRecord) {
    const saved = await json<ProxyRecord>(proxy ? '/api/proxies/' + proxy.id : '/api/proxies', proxy ? 'PATCH' : 'POST', input)
    setProxies(current => current.some(item => item.id === saved.id)
      ? current.map(item => item.id === saved.id ? saved : item) : [...current, saved])
    return saved
  }
  async function exportAccounts() {
    await operate(async () => {
      const response = await request('/api/accounts/export')
      const url = URL.createObjectURL(await response.blob())
      const link = document.createElement('a')
      link.href = url; link.download = 'g-manager-accounts.csv'; link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    })
  }
  async function detail(account: Account) {
    await operate(async () => {
      const result = await json<{ account: Account; history: Run[]; next_before_id?: number | null }>('/api/accounts/' + account.id)
      setDialog({ type: 'account-detail', account: result.account, history: result.history, beforeId: result.next_before_id })
    })
  }

  if (!signedIn) return <LoginForm desktop={sessionChecked ? desktop : undefined} onSuccess={status => {
    setError(''); setMessage(status); setSignedIn(true)
  }} />

  const environmentMap = new Map(environments.map(environment => [environment.id, environment]))
  function accountEnvironmentName(account: Account) {
    return account.environment_id ? environmentMap.get(account.environment_id)?.name ?? account.environment_name : account.environment_name
  }
  const analyzed = accounts.filter(account => account.last_checked_at)
  const flagged = accounts.filter(risk)
  const tags = [...new Set(accounts.flatMap(account => account.tags ?? []))].sort((a, b) => a.localeCompare(b, 'zh-CN'))
  const needle = query.trim().toLowerCase()
  const filtered = accounts.filter(account =>
    (!needle || [String(account.sequence ?? account.id), account.code, account.name, account.notes, account.email ?? '', account.email_masked, accountEnvironmentName(account) ?? '', account.browser_profile_id ?? '', ...(account.tags ?? [])]
      .some(value => value.toLowerCase().includes(needle))) &&
    (!tag || account.tags?.includes(tag)) &&
    (!filter || (filter === 'analyzed' && Boolean(account.last_checked_at)) || (filter === 'risk' && risk(account)) || (filter === 'ready' && ready(account)) || (filter === 'todo' && !account.last_checked_at)))
  const checkable = (account: Account) => account.browser_kind !== null && !isMobile(account.browser_kind)
  const eligible = filtered.filter(checkable)
  const allVisible = eligible.length > 0 && eligible.every(account => selected.includes(account.id))
  const selectedEligible = selected.filter(id => accounts.some(account => account.id === id && checkable(account)))
  const currentTitle = pages.find(item => item.key === page)?.title
  const signingIn = dialog?.type === 'google-sign-in'
    ? environments.find(item => item.id === dialog.environment.id) ?? dialog.environment : undefined
  const signInAttempt = signingIn?.pending_account
  const attemptRunning = signInAttempt?.status === 'running' || signInAttempt?.status === 'queued'
  function markAllRead() {
    // 服务端列表按编号倒序排列，固定本次点击的上界，防止新通知被误读。
    const latest = notices[0]
    if (!latest || !noticeCount || pending) return
    void operate(async () => {
      const result = await json<{ updated: number }>('/api/notifications/read-all?through_id=' + latest.id, 'POST')
      await refresh(page)
      return result.updated ? '已将 ' + result.updated + ' 条通知标为已读' : '通知已读状态已同步'
    })
  }
  function deleteNotice(id: number) {
    void operate(async () => {
      await json('/api/notifications/' + id, 'DELETE')
      await refresh(page)
      return '已删除该条通知。'
    })
  }
  async function deleteAllNotices() {
    const latest = notices[0]
    const suffix = latest ? '?through_id=' + latest.id : ''
    const result = await json<{ deleted: number }>('/api/notifications' + suffix, 'DELETE')
    close()
    setMessage(result.deleted ? '已删除 ' + result.deleted + ' 条通知。' : '当前没有可删除的通知。')
    await refresh(page)
  }
  function deleteAuditLog(id: number) {
    void operate(async () => {
      await json('/api/audit/' + id, 'DELETE')
      await refresh(page)
      return '已删除该条审计日志。'
    })
  }
  async function deleteAllAuditLogs() {
    const latest = logs[0]
    const suffix = latest ? '?through_id=' + latest.id : ''
    const result = await json<{ deleted: number }>('/api/audit' + suffix, 'DELETE')
    close()
    setMessage(result.deleted ? '已清空 ' + result.deleted + ' 条审计日志。' : '当前没有可删除的审计日志。')
    await refresh(page)
  }

  function openPage(next: Page) { setPage(next); setError(''); setMessage('') }
  function select(id: number) { setSelected(values => values.includes(id) ? values.filter(value => value !== id) : [...values, id]) }
  function selectAll() {
    const visible = eligible.map(account => account.id)
    setSelected(values => allVisible ? values.filter(id => !visible.includes(id)) : [...new Set([...values, ...visible])])
  }
  function productCell(product?: Product) {
    return <><ProductBadge product={product} />{product?.status === 'unsupported' && <div className="cell-reason">{product.reason}</div>}</>
  }

  return <div className="shell">
    <aside className="sidebar">
      <div className="brand"><div className="brand-icon"><Radar size={23} /></div><div><strong>{systemInfo.app_name || 'G Manager'}</strong><small>地区核验工作台{systemInfo.version ? ' · v' + systemInfo.version : ''}</small></div></div>
      <span className="nav-label">工作区</span><nav aria-label="主导航">{pages.map(item => <button key={item.key} type="button" className={page === item.key ? 'nav active' : 'nav'} aria-current={page === item.key ? 'page' : undefined} onClick={() => openPage(item.key)}><item.icon size={19} />{item.title}{item.key === 'notifications' && noticeCount > 0 && <span className="nav-count">{noticeCount}</span>}</button>)}</nav>
      <div className="sidebar-footer">
        <button className="nav" type="button" onClick={() => {
          void systemMode().then(setSystemInfo).catch(() => {})
          void checkUpdate(false)
          setDialog({ type: 'about' })
        }}><Info size={17} />关于软件{updateInfo?.has_update && <span className="nav-count">新版</span>}</button>
        {systemInfo.auth_required !== false && <button className="nav" type="button" onClick={() => { void operate(async () => {
          await json('/api/auth/logout', 'POST')
          logout()
        }) }}><LogOut size={17} />退出后台</button>}
      </div>
    </aside>
    <main>
      <header className="topbar"><div className="breadcrumbs">工作区 <ChevronRight size={14} /><strong>{currentTitle}</strong></div><button className="icon-button notification-icon" type="button" aria-label="通知中心" onClick={() => openPage('notifications')}><Bell size={19} />{noticeCount > 0 && <i />}</button></header>
      <div className="content">
        <div className="page-intro"><div><h1>{currentTitle}</h1><p>{messages[page]}</p></div>
          {page === 'notifications' && <div className="actions">
            <button className="secondary" type="button"
              disabled={pending || !noticeCount || !notices.length} onClick={markAllRead}>
              <ListChecks size={16} aria-hidden />全部已读
            </button>
            <button className="danger" type="button"
              disabled={pending || !notices.length} onClick={() => setDialog({ type: 'notifications-clear' })}>
              <Trash2 size={16} aria-hidden />全部删除
            </button>
          </div>}
          {page === 'audit' && <div className="actions">
            <button className="danger" type="button"
              disabled={pending || !logs.length} onClick={() => setDialog({ type: 'audit-clear' })}>
              <Trash2 size={16} aria-hidden />全部删除
            </button>
          </div>}
          {page === 'environments' && <button className="primary page-add" type="button" onClick={() => setDialog({ type: 'environment-edit' })}><Plus size={18} />新增环境</button>}
          {page === 'accounts' && <button className="secondary" type="button" onClick={() => openPage('environments')}><Workflow size={17} />前往环境</button>}
          {page === 'proxies' && <div className="actions">{desktop && <button className="secondary" type="button" onClick={() => setDialog({type: 'mihomo'})}>导入 Mihomo 节点</button>}{desktop && <button className="secondary" type="button" onClick={() => void operate(async () => {
              await native(desktop.open_direct_proxy_settings())
            })}>本机代理凭据</button>}<button className="primary" type="button" onClick={() => setDialog({ type: 'proxy-edit' })}><Plus size={18} />添加代理</button></div>}
          {page === 'catalog' && <button className="primary" disabled={pending} onClick={() => void operate(async () => {
            const result = await json<{ catalog: CatalogItem[] }>('/api/catalog/refresh', 'POST')
            setCatalog(result.catalog); return '已完成官方来源核对。'
          })}><RefreshCw size={16} />{pending ? '正在更新…' : '刷新官方名单'}</button>}
        </div>
        {updateInfo?.has_update && !updateDismissed && <div role="status" className="banner update-banner">
          <Download size={17} />
          <span>发现新版本 <strong>v{updateInfo.latest_version}</strong>（当前 v{updateInfo.current_version}），建议前往 GitHub 下载更新。</span>
          <div className="update-banner-actions">
            <button type="button" className="text-button" onClick={() => setDialog({ type: 'about' })}>查看说明</button>
            <a className="text-button" href={updateInfo.release_url} target="_blank" rel="noopener noreferrer">前往下载</a>
            <button type="button" className="text-button muted-text" onClick={() => setUpdateDismissed(true)}>稍后提醒</button>
          </div>
        </div>}
        {error && <div role="alert" className="banner error-message"><CircleAlert size={17} />{error}</div>}
        {message && <div role="status" className="banner success-message"><CircleCheck size={17} />{message}</div>}

        {page === 'environments' && <EnvironmentDashboard environments={environments} loading={false} runtimes={runtimes} openingEnvId={openingEnvId}
          onTestConnection={queueEnvironmentNetwork}
          onLocale={queueEnvironmentLocale}
          onNetworkCheck={queueEnvironmentNetwork}
          onWeekly={(account, enabled) => void operate(async () => {
            await json('/api/accounts/' + account.id, 'PATCH', { weekly_enabled: enabled })
            await refresh(page)
            return enabled ? '已开启每周环境一致性检测，任务由云端服务器执行。' : '已关闭每周环境一致性检测。'
          })}
          onWarmup={(account, enabled) => void operate(async () => {
            await json('/api/accounts/' + account.id + '/warmup', 'PATCH', { enabled })
            await refresh(page)
            return enabled
              ? '已开启云端自动保活养号，会在随机时段播放静音视频、偶尔点赞并做普通 Google 搜索。'
              : '已关闭自动保活养号。'
          })}
          onWarmupPlan={account => setDialog({ type: 'warmup-plan', account })}
          onWarmupInspect={account => setDialog({ type: 'warmup-detail', account })}
          onWarmupRun={account => {
            if (account.environment_id && runtimes[account.environment_id] === 'running') {
              setError('该环境的独立浏览器正在打开中，请先关闭浏览器后再执行检测或保活。')
              return
            }
            void operate(async () => {
              const result = await json<{ session: { status: string; skipped: boolean } }>(
                '/api/accounts/' + account.id + '/warmup/run', 'POST')
              await refresh(page)
              return result.session.skipped ? '该账号已有养号任务在排队或执行。' : '已排队一次云端养号任务。'
            })
          }}
          busy={pending} onBrowser={openEnvironment} onOpenUrl={openEnvironment} onMobile={openMobile} onCheck={checkEnvironment}
          onRecheck={recheckSection}
          onAccount={environment => environment.account ? setDialog({ type: 'account-edit', account: environment.account })
            : isMobile(environment.kind) ? openMobile(environment) : setDialog({ type: 'environment-bind', environment })}
          onGoogleSignIn={environment => beginGoogleSignIn(environment)}
          onEdit={environment => setDialog({ type: 'environment-edit', environment })}
          onCreate={initialKind => setDialog({ type: 'environment-edit', initialKind })} />}

        {page === 'accounts' && <>
          <div className="stats">
            {([
              ['账号总数', accounts.length, Users, 'blue', ''],
              ['已核验', analyzed.length, ListChecks, 'green', 'analyzed'],
              ['需要关注', flagged.length, CircleAlert, 'red', 'risk'],
              ['尚待核验', accounts.length - analyzed.length, CircleHelp, 'orange', 'todo'],
            ] as const).map(([name, count, Icon, color, key]) => <button key={name} className="stat" type="button" onClick={() => setFilter(current => current === key ? '' : key)} aria-pressed={filter === key}><span className={'stat-icon ' + color}><Icon size={21} /></span><span><span className="stat-label">{name}</span><strong>{count}</strong></span></button>)}
          </div>
          <div className="panel">
            <div className="panel-top"><h2>账号台账 <small>{filtered.length} 条</small></h2><div className="actions">
              <button className="secondary" type="button" onClick={() => setDialog({ type: 'import' })}><Upload size={16} />导入</button>
              <button className="secondary" type="button" disabled={pending} onClick={() => void exportAccounts()}><Download size={16} />导出</button>
              <button className="primary" type="button" disabled={pending || !selectedEligible.length} onClick={() => void enqueue(selectedEligible)}><Play size={15} />批量检测{selectedEligible.length ? ' (' + selectedEligible.length + ')' : ''}</button>
            </div></div>
            <div className="filters"><label className="search"><Search size={17} /><input aria-label="搜索账号" placeholder="搜索环境名、邮箱、备注或标签" value={query} onChange={event => setQuery(event.target.value)} /></label>
              <select aria-label="标签筛选" value={tag} onChange={event => setTag(event.target.value)}><option value="">所有标签</option>{tags.map(value => <option key={value}>{value}</option>)}</select>
              <select aria-label="状态筛选" value={filter} onChange={event => setFilter(event.target.value)}><option value="">所有状态</option><option value="analyzed">已核验</option><option value="risk">需要关注</option><option value="ready">支持检查通过</option><option value="todo">尚待核验</option></select>
            </div>
            <div className="table-scroll"><table className="accounts-table"><thead><tr><th><input type="checkbox" aria-label="选择当前列表全部账号" checked={allVisible} disabled={eligible.length === 0} onChange={selectAll} /></th><th>账号</th><th>环境名称</th><th>代理 / 出口</th><th>Google 我的位置</th><th>定位依据</th><th>服务条款地区</th>{PRODUCTS.map(product => <th key={product.id}>{product.name}</th>)}<th>最近检测</th><th>状态</th></tr></thead>
              <tbody>{filtered.map(account => {
                const run = account.latest
                const search = run?.search
                const basis = locationBasis(search?.source_label_original, search?.source_label_chinese)
                const terms = run?.terms
                const products = getProducts(account)
                const linkedEnvironment = account.environment_id ? environmentMap.get(account.environment_id) : undefined
                const exit = (run?.proxy?.exit_country || run?.proxy?.exit_ip)
                  ? run.proxy : (linkedEnvironment?.network ?? account.proxy?.last_result)
                return <tr key={account.id}>
                  <td><input type="checkbox" aria-label={'选择 ' + account.name} checked={selectedEligible.includes(account.id)} disabled={!checkable(account)} onChange={() => select(account.id)} /></td>
                  <td><button className="text-button account-link" type="button" onClick={() => void detail(account)}>{accountEmail(account)}</button>
                    <GoogleLoginBadge account={account}
                      onRelogin={linkedEnvironment && !isMobile(linkedEnvironment.kind) ? () => beginGoogleSignIn(linkedEnvironment) : undefined} />
                    <small>序号 {account.sequence ?? account.id}{account.notes ? ' · ' + account.notes : ''}</small><AccountTags tags={account.tags} /><div className="row-actions">
                    <button className="text-button" aria-label={'检测 ' + account.name} type="button" disabled={pending || !checkable(account) || queueing(account)} onClick={() => void enqueue([account.id])}>检测</button>
                    <button className="text-button" aria-label={'编辑 ' + account.name} type="button" onClick={() => setDialog({ type: 'account-edit', account })}>编辑</button>
                    <button className="text-button danger-text" aria-label={'删除 ' + account.name} type="button" onClick={() => setDialog({ type: 'account-delete', account })}>删除</button>
                  </div></td>
                  <td><strong>{accountEnvironmentName(account) || (account.browser_kind ? '未命名环境' : '未绑定')}</strong>
                    {account.browser_kind && <small>{BROWSERS[account.browser_kind]}{account.browser_profile_id ? ' · ' + account.browser_profile_id : ''}</small>}</td>
                  <td><strong>{account.proxy?.name ?? '未绑定'}</strong>{(exit?.exit_country || exit?.exit_ip) && <small>{country(exit.exit_country)} · {exit.exit_ip ?? '—'}</small>}</td>
                  <td>{search?.estimated_location || (search?.estimated_country ? country(search.estimated_country) : '—')}{search?.estimated_country === 'CN' && <div className="cell-reason"><Badge tone="red">中国大陆估算位置</Badge></div>}</td>
                  <td>{basis || '—'}
                    {search?.source_label_original && basis !== search.source_label_original && <small>{search.source_label_original}</small>}</td>
                  <td>{terms?.signed_in_verified ? terms.terms_country_chinese ?? terms.terms_country_original ?? '无法读取' : run?.completed_at ? <Badge tone="orange">未验证</Badge> : '—'}{terms?.signed_in_verified && terms.terms_country_code === 'CN' && <div className="cell-reason"><Badge tone="red">中国大陆</Badge></div>}</td>
                  {PRODUCTS.map(product => <td key={product.id}>{productCell(products.find(item => item.product_id === product.id))}</td>)}
                  <td>{time(account.last_checked_at)}</td><td>{queueing(account) ? <Badge tone="blue">{RUN_STATUS[account.status]?.[0] ?? '检测中'}</Badge> : <RunSummary run={run ? { ...run, indicators: account.indicators ?? run.indicators } : null} showLinks={false} />}
                  {account.warmup?.enabled && <div className="cell-reason"><button type="button" className="badge-button" title="点击查看自动保活实时进度与历史记录" onClick={() => setDialog({ type: 'warmup-detail', account })}><Badge tone={account.warmup.state === 'running' ? 'blue' : 'green'}>{account.warmup.state === 'running' ? '正在养号' : account.warmup.state === 'queued' ? '养号排队中' : '自动保活中'}</Badge></button>
                    {account.warmup.next_at && <small>下次 {time(account.warmup.next_at)}</small>}
                    {account.warmup.sessions > 0 && <small>已养 {account.warmup.sessions} 次 · 点赞 {account.warmup.likes}</small>}</div>}
                  {account.active_run?.status === 'queued' && <button className="text-button" type="button" onClick={() => void operate(async () => {
                    await json('/api/checks/' + account.active_run?.id + '/cancel', 'POST')
                    await refresh(page); return '已取消排队中的任务。'
                  })}>取消排队</button>}</td>
                </tr>
              })}</tbody></table></div>
              {!filtered.length && <Empty><Globe size={30} /><strong>{accounts.length ? '没有匹配的账号' : '还没有账号'}</strong><span>{accounts.length ? '调整筛选条件后重试。' : '从环境列表绑定新的 Google 账号。'}</span>{!accounts.length && <button type="button" className="secondary" onClick={() => openPage('environments')}><Workflow size={16} />前往环境</button>}</Empty>}
          </div>
          <p className="footnote"><ShieldCheck size={16} /> Google 我的位置、代理出口和服务条款地区是独立信号。产品状态依据已核实的服务条款地区和各产品官方名单。</p>
        </>}

        {page === 'proxies' && <div className="panel table-scroll"><table><thead><tr><th>名称</th><th>主机</th><th>试连出口</th><th>网络状态</th><th>到期日期</th><th>最近核验</th><th>操作</th></tr></thead><tbody>
          {proxies.map(proxy => <tr key={proxy.id}><td><strong>{proxy.name}</strong><small>#{proxy.id}{proxy.provider ? ' · ' + proxy.provider : ''}</small></td><td>{proxy.protocol} · {proxy.host}:{proxy.port}</td><td>{proxy.last_result?.exit_ip ?? '—'}<small>{country(proxy.last_result?.exit_country)}</small></td><td>{proxy.last_result ? <small>DNS {probe(proxy.last_result.dns_ok)} · TCP {probe(proxy.last_result.tcp_ok)} · HTTP {probe(proxy.last_result.http_ok)}</small> : <Badge>尚未检测</Badge>}</td><td>{proxy.expires_on || '—'}</td><td>{time(proxy.last_checked_at ?? proxy.last_result?.checked_at)}</td><td><div className="row-actions"><button className="text-button" onClick={() => setDialog({ type: 'proxy-edit', proxy })}>编辑</button><button className="text-button danger-text" onClick={() => setDialog({ type: 'proxy-delete', proxy })}>删除</button></div></td></tr>)}
        </tbody></table>{!proxies.length && <Empty>暂无代理记录。账号可以使用浏览器环境已有的网络配置。</Empty>}</div>}

        {page === 'catalog' && <div className="catalog-grid">{catalog.map(item => <article className="panel catalog-card" key={item.product_id}>
          <div><BookOpen size={20} /><h2>{PRODUCTS.find(product => product.id === item.product_id)?.name ?? 'Google 服务条款地区说明'}</h2></div>
          <Badge tone={item.complete && item.available ? 'green' : 'gray'}>{item.complete && item.available ? '名单可用于核验' : item.available ? '官方资料可访问' : '暂无法核验'}</Badge>
          <dl><dt>最近尝试</dt><dd>{time(item.last_attempt_at)}</dd><dt>最近成功</dt><dd>{time(item.last_success_at)}</dd><dt>地区数量</dt><dd>{item.entry_count ?? '—'}</dd><dt>版本</dt><dd><code>{item.version_hash?.slice(0, 12) ?? '—'}</code></dd></dl>
          {item.error && <p className="muted">{item.error}</p>}
          <div className="catalog-actions"><Source url={item.source_url} /><button className="text-button" onClick={() => void operate(async () => {
            const result = await json<{ snapshots: Snapshot[] }>('/api/catalog/' + item.product_id + '/history')
            setDialog({ type: 'catalog-history', catalog: item, snapshots: result.snapshots })
          })}><History size={15} />版本历史</button></div>
        </article>)}{!catalog.length && <Empty>暂无官方资料记录。</Empty>}</div>}

        {page === 'notifications' && <div className="panel notice-list">{notices.map(notice => <article key={notice.id}>
          <span className={'stat-icon ' + tone(notice.level)}><Bell size={18} /></span>
          <div><strong>{notice.title ?? notice.message}</strong>{notice.title && notice.message && <p>{notice.message}</p>}
            <div className="notice-meta"><small>{time(notice.created_at)}</small><Source url={notice.source_url}>查看证据</Source></div></div>
          <div className="actions notice-actions">
            {unread(notice) ? <button className="secondary" type="button" disabled={pending} onClick={() => void operate(async () => {
              await json('/api/notifications/' + notice.id + '/read', 'POST')
              await refresh(page)
            })}>标为已读</button> : <Badge>已读</Badge>}
            <button className="secondary danger-text" type="button" disabled={pending}
              aria-label={'删除通知 ' + notice.id} onClick={() => deleteNotice(notice.id)}>
              <Trash2 size={14} aria-hidden />删除
            </button>
          </div>
        </article>)}{!notices.length && <Empty>暂无通知。</Empty>}</div>}

        {page === 'audit' && <div className="panel table-scroll"><table><thead><tr><th>操作</th><th>对象类型</th><th>编号</th><th>时间</th><th>管理</th></tr></thead><tbody>{logs.map(log => <tr key={log.id}><td>{auditAction(log.action)}</td><td>{log.entity ?? log.entity_type ?? log.target_type ?? '—'}</td><td>{log.entity_id ?? log.target_id ?? '—'}</td><td>{time(log.created_at)}</td><td><button className="text-button danger-text" type="button" disabled={pending} aria-label={'删除审计日志 ' + log.id} onClick={() => deleteAuditLog(log.id)}><Trash2 size={14} aria-hidden />删除</button></td></tr>)}</tbody></table>{!logs.length && <Empty>暂无审计日志。</Empty>}</div>}
      </div>
    </main>

    {dialog?.type === 'environment-edit' && <Modal title={dialog.environment ? '编辑环境' : '新增环境'} close={close}><EnvironmentForm
      environment={dialog.environment} initialKind={dialog.initialKind} proxies={proxies} bridge={desktop} serverMode={deployMode === 'server'} saveProxy={saveProxy}
      close={close} save={input => saveEnvironment(input, dialog.environment)}
      onAccount={() => {
        if (dialog.environment?.account) setDialog({ type: 'account-edit', account: dialog.environment.account })
      }}
      onDelete={async () => {
        if (!dialog.environment) return
        await json(environmentPath(dialog.environment.id), 'DELETE')
        close(); setMessage('环境记录已删除。'); await refresh(page).catch(handleError)
      }}
      onDetach={async () => {
        if (!dialog.environment) return
        const id = dialog.environment.id
        await json(environmentPath(id) + '/account', 'DELETE')
        setDialog(current => current?.type === 'environment-edit' && current.environment?.id === id
          ? { ...current, environment: { ...current.environment, account: null } } : current)
        setMessage('已解除账号绑定。'); await refresh(page).catch(handleError)
      }} /></Modal>}
    {dialog?.type === 'environment-mobile' && <Modal title="手机核验" close={close}><MobileEnvironmentPanel
      observations={dialog.info.observations}
      onObserve={() => setDialog({ type: 'environment-observe', environment: dialog.info.environment })}
      issueTicket={() => json<{ token: string; expires_at: string }>(environmentPath(dialog.info.environment.id) + '/mobile-ticket', 'POST')} /></Modal>}
    {dialog?.type === 'environment-bind' && <Modal title="绑定 Google 账号" close={close}><BoundAccountForm
      environment={dialog.environment} close={close} opensGoogle={canOpenGoogle(dialog.environment)}
      save={input => updateBinding(dialog.environment, input)} /></Modal>}
    {dialog?.type === 'google-sign-in' && signingIn && (() => {
      const watch = loginWatch[signingIn.id]
      const opening = Boolean(dialog.pending || openingEnvId === signingIn.id)
      const browserRunning = runtimes[signingIn.id] === 'running' || watch?.stage === 'opened'
      const verifying = attemptRunning || Boolean(signingIn.active_run) || watch?.stage === 'verifying'
      return <Modal title="登录 Google 并核验" close={close}>
        <div className="form">
          <p className="env-info">{signingIn.name}{signInAttempt ? ' · ' + signInAttempt.email_masked : ''}</p>
          {dialog.provisional && !signInAttempt && !verifying ? <>
            {signingIn.account ? <p role="status" className="success-message">登录成功！{accountEmail(signingIn.account)} 已保存到账号台账。</p>
              : <p role="alert" className="error-message">{signingIn.binding_failure?.reason ?? '本次登录核验已结束。请重新填写邮箱发起核验。'}</p>}
            <div className="form-actions">
              <button className="secondary" type="button" onClick={close}>{signingIn.account ? '完成' : '关闭'}</button>
              {!signingIn.account && <button className="primary" type="button" onClick={() => setDialog({ type: 'environment-bind', environment: signingIn })}>重新验证账号</button>}
            </div>
          </> : <>
            {!verifying && <p>{signingIn.kind === 'adspower' ? '请在对应独立浏览器配置中登录 Google，关闭浏览器窗口后将自动核验。'
              : canOpenGoogle(signingIn) ? '点击下方按钮打开独立浏览器登录 Google，登录完成后直接关闭浏览器窗口，系统将自动核验。'
              : '请用独立浏览器完成 Google 登录，关闭窗口后系统将自动核验。'}</p>}
            {verifying && <p role="status" className="success-message"><Loader2 size={14} className="spin" style={{ verticalAlign: 'middle', marginRight: 6 }} aria-hidden />{(signInAttempt?.status === 'queued' || signingIn.active_run?.status === 'queued') ? '登录核验排队中，即将自动完成…' : '正在自动核验 Google 登录…'}</p>}
            {dialog.message && !verifying && <p role="status" className="muted">{dialog.message}</p>}
            {dialog.error && <p role="alert" className="error-message">{dialog.error}</p>}
            <div className="form-actions">
              <button className="secondary" type="button" onClick={close}>{verifying ? '后台继续核验' : '稍后处理'}</button>
              {signInAttempt && <button className="secondary" type="button" disabled={opening}
                onClick={() => void cancelBinding(signingIn)}>{verifying ? '取消本次核验' : '登录失败，取消绑定'}</button>}
              {!verifying && canOpenGoogle(signingIn) && (opening
                ? <button className="primary btn-loading" type="button" disabled><Loader2 size={14} className="spin" aria-hidden />打开中…</button>
                : browserRunning
                  ? <button className="primary btn-loading" type="button" disabled><Loader2 size={14} className="spin" aria-hidden />等待关窗后自动核验…</button>
                  : <button className="primary" type="button" onClick={() => void launchGoogleSignIn(signingIn)}>打开独立浏览器登录</button>)}
            </div>
          </>}
        </div>
      </Modal>
    })()}
    {dialog?.type === 'environment-observe' && <Modal title="录入设备观察结果" close={close}><ObservationForm environment={dialog.environment} close={close} save={async input => {
      await json(environmentPath(dialog.environment.id) + '/observation', 'POST', input)
      close(); setMessage('设备观察结果已保存。')
      await refresh(page).catch(handleError)
    }} /></Modal>}
    {dialog?.type === 'account-edit' && <Modal title="编辑账号" close={close}><BoundAccountForm currentAccount={dialog.account} environment={environments.find(item => item.account?.id === dialog.account.id)} close={close} save={input => saveAccount(input, dialog.account)} /></Modal>}
    {dialog?.type === 'warmup-plan' && <Modal title="自动保活养号计划" close={close}><WarmupPlanForm account={dialog.account}
      warmup={dialog.account.warmup ?? EMPTY_WARMUP} close={close} save={async (enabled, plan) => {
        await json('/api/accounts/' + dialog.account.id + '/warmup', 'PATCH', { enabled, plan })
        close(); setMessage(enabled ? '养号计划已保存，按随机时段自动执行。' : '养号计划已保存。')
        await refresh(page).catch(handleError)
      }} /></Modal>}
    {dialog?.type === 'warmup-detail' && (() => {
      const targetAccount = accounts.find(item => item.id === dialog.account.id) ?? dialog.account
      const baseWarmup = targetAccount.warmup ?? EMPTY_WARMUP
      return <Modal title={'自动保活详情 · ' + (accountEnvironmentName(targetAccount) || accountEmail(targetAccount))} close={close} wide>
        <WarmupDetailPanel account={targetAccount} close={close}
          onToggleMute={async mute => {
            const nextPlan = { ...baseWarmup.plan, mute_audio: mute }
            await json('/api/accounts/' + targetAccount.id + '/warmup', 'PATCH', { enabled: baseWarmup.enabled, plan: nextPlan })
            await refresh(page)
          }}
          onCancelActive={async () => {
            await json('/api/accounts/' + targetAccount.id + '/warmup/cancel', 'POST')
            setMessage('已停止该账号当前正在运行的养号任务。')
            await refresh(page)
          }} />
      </Modal>
    })()}
    {dialog?.type === 'about' && <Modal title={'关于 ' + (systemInfo.app_name || 'G Manager')} close={close}>
      <div className="detail-stack">
        <div className="env-info"><Info size={16} /><span>多环境 Google 地区信号核验、出口一致性监测与静默自动保活工作台。</span></div>
        <article className="detail-card">
          <dl className="detail-meta">
            <dt>软件版本</dt><dd><strong>{systemInfo.version ? 'v' + systemInfo.version : '未识别'}</strong></dd>
            <dt>运行版本</dt><dd>{deployMode === 'server' ? '服务器版（云端全托管执行）' : 'Windows 本地版（独立桌面软件）'}</dd>
            {deployMode === 'server'
              ? <>
                  <dt>连接地址</dt><dd><code>{window.location.origin}</code></dd>
                  <dt>客户端形态</dt><dd>{desktop ? 'Windows 桌面客户端' : '网页浏览器访问'}</dd>
                </>
              : <><dt>运行形态</dt><dd>Windows 独立桌面软件（离线本机运行，关闭窗口自动退出后台）</dd></>}
            {deployMode === 'server' && <>
              <dt>云端运行器</dt><dd>{systemInfo.runner?.online
                ? <Badge tone="green">在线 · {systemInfo.runner.worker_id || 'server-runner'}</Badge>
                : <Badge tone="orange">离线 / 未检测到心跳</Badge>}</dd>
              {systemInfo.runner?.last_heartbeat_at && <><dt>最近心跳</dt><dd>{time(systemInfo.runner.last_heartbeat_at)}</dd></>}
              <dt>云端环境浏览器</dt><dd>{systemInfo.remote_browser ? '已就绪（noVNC 远程窗口）' : '未就绪'}</dd>
            </>}
            {systemInfo.platform && <><dt>后端平台</dt><dd>{systemInfo.platform}</dd></>}
            {systemInfo.python_version && <><dt>Python 版本</dt><dd>{systemInfo.python_version}</dd></>}
            <dt>版本检查</dt><dd>{updateInfo?.has_update
              ? <Badge tone="green">发现新版 v{updateInfo.latest_version}</Badge>
              : updateInfo?.latest_version
                ? <Badge tone="gray">已是最新（v{updateInfo.latest_version}）</Badge>
                : updateInfo?.error
                  ? <Badge tone="orange">{updateInfo.error}</Badge>
                  : '检查中…'}</dd>
          </dl>
          {updateInfo?.has_update && updateInfo.notes && <pre className="update-notes">{updateInfo.notes}</pre>}
        </article>
        <div className="form-actions">
          <button className="secondary" type="button" disabled={checkingUpdate} onClick={() => void checkUpdate(true)}>
            <RefreshCw size={15} />{checkingUpdate ? '正在检查…' : '检查更新'}
          </button>
          <a className={updateInfo?.has_update ? 'primary link-button' : 'secondary link-button'} href={updateInfo?.release_url || 'https://github.com/ykljl/g-manager/releases/latest'} target="_blank" rel="noopener noreferrer">
            <ExternalLink size={15} />{updateInfo?.has_update ? '前往下载新版' : 'GitHub 发布页'}
          </a>
          <button className="secondary" type="button" onClick={close}>关闭</button>
        </div>
      </div>
    </Modal>}
    {desktop && dialog?.type === 'mihomo' && <Modal title="导入代理节点" close={close}><MihomoForm bridge={desktop} save={saveProxy} saved={async () => {
      close(); setMessage('节点已添加，可在环境中绑定。'); await refresh(page)
    }} /></Modal>}
    {dialog?.type === 'proxy-edit' && <Modal title={dialog.proxy ? '编辑代理' : '添加代理'} close={close}><ProxyForm proxy={dialog.proxy}
      bridge={desktop} serverMode={deployMode === 'server'} close={close} save={saveProxy} saved={async () => {
        close(); setMessage(dialog.proxy ? '代理已更新。' : '代理已添加。'); await refresh(page)
      }} /></Modal>}
    {dialog?.type === 'remote-browser' && <Modal title={'云端环境浏览器 · ' + dialog.environment.name} close={close} wide>
      <div className="remote-browser-shell">
        <div className="remote-browser-bar">
          <small>该浏览器运行在服务器独立环境中（{dialog.environment.proxy ? `${dialog.environment.proxy.name} · ${dialog.environment.proxy.protocol}` : '服务器直连'}），关闭前不会释放环境锁。</small>
          <div className="actions">
            <a className="secondary" href={dialog.vncUrl} target="_blank" rel="noopener noreferrer"><ExternalLink size={14} />新窗口全屏打开</a>
            <button className="danger" type="button" disabled={pending} onClick={() => void closeRemoteBrowser(dialog.environment)}>
              {loginWatch[dialog.environment.id] ? '关闭并自动核验登录' : '关闭云端浏览器'}
            </button>
          </div>
        </div>
        <iframe className="remote-browser-frame" src={dialog.vncUrl} title={'云端环境浏览器 · ' + dialog.environment.name} />
      </div>
    </Modal>}
    {dialog?.type === 'account-detail' && <Modal title={accountEmail(dialog.account)} close={close} wide><AccountDetails account={dialog.account} history={dialog.history} />
      {dialog.beforeId && <button className="secondary history-more" type="button" disabled={pending} onClick={() => void operate(async () => {
        const next = await json<{ history: Run[]; next_before_id?: number | null }>('/api/accounts/' + dialog.account.id + '?before_id=' + dialog.beforeId)
        setDialog(current => current?.type === 'account-detail' && current.account.id === dialog.account.id
          ? { ...current, history: [...current.history, ...next.history], beforeId: next.next_before_id } : current)
      })}>加载更早的记录</button>}</Modal>}
    {dialog?.type === 'catalog-history' && <Modal title={dialog.catalog.name + ' · 版本历史'} close={close}>
      <div className="detail-stack">{dialog.snapshots.map(snapshot => <article className="detail-card" key={snapshot.version_hash}><h3>{time(snapshot.fetched_at)}</h3><code>{snapshot.version_hash.slice(0, 16)}</code><p>记录数 {snapshot.entry_count}</p><p>新增 {changesText(snapshot.added)} · 移除 {changesText(snapshot.removed)} · 更改 {changesText(snapshot.changed)}</p></article>)}{!dialog.snapshots.length && <Empty>暂无成功版本。</Empty>}</div>
    </Modal>}
    {dialog?.type === 'import' && <Modal title="导入账号" close={close}><ImportForm close={close} save={async data => {
      await json('/api/accounts/import', 'POST', { accounts: data })
      close(); setMessage('已导入 ' + data.length + ' 个账号。'); await refresh(page)
    }} /></Modal>}
    {dialog?.type === 'account-delete' && <Modal title="删除账号记录" close={close}><Confirm color="danger" label={dialog.account.name} close={close} confirm={async () => {
      await json('/api/accounts/' + dialog.account.id, 'DELETE')
      setSelected(values => values.filter(id => id !== dialog.account.id)); close(); setMessage('账号记录已删除。'); await refresh(page)
    }} /></Modal>}
    {dialog?.type === 'proxy-delete' && <Modal title="删除代理记录" close={close}><Confirm color="danger" label={dialog.proxy.name} close={close} confirm={async () => {
      await json('/api/proxies/' + dialog.proxy.id, 'DELETE')
      close(); setMessage('代理记录已删除。'); await refresh(page)
    }} /></Modal>}
    {dialog?.type === 'notifications-clear' && <Modal title="清空通知中心" close={close}><Confirm color="danger" label={'当前全部 ' + notices.length + ' 条可见通知'} close={close} confirm={deleteAllNotices} /></Modal>}
    {dialog?.type === 'audit-clear' && <Modal title="清空审计日志" close={close}><Confirm color="danger" label={'全部审计日志'} close={close} confirm={deleteAllAuditLogs} /></Modal>}
    {openingEnvId !== null && !proxyPrompt && (() => {
      const openingEnv = environments.find(item => item.id === openingEnvId)
      return <div className="opening-overlay" role="dialog" aria-modal="true" aria-label="正在打开独立浏览器">
        <div className="opening-card">
          <span className="opening-spinner"><Loader2 size={28} className="spin" aria-hidden /></span>
          <h3>正在打开独立浏览器…</h3>
          <p className="muted">正在为「{openingEnv?.name ?? '当前环境'}」启动独立浏览器窗口，成功打开后将自动关闭此提示。</p>
        </div>
      </div>
    })()}
    {proxyPrompt && <Modal title="代理不通" close={() => answerProxy(false)}>
      <div className="form">
        <p style={{ whiteSpace: 'pre-line' }}>{proxyPrompt.message}</p>
        <p className="hint">代理修好之前，打开的网页可能一直加载不出来。</p>
        <div className="form-actions">
          <button className="secondary" type="button" onClick={() => answerProxy(false)}>取消</button>
          <button className="primary" type="button" onClick={() => answerProxy(true)}>仍然打开浏览器</button>
        </div>
      </div>
    </Modal>}
  </div>
}

function probe(ok?: boolean | null) { return ok == null ? '待测' : ok ? '通过' : '失败' }
function changesText(value?: string[] | Record<string, unknown>) {
  const entries = Array.isArray(value) ? value : Object.keys(value ?? {})
  return entries.length ? entries.join('、') : '—'
}
function auditAction(value: string) {
  const labels: Record<string, string> = {
    notification_read_all: '通知全部已读', notification_read: '通知标为已读',
    notification_delete: '删除单条通知', notification_delete_all: '清空通知中心',
    'account.create': '添加账号', 'account.update': '编辑账号', 'account.delete': '删除账号',
    'proxy.create': '添加代理', 'proxy.update': '编辑代理', 'proxy.delete': '删除代理',
    'check.queue': '创建核验任务', account_create: '添加账号', account_edit: '编辑账号',
    account_update: '编辑账号', account_delete: '删除账号', account_import: '批量导入账号',
    proxy_create: '添加代理', proxy_edit: '编辑代理', proxy_update: '编辑代理', proxy_delete: '删除代理',
    check_queue_manual: '手动排队全检', check_queue_manual_location: '单项检测位置',
    check_queue_manual_terms: '单项检测条款', check_queue_manual_locale: '单项检测语言',
    check_queue_weekly: '每周核验排队', check_claim: '认领核验任务', check_cancel: '取消排队任务',
    check_finish_completed: '完成核验任务', check_finish_partial: '部分完成核验',
    check_finish_failed: '核验任务失败', check_finish_blocked: '核验需人工处理',
    check_lease_expired: '核验租约超时', 'catalog.refresh': '更新官方名单',
    environment_create: '新增环境', environment_update: '编辑环境', environment_delete: '删除环境',
    environment_attach: '绑定环境账号', environment_bind: '绑定环境账号', environment_detach: '解除环境绑定',
    environment_platform_switch: '切换环境平台', environment_observe: '记录手机核验',
    environment_observation_create: '记录手机核验', environment_connection_probe: '测试环境连接',
    warmup_update: '更新养号计划', warmup_run_now: '立即排队养号',
  }
  return labels[value] ?? value
}
function ImportForm({ close, save }: { close: () => void; save: (data: AccountInput[]) => Promise<void> }) {
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const file = new FormData(event.currentTarget).get('csv')
    try {
      setPending(true); setError('')
      if (!(file instanceof File) || !file.size || file.size > 1024 * 1024) throw new Error('请选择不超过 1 MB 的 UTF-8 CSV 文件')
      await save(parseAccounts(await file.text()))
    } catch (exception) { setError(exception instanceof Error ? exception.message : '导入失败') }
    finally { setPending(false) }
  }
  return <form className="form" onSubmit={submit}><label>UTF-8 CSV 文件<input name="csv" type="file" accept=".csv,text/csv" required /></label><a className="source" href="/account-import.csv" download><Download size={15} />下载导入模板</a>{error && <p className="error-message" role="alert">{error}</p>}
    <div className="form-actions"><button type="button" className="secondary" onClick={close}>取消</button><button className="primary" disabled={pending}>{pending ? '导入中…' : '导入'}</button></div>
  </form>
}

const root = document.getElementById('root')
if (root) createRoot(root).render(<StrictMode><App /></StrictMode>)
