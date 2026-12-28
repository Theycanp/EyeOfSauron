import type { Reminder } from './types'

export const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai'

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
