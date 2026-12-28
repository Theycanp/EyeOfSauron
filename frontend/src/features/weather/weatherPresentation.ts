import type { WeatherHour } from '../../shared/types'

export function localClock(timestamp: number | null | undefined, timezone: string): string {
  if (timestamp == null) return '—'
  return new Intl.DateTimeFormat('zh-CN', { timeZone: timezone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(timestamp * 1000)
}

export function localDate(timestamp: number, timezone: string): string {
  return new Intl.DateTimeFormat('en-CA', { timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(timestamp * 1000)
}

export function localWeekday(timestamp: number, timezone: string): string {
  return new Intl.DateTimeFormat('zh-CN', { timeZone: timezone, weekday: 'short' }).format(timestamp * 1000)
}

export function dayLabel(date: string, today: string, weekday: string): string {
  const offset = Math.round((Date.parse(`${date}T00:00Z`) - Date.parse(`${today}T00:00Z`)) / 86_400_000)
  return ['今天', '明天', '后天'][offset] ?? weekday
}

export function precipitationKind(hour: WeatherHour): 'rain' | 'snow' | 'sleet' | 'none' {
  if ((hour.precipitation ?? 0) <= 0 && (hour.weather_code ?? 0) < 51) return 'none'
  return hour.phase ?? 'rain'
}

/** Whole degrees, never "-0". */
export function wholeDegrees(value: number): string {
  return String(Math.round(value) + 0)
}
