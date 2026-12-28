import type { Reminder } from './types'

export const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai'

export function dateTimeValue(epoch?: number | null): string {
  const date = new Date((epoch || Math.floor(Date.now() / 1000) + 3600) * 1000)
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function splitWords(value: string): string[] {
  return value.split(/[,，\n]/).map((item) => item.trim()).filter(Boolean)
}

export function escapeRegex(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

export function reminderBucket(item: Reminder): 'active' | 'paused' | 'completed' {
  if (item.completed_at) return 'completed'
  if (!item.enabled) return 'paused'
  return 'active'
}
