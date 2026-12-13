import type {AccountInput, AccountType, BrowserKind} from './model'

// 读取 Excel 常见 UTF-8 CSV。逐字符识别引号字段，保留其中合法的逗号与换行。
export function parseAccounts(input: string): AccountInput[] {
  const text = input.replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n')
  const rows: string[][] = []
  let row: string[] = []
  let field = ''
  let quoted = false
  let closed = false
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index]
    if (quoted) {
      if (char === '"' && text[index + 1] === '"') { field += '"'; index += 1 }
      else if (char === '"') { quoted = false; closed = true }
      else field += char
    } else if (char === ',' || char === '\n') {
      row.push(field)
      field = ''
      closed = false
      if (char === '\n') { rows.push(row); row = [] }
    } else if (char === '"' && field === '' && !closed) {
      quoted = true
    } else {
      if (closed || char === '"') throw new Error('CSV 中有未按规范引用的字段')
      field += char
    }
  }
  if (quoted) throw new Error('CSV 中有未关闭的双引号')
  row.push(field)
  rows.push(row)
  const header = rows.shift()?.map(value => value.trim()) ?? []
  const required = ['code', 'name', 'email', 'browser_kind', 'browser_profile_id']
  if (new Set(header).size !== header.length || required.some(key => !header.includes(key))) throw new Error('CSV 列名缺失或重复，请使用导入模板')
  const nonempty = rows.filter(fields => fields.some(value => value.trim()))
  if (!nonempty.length || nonempty.length > 100) throw new Error('一次导入需要 1–100 条账号')
  return nonempty.map((fields, index) => {
    if (fields.length !== header.length) throw new Error('CSV 第 ' + (index + 2) + ' 条记录的列数不一致')
    const data = Object.fromEntries(header.map((key, col) => [key, fields[col].trim()]))
    if (required.some(key => !data[key])) throw new Error('CSV 第 ' + (index + 2) + ' 条记录缺少必填数据')
    if (!['adspower', 'chrome', 'edge'].includes(data.browser_kind)) throw new Error('浏览器类型必须为 adspower、chrome 或 edge')
    if (data.account_type && !['personal', 'workspace', 'unknown'].includes(data.account_type)) throw new Error('账号类型必须为 personal、workspace 或 unknown')
    if (data.proxy_id && !/^[1-9]\d*$/.test(data.proxy_id)) throw new Error('代理 ID 必须为正整数')
    if (data.weekly_enabled && !['0', '1', 'false', 'true'].includes(data.weekly_enabled.toLowerCase())) throw new Error('每周核验必须为 true、false、1 或 0')
    return {
      code: data.code, name: data.name, email: data.email, browser_kind: data.browser_kind as BrowserKind,
      browser_profile_id: data.browser_profile_id, account_type: (data.account_type || 'unknown') as AccountType,
      group_name: data.group_name || '', notes: data.notes || '', proxy_id: data.proxy_id ? Number(data.proxy_id) : null,
      weekly_enabled: ['true', '1'].includes(data.weekly_enabled?.toLowerCase()),
    }
  })
}
