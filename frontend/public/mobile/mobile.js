// 链接令牌只在本次页面内存，网络请求使用 Authorization 请求头。
const token = location.hash.slice(1)
if (location.hash) history.replaceState(null, '', location.pathname)
const notice = document.querySelector('#notice')
const form = document.querySelector('#observations')
const submit = document.querySelector('#submit')
const detector = document.querySelector('#detect-network')

function showNotice(message, state = '') {
  notice.className = 'notice ' + state
  notice.hidden = !message
  notice.textContent = message
}

async function api(path, payload) {
  const response = await fetch(path, {
    method: payload === undefined ? 'GET' : 'POST',
    headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
    redirect: 'error',
    cache: 'no-store',
    body: payload === undefined ? undefined : JSON.stringify(payload),
  })
  const result = await response.json()
  if (!response.ok) {
    const detail = typeof result.detail === 'string' ? result.detail : '观测内容有误，请检查已填字段。'
    throw new Error(detail)
  }
  return result
}

async function prepare() {
  if (!/^[A-Za-z0-9_-]{43}$/.test(token)) {
    showNotice('请从环境详情生成专用链接，再用手机打开。', 'error')
    return
  }
  try {
    const details = await api('/api/mobile/session')
    const platform = document.querySelector('#platform')
    platform.textContent = details.platform === 'ios' ? 'iPhone · 手工核验' : 'Android · 手工核验'
    platform.hidden = false
    document.querySelector('#title').textContent = details.environment_name
    document.querySelector('#account').textContent = details.account_masked ? 'Google 账号 ' + details.account_masked : '仅检测手机出口'
    document.querySelector('#google-search').hidden = !details.account_masked
    document.querySelector('#google-terms').hidden = !details.account_masked
    const plannedProxy = details.proxy_plan
    document.querySelector('#proxy-plan').textContent = plannedProxy
      ? '已登记代理 ' + plannedProxy.name + ' · ' + plannedProxy.protocol.toUpperCase()
      : '使用手机当前网络'
    document.querySelector('#expires').textContent = '有效至 ' + new Date(details.expires_at).toLocaleTimeString('zh-CN', { hour12: false })
    form.hidden = false
    showNotice('填写这一台手机上看到的信号。未确认的项目可以留空。')
  } catch (error) {
    showNotice(error.message || '无法读取手机环境，请重新生成链接。', 'error')
  }
}

detector.addEventListener('click', async () => {
  detector.disabled = true
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), 10000)
  try {
    // 这条请求直接由手机浏览器发出，测量客户设备真正使用的出口。
    const response = await fetch('https://www.cloudflare.com/cdn-cgi/trace', {
      cache: 'no-store', credentials: 'omit', redirect: 'error', signal: controller.signal,
    })
    if (!response.ok) throw new Error()
    const body = await response.text()
    if (body.length > 4096) throw new Error()
    const ip = body.match(/^ip=([\da-fA-F:.]{3,45})\r?$/m)?.[1]
    const code = body.match(/^loc=([A-Z]{2})\r?$/m)?.[1]
    if (!ip || !code || code === 'XX') throw new Error()
    form.elements.namedItem('exit_ip').value = ip
    form.elements.namedItem('exit_country').value = code
    showNotice('已检测到 ' + new Intl.DisplayNames(['zh-CN'], { type: 'region' }).of(code) + ' · ' + ip + '，提交后保存。', 'success')
  } catch {
    showNotice('手机出口检测失败，请检查网络或通过诊断原文填写。', 'error')
  } finally {
    clearTimeout(timeout)
    detector.disabled = false
  }
})

form.addEventListener('submit', async (event) => {
  event.preventDefault()
  const values = new FormData(form)
  const fields = Object.fromEntries(
    [...values.entries()].map(([key, value]) => [key, value.trim()]).filter(([, value]) => value)
  )
  if (!Object.keys(fields).length) {
    showNotice('至少填写一个在手机上看到的值。', 'error')
    return
  }
  if (fields.exit_country) fields.exit_country = fields.exit_country.toUpperCase()
  try {
    submit.disabled = true
    await api('/api/mobile/observation', { observed_at: new Date().toISOString(), ...fields })
    form.hidden = true
    form.reset()
    showNotice('已保存到对应环境。可以关闭此页。', 'success')
  } catch (error) {
    showNotice(error.message || '手机观察提交失败。', 'error')
    notice.scrollIntoView({ behavior: 'smooth', block: 'center' })
  } finally {
    submit.disabled = false
  }
})

void prepare()
