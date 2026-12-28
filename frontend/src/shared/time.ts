const DAY = 86_400_000
const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']

function clock(date: Date): string {
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

function daysFromToday(date: Date, now: Date): number {
  return Math.round((Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) - Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())) / DAY)
}

function dayName(date: Date, now: Date): string {
  const near = ({ '-1': '昨天', 0: '今天', 1: '明天' } as Record<string, string>)[daysFromToday(date, now)]
  return near || `${date.getFullYear() === now.getFullYear() ? '' : `${date.getFullYear()}年`}${date.getMonth() + 1}月${date.getDate()}日`
}

/** "23:18", "昨天 21:43", "12月25日 08:00": as short as it can be and still be clear. */
export function shortTime(epoch: number | null | undefined, now = Date.now()): string {
  if (!epoch) return '还没有'
  const date = new Date(epoch * 1000)
  const today = new Date(now)
  return daysFromToday(date, today) === 0 ? clock(date) : `${dayName(date, today)} ${clock(date)}`
}

/** Heading above everything from one day: "今天", "12月25日 周五". */
export function dayHeading(epoch: number, now = Date.now()): string {
  const date = new Date(epoch * 1000)
  const name = dayName(date, new Date(now))
  return name.endsWith('日') ? `${name} ${WEEKDAYS[date.getDay()]}` : name
}

/** A calendar date such as 2026-12-27: "12月27日 周日", with "昨天" in front while that is true. */
export function dateHeading(date: string, now = Date.now()): string {
  const [year, month, day] = date.split('-').map(Number)
  if (!year || !month || !day) return date
  const noon = new Date(year, month - 1, day, 12)
  const near = dayName(noon, new Date(now))
  const full = `${near.endsWith('日') ? near : `${month}月${day}日`} ${WEEKDAYS[noon.getDay()]}`
  return near.endsWith('日') ? full : `${near} ${full}`
}

export function relativeTime(epoch?: number | null, now = Date.now() / 1000): string {
  if (!epoch) return '还没有'
  const seconds = Math.round(epoch - now)
  const absolute = Math.abs(seconds)
  const side = seconds > 0 ? '后' : '前'
  if (absolute < 60) return seconds > 0 ? '马上' : '刚刚'
  if (absolute < 3600) return `${Math.round(absolute / 60)} 分钟${side}`
  if (absolute < 86400) return `${Math.round(absolute / 3600)} 小时${side}`
  return `${Math.round(absolute / 86400)} 天${side}`
}
