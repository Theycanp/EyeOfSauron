import type { Reminder, ReminderPreview } from '../../shared/types'
import { browserZone } from '../../shared/utils'

export type ReminderFilter = 'active' | 'paused' | 'completed'

export interface ReminderDraft {
  id: string
  /** When and what in one line, the way one would say it. */
  text: string
  /** More to read when it rings; empty for most. */
  message: string
  timezone: string
  priority: number
  enabled: boolean
  ackEnabled: boolean
  repeatIntervalSeconds: number
  repeatMaxAttempts: number
}

/** The title every reminder of the former form had. */
const NAMELESS = '定时提醒'

export function emptyReminderDraft(): ReminderDraft {
  return { id: '', text: '', message: '', timezone: browserZone, priority: 3, enabled: true, ackEnabled: false, repeatIntervalSeconds: 300, repeatMaxAttempts: 3 }
}

export function reminderName({ title, message }: Pick<Reminder, 'title' | 'message'>): string {
  return title === NAMELESS ? message.trim().split('\n')[0] || title : title
}

/** The text of a reminder where it says more than its name and its time. */
export function reminderText(item: Pick<Reminder, 'title' | 'message' | 'schedule'>): string {
  return [reminderName(item), item.schedule].includes(item.message.trim()) ? '' : item.message
}

/** The line that would make this reminder again. A moment is written with its date, without the weekday. */
export function reminderLine(item: Reminder): string {
  const when = item.schedule_kind === 'once' ? item.schedule.replace(/ 周[一二三四五六日]/, '') : item.schedule
  return `${when} ${reminderName(item)}`
}

export function reminderDraft(item: Reminder): ReminderDraft {
  return {
    id: item.id, text: reminderLine(item), message: reminderText(item), timezone: item.timezone || browserZone, priority: Number(item.priority),
    // A reminder that is over gets a new time in order to ring again.
    enabled: item.enabled || Boolean(item.completed_at),
    ackEnabled: Boolean(item.ack_enabled), repeatIntervalSeconds: Number(item.repeat_interval_seconds ?? 300), repeatMaxAttempts: Number(item.repeat_max_attempts || 0),
  }
}

export function reminderPayload(draft: ReminderDraft, { title, rule }: Pick<ReminderPreview, 'title' | 'rule'>): Record<string, unknown> {
  return {
    ...(draft.id ? { id: draft.id } : {}), title, rule,
    // Left out, the server writes the time there, which is what the phone shows under the title.
    ...(draft.message.trim() ? { message: draft.message.trim() } : {}),
    timezone: draft.timezone.trim(), enabled: draft.enabled, priority: draft.priority, tags: ['alarm_clock'],
    ack_enabled: draft.ackEnabled, repeat_interval_seconds: draft.ackEnabled ? Math.round(draft.repeatIntervalSeconds) : null, repeat_max_attempts: draft.ackEnabled ? Math.round(draft.repeatMaxAttempts) : 0,
  }
}
