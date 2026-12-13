import { Badge } from './components'
import type { Account, Run } from './model'
import { time } from './model'

const loginBlockers = new Set([
  'invalid_login', 'login_unverified', 'account_mismatch', 'security_challenge',
  'consent_required', 'browser_sign_in_unsupported',
])

// 当前任务可能只在地点页遇到验证。已有同次登录证据时，按失败原因判断是否需要重新登录。
export function needsGoogleLogin(account: Account, run: Run | null = account.latest): boolean {
  const code = run?.reason_code
  if (code && loginBlockers.has(code)) {
    if (['account_mismatch', 'browser_sign_in_unsupported', 'invalid_login', 'login_unverified'].includes(code)) return true
    if (!run?.terms?.signed_in_verified) return true
  }
  return !account.last_signed_in_at && !run?.terms?.signed_in_verified
}

// 这里显示最近一次身份核验结果，浏览器是否正在运行由环境列表的浏览器状态单独显示。
export function GoogleLoginBadge({ account, run = account.latest, onRelogin }: {
  account: Account
  run?: Run | null
  onRelogin?: () => void
}) {
  if (!account.browser_kind) return null
  if (needsGoogleLogin(account, run)) {
    const expired = Boolean(run?.reason_code && loginBlockers.has(run.reason_code))
    const badge = <Badge tone={expired ? 'orange' : 'gray'}>
      {expired ? '登录已过期，点击重新登录' : '登录待核验'}
    </Badge>
    if (onRelogin) {
      return <button type="button" className="badge-button" onClick={onRelogin}
        aria-label={'重新登录 ' + account.name}
        title="点击打开独立浏览器重新登录并核验账号">{badge}</button>
    }
    return badge
  }
  const verifiedAt = account.last_signed_in_at ?? run?.terms?.checked_at
  return <div className="google-login-result">
    <Badge tone="green">最近登录已核验</Badge>
    {verifiedAt && <small>{time(verifiedAt)}</small>}
  </div>
}
