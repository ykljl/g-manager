// 管理台账读取已登录管理员可见的邮箱和结构化核验结果。
export type AccountType = 'personal' | 'workspace' | 'unknown'
export type BrowserKind = 'adspower' | 'chrome' | 'edge' | 'android' | 'ios'
export type Tone = 'red' | 'orange' | 'yellow' | 'green' | 'gray' | 'blue'
export type ProductId = 'gemini_web' | 'gemini_mobile' | 'google_ai_pro' | 'terms_faq'

export interface AccountInput {
  code: string
  name: string
  email?: string
  account_type: AccountType
  group_name: string
  notes: string
  browser_kind: BrowserKind
  browser_profile_id: string
  proxy_id: number | null
  weekly_enabled: boolean
}
export interface Account extends Omit<AccountInput, 'browser_kind' | 'browser_profile_id' | 'email'> {
  browser_kind: BrowserKind | null
  browser_profile_id: string | null
  id: number
  sequence?: number
  tags?: string[]
  email?: string | null
  email_masked: string
  proxy: ProxyRecord | null
  environment_id?: number | null
  environment_name?: string | null
  last_checked_at: string | null
  last_signed_in_at: string | null
  status: string
  active_run?: { id: number; status: string } | null
  latest: Run | null
  products?: Product[]
  indicators?: Indicator[]
  warmup?: Warmup
}
// 自动保活养号的随机时段与行为强度。服务端返回合并默认值后的完整计划。
export interface WarmupWindow { start: string; end: string }
export interface WarmupPlan {
  timezone: string
  windows: WarmupWindow[]
  watch_minutes: number[]
  videos: number[]
  like_chance: number
  search_chance: number
  google_chance: number
  gap_minutes: number
  mute_audio?: boolean
}
export interface Warmup {
  enabled: boolean
  state: 'disabled' | 'idle' | 'queued' | 'running'
  next_at: string | null
  started_at: string | null
  last_at: string | null
  last_status: string | null
  sessions: number
  watch_minutes: number
  likes: number
  plan: WarmupPlan
}
export interface WarmupAction {
  kind: string
  detail: string | null
  seconds: number
}
export interface WarmupSessionItem {
  id: number
  account_id: number
  environment_id: number | null
  status: string
  trigger: string
  worker_id: string | null
  watch_seconds: number
  liked: boolean
  has_preview?: boolean
  mute_audio?: boolean
  actions: WarmupAction[]
  plan: Partial<WarmupPlan>
  reason_code: string | null
  reason: string | null
  scheduled_for: string | null
  started_at: string | null
  completed_at: string | null
  created_at: string
}
export interface SystemInfo {
  mode: 'local' | 'server'
  auth_required?: boolean
  remote_browser?: boolean
  app_name?: string
  version?: string
  platform?: string
  python_version?: string
  runner?: { online: boolean; worker_id: string | null; last_heartbeat_at: string | null } | null
}
export const WARMUP_STATE: Record<Warmup['state'], [string, Tone]> = {
  disabled: ['已关闭', 'gray'], idle: ['自动保活中', 'green'],
  queued: ['养号排队中', 'blue'], running: ['正在养号', 'blue'],
}
// 旧台账里可能仅有掩码。所有管理员视图使用同一个回退规则。
export function accountEmail(account: Pick<Account, 'email' | 'email_masked'>): string {
  return account.email || account.email_masked
}
export interface ProxyInput {
  name: string
  expected_country?: string
  host: string
  port: number
  protocol: string
  provider: string
  expires_on: string | null
  connection_probe?: {
    checked_at: string
    exit_ip: string
    exit_country: string
    endpoint: { host: string; port: number; protocol: string }
  }
}
export interface ProxyRecord extends ProxyInput {
  id: number
  has_server_credential?: boolean
  last_checked_at?: string | null
  status?: string
  last_result?: ProxyResult
}
export interface RunnerRegistryResult {
  saved: boolean
  count?: number
  credentials?: false
  error?: string
}
export interface RunnerStatus {
  configured: boolean
  worker_id: string
  online: boolean
  last_heartbeat_at: string | null
  selected_environment_ids: number[]
  profiles: Record<string, { selected: boolean; uploaded: boolean; profile_id: string }>
  proxy_credentials: Record<string, boolean>
}
export interface SearchResult {
  estimated_location: string | null
  estimated_country: string | null
  estimated_region: string | null
  source_label_original: string | null
  source_label_chinese: string | null
  checked_at: string
  evidence_url: string
  screenshot_path: string | null
}
export interface SystemUpdateInfo {
  current_version: string
  latest_version: string | null
  has_update: boolean
  release_url: string
  release_name?: string | null
  notes?: string | null
  published_at?: string | null
  checked_at?: string
  error?: string | null
}
// 服务端只翻译已识别的定位依据。遇到新文案，优先展示 Google 提供的原文。
export function locationBasis(original?: string | null, chinese?: string | null) {
  return chinese && chinese !== '未知定位依据' && chinese !== '未知' ? chinese : original
}
export interface TermsResult {
  terms_country_original: string | null
  terms_country_chinese: string | null
  terms_country_code: string | null
  terms_effective_date: string | null
  checked_at: string
  terms_url: string
  screenshot_path: string | null
  signed_in_verified: boolean
}
export interface ProxyResult {
  exit_country?: string | null
  exit_ip?: string | null
  tcp_ok?: boolean | null
  http_ok?: boolean | null
  dns_ok?: boolean | null
  reason?: string
  evidence_url?: string
  source_url?: string
  checked_at?: string
}
export interface Product {
  product_id: ProductId
  status: 'supported' | 'unsupported' | 'conditional' | 'unknown'
  reason: string
  source_url: string
  fetched_at?: string | null
  version_hash?: string
  account_type?: AccountType
}
export interface Indicator { level: string; label: string; source_url?: string | null }
// 浏览器页面探测与代理可用性试连各自保留，面板不会用后者代替实测出口。
export interface BrowserNetwork {
  exit_matches_proxy?: boolean | null
  checked_at: string
  http_ok: boolean | null
  exit_ip: string | null
  exit_country: string | null
  expected_country: string | null
  reason: string | null
  source_url: string | null
}
export interface Run {
  environment_id?: number | null
  id: number
  status: string
  scope?: 'all' | 'location' | 'terms' | 'locale'
  reason_code?: string
  reason?: string
  started_at: string | null
  completed_at: string | null
  search: SearchResult | null
  terms: TermsResult | null
  proxy: ProxyResult | null
  browser_network?: BrowserNetwork | null
  products?: Product[]
  indicators?: Indicator[]
}
export interface CatalogItem {
  product_id: ProductId
  name: string
  source_url: string
  last_attempt_at: string | null
  last_success_at: string | null
  available: boolean
  complete: boolean
  version_hash: string | null
  entry_count: number
  error?: string | null
}
export interface Snapshot {
  version_hash: string
  fetched_at: string
  entry_count: number
  added?: string[] | Record<string, unknown>
  removed?: string[] | Record<string, unknown>
  changed?: string[] | Record<string, unknown>
}
export interface Notice {
  id: number
  message?: string
  title?: string
  level?: string
  created_at: string
  source_url?: string | null
  read_at?: string | null
  is_read?: boolean
}
export interface AuditLog {
  id: number
  action: string
  entity?: string
  entity_type?: string
  target_type?: string
  entity_id?: string | number
  target_id?: string | number
  created_at: string
}

export const PRODUCTS: { id: ProductId; name: string }[] = [
  { id: 'gemini_web', name: 'Gemini 网页版' },
  { id: 'gemini_mobile', name: 'Gemini 手机端' },
  { id: 'google_ai_pro', name: 'Google AI Pro' },
]
export const ACCOUNT_TYPES: Record<AccountType, string> = {personal: '个人账号', workspace: 'Workspace', unknown: '未知'}
export const BROWSERS: Record<BrowserKind, string> = {chrome: 'Chrome', edge: 'Edge', android: 'Android', ios: 'iPhone / iPad', adspower: 'AdsPower'}
export const PRODUCT_STATUS: Record<Product['status'], [string, Tone]> = {
  supported: ['官方支持', 'green'], unsupported: ['不支持', 'red'], conditional: ['条件支持', 'orange'], unknown: ['待核验', 'gray'],
}
export const RUN_STATUS: Record<string, [string, Tone]> = {
  unchecked: ['尚未核验', 'gray'], pending: ['后台核验排队中', 'blue'], queued: ['后台核验排队中', 'blue'],
  running: ['正在后台核验', 'blue'], completed: ['已核验', 'green'],
  success: ['已核验', 'green'], partial: ['部分项目待核验', 'orange'], failed: ['核验失败', 'orange'],
  cancelled: ['已取消', 'gray'], blocked: ['需要人工处理', 'orange'], paused: ['已暂停', 'orange'],
}
export function tone(level?: string): Tone {
  const levels: Record<string, Tone> = {red: 'red', error: 'red', critical: 'red', orange: 'orange', amber: 'orange', yellow: 'yellow', warning: 'yellow', green: 'green', success: 'green', blue: 'blue', info: 'blue'}
  return levels[level ?? ''] ?? 'gray'
}
export function time(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short', hour12: false }).format(date)
}
export function country(code?: string | null): string {
  if (!code || !/^[a-z]{2}$/i.test(code)) return code || '—'
  if (code.toUpperCase() === 'CN') return '中国大陆'
  return new Intl.DisplayNames(['zh-CN'], { type: 'region' }).of(code.toUpperCase()) ?? code
}
