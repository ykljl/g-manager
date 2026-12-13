import type { Account, BrowserKind, ProxyRecord, Run } from './model'

// 环境是浏览器或实体设备的配置，账号可在之后绑定。
export interface EnvironmentOptions {
  timezone?: string
  interface_language?: string
  page_languages?: string
  geolocation?: string
  camera?: string
  microphone?: string
  notifications?: string
}
export interface EnvironmentInput {
  options?: EnvironmentOptions
  name: string
  kind: BrowserKind
  external_id: string
  expected_country: string | null
  proxy_id: number | null
  notes: string
}
export type ExitSource = 'browser' | 'proxy_test' | 'direct_test'
export interface ConnectionProbeInput {
  checked_at: string
  exit_ip: string
  exit_country: string
  endpoint: Pick<ProxyRecord, 'host' | 'port' | 'protocol'> | null
}
export interface EnvironmentSaveInput extends EnvironmentInput {
  detach_account?: boolean
  connection_probe?: ConnectionProbeInput
}
// 待核验邮箱只用于本次登录流程。只有服务端验证通过后才填充 account。
export interface PendingAccount {
  email_masked: string
  status: 'awaiting_login' | 'queued' | 'running'
  expires_at: string
  run_id: number | null
}
export interface BindingFailure {
  reason_code: string
  reason: string
}
export interface Environment extends EnvironmentInput {
  browser_locale?: {
    checked_at: string
    timezone_checked_at?: string | null
    timezone: string | null
    interface_language: string | null
    page_languages: string[]
  } | null
  id: number
  status: string
  proxy: ProxyRecord | null
  account: Account | null
  pending_account?: PendingAccount | null
  binding_failure?: BindingFailure | null
  latest: Run | null
  active_run: { id: number; status: string; trigger?: string; scope?: Run['scope'] } | null
  active_network_check?: { id: number; status: string } | null
  latest_observation: Observation | null
  network?: Omit<ConnectionProbeInput, 'endpoint'> & { source?: ExitSource } | null
  created_at: string
  updated_at: string
}
export interface ObservationInput {
  observed_at: string
  exit_ip: string | null
  exit_country: string | null
  search_location: string | null
  search_source_original: string | null
  terms_country_original: string | null
  terms_effective_date: string | null
  notes: string
}
export interface Observation extends ObservationInput {
  id: number
  environment_id: number
  source: 'device_manual'
  created_at: string
  search_country: string | null
  search_source_chinese: string | null
  terms_signed_in_verified: false
}
export interface BoundAccountInput {
  email?: string
  notes: string
  tags: string[]
  weekly_enabled?: boolean
}
export interface EnvironmentDetailsResponse {
  environment: Environment
  history: Run[]
  observations: Observation[]
  next_before_id?: number | null
}

// 实体设备拥有独立的观察记录，桌面采集由 Windows 浏览器适配器处理。
export function isMobile(kind: BrowserKind) {
  return kind === 'android' || kind === 'ios'
}
export function afterConfiguration(environment: Environment, observedAt?: string | null) {
  // 修改绑定后旧结果留在历史中，环境总览只把当前配置的核验结果标为有效。
  return Boolean(observedAt && Date.parse(observedAt) >= Date.parse(environment.updated_at))
}
export function latestObservation(environment: Environment) {
  const observation = environment.latest_observation
  return isMobile(environment.kind) && afterConfiguration(environment, observation?.created_at) ? observation : null
}
export function desktopRun(environment: Environment) {
  return isMobile(environment.kind) ? null : environment.latest
}
export function currentNetwork(environment: Environment) {
  const network = desktopRun(environment)?.browser_network
  return afterConfiguration(environment, network?.checked_at) ? network : null
}

// 独立试连的版本由服务端按 configuration_at 核对；保存配置前取得的试连也有效。
export function measuredExit(environment: Environment) {
  const combined = currentNetwork(environment)
  const standalone = environment.network
  if (!standalone) return combined
  if (!combined?.exit_country || Date.parse(standalone.checked_at) >= Date.parse(combined.checked_at)) return standalone
  return combined
}

function fixed(value?: string) { return value && value !== 'exit-ip' ? value : undefined }
function canonicalZone(value: string) {
  try { return new Intl.DateTimeFormat('en', { timeZone: value }).resolvedOptions().timeZone }
  catch { return value }
}
function sameLanguage(request: string, reported: string) {
  // 浏览器版本页常将 ja-JP 简写成 ja；两边都明确标出地区时才比较地区。
  try {
    const a = new Intl.Locale(request), b = new Intl.Locale(reported)
    return a.language === b.language && (!a.script || !b.script || a.script === b.script)
      && (!a.region || !b.region || a.region === b.region)
  } catch { return request === reported }
}

export function environmentConsistency(env: Environment) {
  const run = desktopRun(env)
  const search = run?.search, terms = run?.terms
  const network = currentNetwork(env)
  const exit = measuredExit(env)?.exit_country
  // 服务端已按当前绑定账号和平台版本隔离核验结果；编辑名称/备注/选项不作废已有位置与条款。
  const location = search?.estimated_country ?? null
  const agreement = terms?.signed_in_verified ? terms.terms_country_code : null
  const differences: string[] = [], missing: string[] = []
  const expected = env.expected_country || env.proxy?.expected_country
  const reference = exit || expected || location || agreement
  const base = exit ? '出口' : expected ? '预期地区' : '位置'
  if (!exit) missing.push('出口')
  if (expected && exit && expected !== exit) differences.push('出口与预期地区不同')
  if (network?.exit_matches_proxy === false) differences.push('浏览器与代理出口 IP 不同')
  if (network?.exit_country && exit && network.exit_country !== exit) differences.push('浏览器与试连地区不同')
  if (!location) missing.push('位置')
  else if (location !== reference) differences.push('位置与' + base + '不同')
  if (!agreement) missing.push('条款')
  else if (agreement !== reference) differences.push('条款与' + base + '不同')

  // 语言偏好不是所在地证据。只比较用户明确指定的语言和时区，不从语言反推国家。
  const locale = env.browser_locale
  const zone = fixed(env.options?.timezone)
  if (zone) {
    if (!locale?.timezone || !afterConfiguration(env, locale.timezone_checked_at ?? locale.checked_at)) missing.push('时区')
    else if (canonicalZone(zone) !== canonicalZone(locale.timezone)) differences.push('时区与设置不同')
  }
  for (const [name, configured, actual] of [
    ['界面语言', fixed(env.options?.interface_language), locale?.interface_language],
    ['网页首选语言', fixed(env.options?.page_languages)?.split(',')[0], locale?.page_languages[0]],
  ] as const) {
    if (!configured) continue
    if (!actual || !afterConfiguration(env, locale?.checked_at)) missing.push(name)
    else if (!sameLanguage(configured, actual)) differences.push(name + '与设置不同')
  }
  if (differences.length) return { label: '不一致', tone: 'red', detail: differences.join('；') } as const
  if (run?.status === 'failed' || run?.status === 'blocked') return { label: '检测未完成', tone: 'orange', detail: '' } as const
  if (missing.length) return { label: '待检测', tone: 'gray', detail: '待确认：' + missing.join('、') } as const
  return { label: '一致', tone: 'green', detail: '' } as const
}
