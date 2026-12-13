import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ArrowRight, LockKeyhole, Radar } from 'lucide-react'
import { ApiError, json } from './api'
import { native } from './desktop'
import type { Bridge } from './desktop'

export function LoginForm({ desktop, onSuccess }: {
  desktop?: Bridge; onSuccess: (status: string) => void
}) {
  const usernameField = useRef<HTMLInputElement>(null)
  const passwordField = useRef<HTMLInputElement>(null)
  const filledFromVault = useRef(false)
  const [savedUsername, setSavedUsername] = useState<string | null>(null)
  const [remember, setRemember] = useState(false)
  const [restoring, setRestoring] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const storage = desktop?.read_admin_login && desktop.update_admin_login ? desktop : undefined

  useEffect(() => {
    if (!storage?.read_admin_login) return
    let cancelled = false
    const read = storage.read_admin_login
    setRestoring(true)
    async function restore() {
      try {
        // 先读取凭据对应的账号。只在当前账号匹配且密码栏为空时填入掩码控件。
        const saved = await native(read(null))
        const username = usernameField.current
        const password = passwordField.current
        if (cancelled || !saved || !username || !password) return
        setSavedUsername(saved.username)
        setRemember(true)
        if (!username.value) username.value = saved.username
        if (username.value.trim() !== saved.username || password.value) return
        const credential = await native(read(saved.username))
        if (!cancelled && username.value.trim() === saved.username && !password.value && credential?.password) {
          password.value = credential.password
          filledFromVault.current = true
        }
      } catch (exception) {
        if (!cancelled) setError(exception instanceof Error ? exception.message : '无法读取已记住的账号')
      } finally {
        if (!cancelled) setRestoring(false)
      }
    }
    void restore()
    return () => { cancelled = true }
  }, [storage])

  function clearAutofill() {
    if (!filledFromVault.current) return
    if (passwordField.current) passwordField.current.value = ''
    filledFromVault.current = false
  }

  async function changeRemember(checked: boolean) {
    setRemember(checked)
    setError('')
    if (checked || !savedUsername || !storage?.update_admin_login) return
    setBusy(true)
    try {
      await native(storage.update_admin_login(null, null))
      clearAutofill()
      setSavedUsername(null)
    } catch (exception) {
      setRemember(true)
      setError(exception instanceof Error ? exception.message : '无法清除已记住的密码')
    } finally { setBusy(false) }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const account = String(data.get('username') ?? '').trim()
    const password = String(data.get('password') ?? '')
    const fromVault = filledFromVault.current && savedUsername === account
    setBusy(true); setError('')
    try {
      const result = await json<{ username: string }>('/api/auth/login', 'POST', { username: account, password })
      let status = ''
      if (remember && !fromVault && storage?.update_admin_login) {
        try { await native(storage.update_admin_login(result.username, password)) }
        catch { status = '已登录。Windows 凭据管理器未能记住密码。' }
      }
      onSuccess(status)
    } catch (exception) {
      if (fromVault && exception instanceof ApiError && exception.status === 401) {
        clearAutofill()
        setSavedUsername(null)
        let status = '已记住的密码已失效，请输入当前密码。'
        try {
          if (storage?.update_admin_login) await native(storage.update_admin_login(null, null))
        } catch { status = '已记住的密码已失效，清除失败。请重新输入密码。' }
        setError(status)
      } else {
        setError(exception instanceof Error ? exception.message : '登录失败')
      }
    } finally { setBusy(false) }
  }

  return <div className="login-shell"><div className="login-card">
    <div className="brand-icon"><Radar size={26} aria-hidden /></div><h1>G Manager</h1><p>Google 账号地区核验与管理中心</p>
    <form className="form" onSubmit={submit}>
      <label>管理员账号<input ref={usernameField} name="username" autoComplete="username" required maxLength={254}
        disabled={busy} onInput={event => { if (event.currentTarget.value.trim() !== savedUsername) clearAutofill() }} /></label>
      <label>密码<input ref={passwordField} name="password" type="password" autoComplete="current-password" required
        maxLength={256} disabled={busy} onInput={() => { filledFromVault.current = false }} /></label>
      {storage && <label className="checkbox login-remember">
        <input name="remember" type="checkbox" checked={remember} disabled={busy || restoring}
          onChange={event => void changeRemember(event.target.checked)} />记住密码
      </label>}
      {error && <p role="alert" className="error-message">{error}</p>}
      <button className="primary" disabled={busy || restoring}><LockKeyhole size={16} aria-hidden />{busy ? '正在连接…' : '进入管理后台'}<ArrowRight size={15} aria-hidden /></button>
    </form>
  </div></div>
}
