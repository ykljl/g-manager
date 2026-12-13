import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Clock3, Play, RefreshCw, Settings2, Square, Volume2, VolumeX } from 'lucide-react'
import { warmupSessions } from './api'
import { Badge, Empty } from './components'
import { WARMUP_STATE, accountEmail, time } from './model'
import type { Account, Tone, Warmup, WarmupPlan, WarmupSessionItem } from './model'

// 旧接口没有保活字段时，列表按关闭状态显示，不隐藏这一列。
export const EMPTY_WARMUP: Warmup = {
  enabled: false, state: 'disabled', next_at: null, started_at: null, last_at: null, last_status: null,
  sessions: 0, watch_minutes: 0, likes: 0,
  plan: {
    timezone: '', windows: [{ start: '11:30', end: '14:00' }, { start: '19:30', end: '22:30' }],
    watch_minutes: [8, 20], videos: [1, 3], like_chance: 0.35, search_chance: 0.5,
    google_chance: 0.4, gap_minutes: 90, mute_audio: true,
  },
}

// 列表里的保活状态：开关、下一次随机时段、可点击查看详情和累计养号量。
export function WarmupSignal({ account, warmup, busy, browserRunning, onToggle, onPlan, onRun, onInspect }: {
  account: Account
  warmup: Warmup
  busy: boolean
  browserRunning?: boolean
  onToggle: (enabled: boolean) => void
  onPlan: () => void
  onRun: () => void
  onInspect?: () => void
}) {
  const [label, tone] = WARMUP_STATE[warmup.enabled ? warmup.state : 'disabled']
  const warmupBusy = warmup.state === 'running' || warmup.state === 'queued'
  const next = warmup.enabled && warmup.state === 'idle' ? warmup.next_at : null
  const watched = warmup.watch_minutes >= 60
    ? Math.round(warmup.watch_minutes / 6) / 10 + ' 小时'
    : warmup.watch_minutes + ' 分钟'
  const badge = <Badge tone={tone}>{label}</Badge>
  return <div className="env-signal warmup-signal">
    {onInspect
      ? <button type="button" className="badge-button" onClick={onInspect}
        aria-label={'查看自动保活详情 ' + account.name}
        title="点击查看当前正在执行的行为步骤与历史保活记录">{badge}</button>
      : badge}
    {warmup.enabled && next && <small title={time(next)}>下次 {time(next)}</small>}
    {warmup.enabled && warmup.state === 'running' && <small>{warmup.plan?.mute_audio === false ? '正在有声保活，点上方状态看实时画面' : '正在静默保活，点上方状态看实时画面'}</small>}
    {warmup.enabled && warmup.state === 'queued' && <small>等待后台运行器领取</small>}
    {browserRunning && !warmupBusy && <small>独立浏览器已打开，已暂停检测与养号</small>}
    {warmup.sessions > 0 && <small>已养 {warmup.sessions} 次 · 观看 {watched} · 点赞 {warmup.likes}</small>}
    {!warmup.enabled && warmup.last_at && <small>上次 {time(warmup.last_at)}</small>}
    <div className="env-row-actions">
      <label className="weekly-control"
        title={browserRunning && !warmup.enabled ? '请先关闭已打开的独立浏览器再开启自动保活' : '在配置的随机时段自动打开该环境刷 YouTube、偶尔点赞'}>
        <input type="checkbox" role="switch" aria-label={'自动保活养号 ' + account.name}
          checked={warmup.enabled} disabled={busy || (!!browserRunning && !warmup.enabled)}
          onChange={event => onToggle(event.target.checked)} />
        自动保活
      </label>
      <button type="button" className="text-button env-open" aria-label={'养号计划 ' + account.name} onClick={onPlan}>
        <Settings2 size={13} aria-hidden />计划
      </button>
      {warmup.enabled && <button type="button" className="text-button env-open"
        disabled={busy || !!browserRunning || warmupBusy}
        title={browserRunning ? '请先关闭已打开的独立浏览器再养号' : warmupBusy ? '该环境正在保活养号中' : '立即触发一次保活养号'}
        aria-label={'立即养号 ' + account.name} onClick={onRun}>
        <Play size={13} aria-hidden />立即养号
      </button>}
    </div>
  </div>
}

function minutes(value: string, fallback: number) {
  const parsed = Number(value)
  return Number.isFinite(parsed) && parsed >= 1 ? Math.round(parsed) : fallback
}

function percent(value: string, fallback: number) {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? Math.min(Math.max(Math.round(parsed) / 100, 0), 1) : fallback
}

function windowAt(plan: WarmupPlan, index: number) {
  return plan.windows[index] ?? { start: index ? '19:30' : '11:30', end: index ? '22:30' : '14:00' }
}

// 编辑随机时段与行为强度。保存时连同当前开关一起提交，避免误改状态。
export function WarmupPlanForm({ account, warmup, close, save }: {
  account: Account
  warmup: Warmup
  close: () => void
  save: (enabled: boolean, plan: WarmupPlan) => Promise<void>
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const plan = warmup.plan
  const noon = windowAt(plan, 0)
  const evening = windowAt(plan, 1)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const value = (key: string) => String(data.get(key) ?? '').trim()
    const next: WarmupPlan = {
      timezone: value('timezone'),
      windows: [
        { start: value('noon_start'), end: value('noon_end') },
        { start: value('evening_start'), end: value('evening_end') },
      ],
      watch_minutes: [minutes(value('watch_min'), 8), minutes(value('watch_max'), 20)],
      videos: [minutes(value('videos_min'), 1), minutes(value('videos_max'), 3)],
      like_chance: percent(value('like_chance'), 0.35),
      search_chance: percent(value('search_chance'), 0.5),
      google_chance: percent(value('google_chance'), 0.4),
      gap_minutes: minutes(value('gap_minutes'), 90),
      mute_audio: data.has('mute_audio'),
    }
    if (next.watch_minutes[0] > next.watch_minutes[1]) {
      setError('观看时长的最小值不能大于最大值。')
      return
    }
    if (next.videos[0] > next.videos[1]) {
      setError('视频个数的最小值不能大于最大值。')
      return
    }
    try {
      setBusy(true); setError('')
      await save(warmup.enabled, next)
    } catch (exception) {
      setError(exception instanceof Error ? exception.message : '养号计划保存失败')
    } finally { setBusy(false) }
  }
  return <form className="form" onSubmit={submit}>
    <p>此计划仅适用于「{account.environment_name || account.name}」的 {account.email || account.email_masked}。不同环境独立排期，可以同时运行。</p>
    {error && <p role="alert" className="error-message">{error}</p>}
    <div className="form-grid">
      <label>中午时段开始<input name="noon_start" type="time" required defaultValue={noon.start} /></label>
      <label>中午时段结束<input name="noon_end" type="time" required defaultValue={noon.end} /></label>
      <label>晚上时段开始<input name="evening_start" type="time" required defaultValue={evening.start} /></label>
      <label>晚上时段结束<input name="evening_end" type="time" required defaultValue={evening.end} /></label>
      <label>观看最少分钟<input name="watch_min" type="number" min={1} max={90} required defaultValue={plan.watch_minutes[0]} /></label>
      <label>观看最多分钟<input name="watch_max" type="number" min={1} max={90} required defaultValue={plan.watch_minutes[1]} /></label>
      <label>最少视频数<input name="videos_min" type="number" min={1} max={6} required defaultValue={plan.videos[0]} /></label>
      <label>最多视频数<input name="videos_max" type="number" min={1} max={6} required defaultValue={plan.videos[1]} /></label>
      <label>点赞概率 %<input name="like_chance" type="number" min={0} max={100} required defaultValue={Math.round(plan.like_chance * 100)} /></label>
      <label>Google 搜索概率 %<input name="search_chance" type="number" min={0} max={100} required defaultValue={Math.round(plan.search_chance * 100)} /></label>
      <label>其他 Google 页面概率 %<input name="google_chance" type="number" min={0} max={100} required defaultValue={Math.round(plan.google_chance * 100)} /></label>
      <label>本账号最短间隔（分钟）<input name="gap_minutes" type="number" min={15} max={720} required defaultValue={plan.gap_minutes} /></label>
      <small className="span-two">从本账号上次结束算起，间隔过后再随机选时间，同一时段可能运行多次。首次运行和「立即养号」不受此限制。</small>
      <label className="span-two">计划时区<small>留空时优先使用环境固定时区，其次使用浏览器实测时区。两者都没有时按 UTC 排期。</small>
        <input name="timezone" maxLength={80} defaultValue={plan.timezone} placeholder="跟随环境时区" /></label>
      <label className="checkbox span-two">
        <input name="mute_audio" type="checkbox" defaultChecked={plan.mute_audio ?? true} />
        静默保活（默认静音播放；取消勾选可在下一次保活时开启声音）
      </label>
    </div>
    <p className="muted"><Clock3 size={14} aria-hidden /> 服务器版由云端后台静默执行；本地版需保持本地采集器开启。同一环境的养号与核验不会同时运行。</p>
    <div className="form-actions">
      <button className="secondary" type="button" onClick={close}>取消</button>
      <button className="primary" disabled={busy}>{busy ? '保存中…' : '保存计划'}</button>
    </div>
  </form>
}

const SESSION_STATUS: Record<string, [string, Tone]> = {
  queued: ['排队等待中', 'blue'],
  running: ['正在静默保活', 'blue'],
  completed: ['已完成', 'green'],
  partial: ['部分完成', 'orange'],
  failed: ['执行失败', 'red'],
  cancelled: ['已取消', 'gray'],
}

const ACTION_LABELS: Record<string, string> = {
  network: '校验代理出口',
  google_home: '打开 Google 首页核验登录态',
  google_search: '执行 Google 普通词条搜索',
  youtube_home: '浏览 YouTube 首页',
  youtube_watch: '播放 YouTube 视频',
  youtube_like: '随机点赞视频',
  google_home_again: '回访 Google 首页收尾',
}

function formatDuration(seconds: number): string {
  if (!seconds || seconds <= 0) return '0 秒'
  const mins = Math.floor(seconds / 60)
  const secs = seconds % 60
  return mins > 0 ? `${mins} 分 ${secs} 秒` : `${secs} 秒`
}

function formatWorker(workerId: string | null): string {
  if (!workerId) return '待分配'
  if (workerId === 'server-runner') return '云端服务器运行器'
  return workerId
}

// 展示账号当前及最近保活养号会话的实时步骤、实时画面、声音开关与历史动作。
export function WarmupDetailPanel({ account, close, onToggleMute, onCancelActive }: {
  account: Account
  close: () => void
  onToggleMute?: (mute: boolean) => Promise<void>
  onCancelActive?: () => Promise<void>
}) {
  const [sessions, setSessions] = useState<WarmupSessionItem[]>([])
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [lastSyncedAt, setLastSyncedAt] = useState('')
  const [error, setError] = useState('')
  const [togglingMute, setTogglingMute] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [muteNotice, setMuteNotice] = useState('')
  const [frameTick, setFrameTick] = useState(() => Date.now())
  const [previewFailed, setPreviewFailed] = useState(false)

  const load = useCallback(async (manual = false) => {
    if (manual) setRefreshing(true)
    try {
      const data = await warmupSessions(account.id)
      setSessions(data.sessions)
      setLastSyncedAt(new Date().toLocaleTimeString('zh-CN', { hour12: false }))
      setError('')
    } catch (exception) {
      setError(exception instanceof Error ? exception.message : '读取保活记录失败')
    } finally {
      setLoading(false)
      if (manual) window.setTimeout(() => setRefreshing(false), 300)
    }
  }, [account.id])

  useEffect(() => {
    void load()
  }, [load])

  const active = sessions[0]?.status === 'running' || sessions[0]?.status === 'queued'
  const running = sessions[0]?.status === 'running'
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => {
      if (!document.hidden) void load()
    }, 3000)
    return () => window.clearInterval(timer)
  }, [active, load])

  useEffect(() => {
    if (!running) return
    const frameTimer = window.setInterval(() => {
      if (!document.hidden) setFrameTick(Date.now())
    }, 3000)
    return () => window.clearInterval(frameTimer)
  }, [running])

  const warmup = account.warmup ?? EMPTY_WARMUP
  const latest = sessions[0]
  const latestBadge = latest ? (SESSION_STATUS[latest.status] ?? [latest.status, 'gray' as Tone]) : null
  const isMuted = account.warmup?.plan?.mute_audio ?? latest?.mute_audio ?? true

  async function toggleMute() {
    if (!onToggleMute || togglingMute) return
    setTogglingMute(true)
    setMuteNotice('')
    try {
      await onToggleMute(!isMuted)
      setMuteNotice(!isMuted
        ? '已切换为静音保活，将在下一次保活任务启动时生效。'
        : '已开启保活声音，将在下一次保活任务启动时生效（Windows 本地版可直接听到声音）。')
    } catch (exception) {
      setError(exception instanceof Error ? exception.message : '切换声音配置失败')
    } finally {
      setTogglingMute(false)
    }
  }

  async function cancelActive() {
    if (!onCancelActive || cancelling) return
    setCancelling(true)
    setError('')
    try {
      await onCancelActive()
      await load()
    } catch (exception) {
      setError(exception instanceof Error ? exception.message : '停止养号失败')
    } finally {
      setCancelling(false)
    }
  }

  return <div className="detail-stack">
    <div className="remote-browser-bar">
      <div className="env-row-actions">
        <strong>{accountEmail(account)}</strong>
        <Badge tone={warmup.enabled ? 'green' : 'gray'}>{warmup.enabled ? '自动保活已开启' : '自动保活已关闭'}</Badge>
        {warmup.enabled && warmup.next_at && <small className="muted">下次计划 {time(warmup.next_at)}</small>}
      </div>
      <div className="actions">
        {active && onCancelActive && <button type="button" className="danger" disabled={cancelling} onClick={() => void cancelActive()}>
          <Square size={13} aria-hidden />{cancelling ? '停止中…' : '停止养号'}
        </button>}
        {onToggleMute && <button type="button" className="secondary" disabled={togglingMute} onClick={() => void toggleMute()}>
          {isMuted ? <><VolumeX size={14} aria-hidden />静音运行（点击开启声音）</> : <><Volume2 size={14} aria-hidden />已开启声音（点击切换静音）</>}
        </button>}
        <button type="button" className={refreshing ? 'secondary btn-loading' : 'secondary'} disabled={loading || refreshing}
          onClick={() => { setFrameTick(Date.now()); void load(true) }}>
          <RefreshCw size={14} className={refreshing ? 'spin' : undefined} aria-hidden />{refreshing ? '刷新中…' : '刷新进度'}
        </button>
      </div>
    </div>

    {muteNotice && <p role="status" className="success-message">{muteNotice}</p>}
    {error && <p role="alert" className="error-message">{error}</p>}
    {loading && !sessions.length ? <Empty>正在读取保活执行详情…</Empty> : !latest ? (
      <Empty>
        <strong>暂无保活执行记录</strong>
        <span>开启自动保活或点击“立即养号”后，可在这里实时看到浏览器画面与每一步操作。</span>
      </Empty>
    ) : <>
      <article className="detail-card warmup-card">
        <div className="remote-browser-bar" style={{ width: '100%' }}>
          <div className="env-row-actions">
            <strong>最近一次任务 #{latest.id}</strong>
            {latestBadge && <Badge tone={latestBadge[1]}>{latestBadge[0]}</Badge>}
            <small className="muted">{latest.trigger === 'manual' ? '手动立即触发' : '自动随机时段'}</small>
          </div>
          {onToggleMute
            ? <button type="button" className="text-button" disabled={togglingMute} onClick={() => void toggleMute()}
                title={isMuted ? '点击开启保活声音（下次任务生效）' : '点击切回静音保活'}>
                {isMuted ? <><VolumeX size={13} aria-hidden /> 静音运行中 · 点击开启声音</>
                  : <><Volume2 size={13} aria-hidden /> 已开启声音 · 点击静音</>}
              </button>
            : <small className="muted">{isMuted ? <><VolumeX size={13} aria-hidden /> 静音运行</> : <><Volume2 size={13} aria-hidden /> 已开启声音</>}</small>}
        </div>
        <dl className="detail-meta">
          <dt>执行节点</dt><dd>{formatWorker(latest.worker_id)}</dd>
          <dt>开始时间</dt><dd>{time(latest.started_at ?? latest.scheduled_for ?? latest.created_at)}</dd>
          <dt>结束时间</dt><dd>{latest.completed_at ? time(latest.completed_at) : '进行中'}</dd>
          <dt>观看时长</dt><dd>{formatDuration(latest.watch_seconds)}{latest.liked ? ' · 已点赞视频' : ''}</dd>
        </dl>
        {latest.status === 'running' && <div className="warmup-preview-box">
          <small className="muted">保活浏览器实时画面（每 3 秒自动刷新，当前处于网页动作视图）</small>
          <img className="warmup-preview-img"
            style={previewFailed ? { position: 'absolute', width: 1, height: 1, opacity: 0, pointerEvents: 'none' } : undefined}
            src={'/api/warmup/' + latest.id + '/preview?t=' + frameTick}
            alt={'保活任务 #' + latest.id + ' 实时画面'}
            onLoad={() => setPreviewFailed(false)}
            onError={() => setPreviewFailed(true)} />
          {previewFailed && <p className="muted">正在等待保活浏览器传回实时画面…</p>}
        </div>}
        {latest.reason && <p className="error-message" style={{ width: '100%' }}>{latest.reason}</p>}
        <div style={{ width: '100%' }}>
          <small className="muted">执行步骤与实时动作（每 3 秒自动同步{lastSyncedAt ? ' · 上次同步 ' + lastSyncedAt : ''}）</small>
          {latest.actions.length > 0 ? <ul className="warmup-timeline">
            {latest.actions.map((action, index) => (
              <li key={index}>
                <strong>{ACTION_LABELS[action.kind] ?? action.kind}</strong>
                {action.detail && <span className="muted"> · {action.detail}</span>}
                {action.seconds > 0 && <span className="muted"> · {formatDuration(action.seconds)}</span>}
              </li>
            ))}
          </ul> : (
            <p className="muted" style={{ marginTop: 6 }}>
              {latest.status === 'queued' ? '任务正在排队，等待运行器空闲后立即领取执行。'
                : latest.status === 'running' ? '运行器已认领任务，正在启动独立浏览器并校验代理出口…'
                : '本次会话未上报具体步骤。'}
            </p>
          )}
        </div>
      </article>

      {sessions.length > 1 && <div>
        <h3 style={{ marginBottom: 8 }}>历史记录（最近 {sessions.length - 1} 次）</h3>
        <ul className="timeline">
          {sessions.slice(1).map(item => {
            const [stLabel, stTone] = SESSION_STATUS[item.status] ?? [item.status, 'gray' as Tone]
            return <li key={item.id}>
              <details>
                <summary>
                  <strong>#{item.id}</strong>
                  <Badge tone={stTone}>{stLabel}</Badge>
                  <span>{time(item.started_at ?? item.created_at)}</span>
                  <span className="muted">观看 {formatDuration(item.watch_seconds)}{item.liked ? ' · 已点赞' : ''}</span>
                </summary>
                <div className="detail-stack">
                  <small className="muted">执行节点：{formatWorker(item.worker_id)} · {item.trigger === 'manual' ? '手动触发' : '自动定时'}</small>
                  {item.reason && <p className="error-message">{item.reason}</p>}
                  {item.actions.length > 0 && <ul className="warmup-timeline">
                    {item.actions.map((action, index) => (
                      <li key={index}>
                        <strong>{ACTION_LABELS[action.kind] ?? action.kind}</strong>
                        {action.detail && <span className="muted"> · {action.detail}</span>}
                        {action.seconds > 0 && <span className="muted"> · {formatDuration(action.seconds)}</span>}
                      </li>
                    ))}
                  </ul>}
                </div>
              </details>
            </li>
          })}
        </ul>
      </div>}
    </>}
    <div className="form-actions">
      <button type="button" className="secondary" onClick={close}>关闭</button>
    </div>
  </div>
}
