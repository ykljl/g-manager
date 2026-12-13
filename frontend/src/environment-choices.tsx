import { useId, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { ChevronDown, X } from 'lucide-react'

type Choice = { value: string; label: string; search?: string }

const commonZones: Record<string, string> = {
  UTC: '协调世界时', 'Asia/Shanghai': '中国大陆 · 北京 / 上海', 'Asia/Hong_Kong': '中国香港',
  'Asia/Macau': '中国澳门', 'Asia/Taipei': '中国台湾 · 台北', 'Asia/Tokyo': '日本 · 东京',
  'Asia/Seoul': '韩国 · 首尔', 'Asia/Singapore': '新加坡', 'Asia/Bangkok': '泰国 · 曼谷',
  'Asia/Ho_Chi_Minh': '越南 · 胡志明市', 'Asia/Kuala_Lumpur': '马来西亚 · 吉隆坡',
  'Asia/Jakarta': '印尼 · 雅加达', 'Asia/Manila': '菲律宾 · 马尼拉', 'Asia/Dubai': '阿联酋 · 迪拜',
  'Asia/Kolkata': '印度 · 加尔各答', 'Australia/Sydney': '澳大利亚 · 悉尼', 'Pacific/Auckland': '新西兰 · 奥克兰',
  'America/New_York': '美国 · 纽约', 'America/Los_Angeles': '美国 · 洛杉矶', 'America/Chicago': '美国 · 芝加哥',
  'America/Denver': '美国 · 丹佛', 'America/Toronto': '加拿大 · 多伦多', 'America/Vancouver': '加拿大 · 温哥华',
  'Europe/London': '英国 · 伦敦', 'Europe/Paris': '法国 · 巴黎', 'Europe/Berlin': '德国 · 柏林',
  'Europe/Amsterdam': '荷兰 · 阿姆斯特丹', 'Europe/Madrid': '西班牙 · 马德里', 'Europe/Moscow': '俄罗斯 · 莫斯科',
}
const defaultChoice = { value: '', label: '使用系统设置' }
const followChoice = { value: 'exit-ip', label: '跟随出口 IP（默认）', search: '自动 根据 IP 地址' }
const isAutomatic = (value: string) => value === '' || value === followChoice.value
const allZones = typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : []
export const timezoneChoices: Choice[] = [followChoice, defaultChoice, ...[...new Set([...Object.keys(commonZones), ...allZones])].map(value => ({
  value, label: commonZones[value] || value.replaceAll('_', ' '), search: value.replaceAll('_', ' '),
}))]

const languageTags = [
  'zh-CN', 'zh-TW', 'zh-HK', 'zh-SG', 'zh', 'en-US', 'en-GB', 'en-CA', 'en-AU', 'en-NZ', 'en-IN', 'en',
  'ja-JP', 'ja', 'ko-KR', 'ko', 'fr-FR', 'fr-CA', 'fr', 'de-DE', 'de-AT', 'de-CH', 'de',
  'es-ES', 'es-MX', 'es-419', 'es-US', 'es', 'pt-BR', 'pt-PT', 'pt', 'it-IT', 'it', 'nl-NL', 'nl-BE', 'nl',
  'ru-RU', 'ru', 'ar-SA', 'ar-AE', 'ar', 'hi-IN', 'hi', 'bn-BD', 'bn', 'th-TH', 'th', 'vi-VN', 'vi',
  'id-ID', 'id', 'ms-MY', 'ms', 'fil-PH', 'fil', 'uk-UA', 'uk', 'pl-PL', 'pl', 'tr-TR', 'tr',
  'cs-CZ', 'cs', 'da-DK', 'da', 'el-GR', 'el', 'fi-FI', 'fi', 'he-IL', 'he', 'hr-HR', 'hr',
  'hu-HU', 'hu', 'nb-NO', 'nb', 'ro-RO', 'ro', 'sk-SK', 'sk', 'sv-SE', 'sv', 'sw-KE', 'sw',
  'fa-IR', 'fa', 'ur-PK', 'ur', 'ta-IN', 'ta', 'te-IN', 'te', 'mr-IN', 'mr', 'gu-IN', 'gu',
  'kn-IN', 'kn', 'ml-IN', 'ml', 'am-ET', 'am', 'bg-BG', 'bg', 'ca-ES', 'ca', 'et-EE', 'et',
  'lt-LT', 'lt', 'lv-LV', 'lv', 'sr-RS', 'sr', 'sl-SI', 'sl', 'af-ZA', 'af', 'km-KH', 'km', 'lo-LA', 'lo', 'my-MM', 'my',
]
const languageNames = new Intl.DisplayNames(['zh-CN'], { type: 'language', languageDisplay: 'dialect' })
const englishNames = new Intl.DisplayNames(['en'], { type: 'language', languageDisplay: 'dialect' })
export const languageChoices: Choice[] = [followChoice, defaultChoice, ...languageTags.map(value => ({
  value, label: languageNames.of(value) ?? value, search: englishNames.of(value),
}))]

export function languageLabel(value: string) {
  try { return languageNames.of(value) ?? value } catch { return value }
}

export function SearchChoice({ name, label, choices, initial = followChoice.value, multiple = false, preview }: {
  name: string; label: string; choices: Choice[]; initial?: string; multiple?: boolean; preview?: string
}) {
  // 实际值由列表选项确定，搜索框只用于筛选。旧版保存的值可保留或移除。
  const id = useId()
  const [values, setValues] = useState(() => initial.split(',').map(value => value.trim()))
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)
  const [highlighted, setHighlighted] = useState(-1)
  const title = (value: string) => choices.find(item => item.value === value)?.label ?? value
  const automatic = isAutomatic(values[0] ?? '')
  const tags = automatic ? [] : values
  const keyword = query.trim().toLocaleLowerCase()
  const matches = choices.filter(item => (!multiple || isAutomatic(item.value) || !tags.includes(item.value)) &&
    (!keyword || [item.label, item.value, item.search].some(value => value?.toLocaleLowerCase().includes(keyword))))
  const clear = () => { setOpen(false); setQuery(''); setHighlighted(-1) }
  function choose(value: string) {
    const next = multiple && !isAutomatic(value) ? [...tags, value] : [value]
    if (next.length <= 8 && next.join(',').length <= (multiple ? 180 : 80)) setValues(next)
    clear()
  }
  function key(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'Escape' && open) {
      event.preventDefault(); event.stopPropagation(); clear()
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault(); setOpen(true)
      if (!matches.length) return
      const index = event.key === 'ArrowDown' ? Math.min(highlighted + 1, matches.length - 1) : Math.max(highlighted - 1, 0)
      setHighlighted(index)
      document.getElementById(id + '-choice-' + index)?.scrollIntoView({ block: 'nearest' })
    } else if (event.key === 'Enter' && open) {
      event.preventDefault()
      const match = matches[Math.max(highlighted, 0)]
      if (match) choose(match.value)
    }
  }
  return <div className={'search-choice' + (multiple ? ' span-two' : '')}>
    <label htmlFor={id}>{label}</label>
    <input type="hidden" name={name} value={values.join(',')} />
    {multiple && tags.length > 0 && <div className="search-choice-tags">{tags.map(value =>
      <button type="button" key={value} aria-label={'移除 ' + title(value)} onClick={() => setValues(tags.length === 1 ? [''] : tags.filter(item => item !== value))}>
        {title(value)} <span>{value}</span><X size={13} aria-hidden />
      </button>)}</div>}
    <div className="search-choice-control">
      <input id={id} role="combobox" aria-autocomplete="list" aria-expanded={open} aria-controls={id + '-options'}
        aria-activedescendant={open && highlighted >= 0 ? id + '-choice-' + highlighted : undefined} autoComplete="off"
        placeholder={multiple ? '搜索并添加语言（从左到右为优先顺序）' : '搜索或选择'} value={open ? query : automatic || !multiple ? title(values[0] ?? '') : ''}
        onFocus={() => setOpen(true)} onClick={() => setOpen(true)}
        onChange={event => { setOpen(true); setQuery(event.target.value); setHighlighted(-1) }}
        onBlur={clear} onKeyDown={key} />
      <ChevronDown size={17} aria-hidden />
      {open && <ul id={id + '-options'} role="listbox" aria-label={label}>
        {matches.map((match, index) => <li key={match.value} id={id + '-choice-' + index} role="option"
          aria-selected={index === highlighted || values.includes(match.value)}
          onMouseDown={event => event.preventDefault()} onClick={() => choose(match.value)}>
          <span>{match.label}</span>{!isAutomatic(match.value) && match.value !== match.label && <small>{match.value}</small>}
        </li>)}
        {matches.length === 0 && <li role="presentation">没有匹配选项</li>}
      </ul>}
    </div>
    {values[0] === followChoice.value && preview && <small className="muted">本次测试识别为 {preview.split(',').map(title).join('、')}</small>}
    {multiple && values.length >= 8 && <small className="muted">已添加 8 种语言</small>}
  </div>
}
