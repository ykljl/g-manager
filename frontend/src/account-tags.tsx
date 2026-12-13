import { X } from 'lucide-react'

export function normalizeTags(values: string[]) {
  const used = new Set<string>()
  return values.flatMap(value => value.split(/[,，、;；\n]/)).map(value => value.trim()).filter(value => {
    const key = value.toLocaleLowerCase()
    if (!key || used.has(key)) return false
    used.add(key)
    return true
  })
}

export function AccountTags({ tags, onRemove }: { tags?: string[]; onRemove?: (tag: string) => void }) {
  if (!tags?.length) return null
  return <div className="account-tags" aria-label="账号标签">{tags.map(tag =>
    onRemove ? <button key={tag} type="button" className="account-tag" aria-label={'移除标签 ' + tag}
      onClick={() => onRemove(tag)}>{tag}<X size={13} aria-hidden /></button>
    : <span className="account-tag" key={tag}>{tag}</span>)}</div>
}
