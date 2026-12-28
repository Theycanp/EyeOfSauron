import type { DigestDates, DigestKind } from '../../shared/types'
import { dateHeading } from '../../shared/time'

export const kinds: Array<[DigestKind, string]> = [['daily', '日报'], ['weekly', '周报'], ['monthly', '月报'], ['yearly', '年报']]

/** What an issue is known by: its kind and the last day it covers. */
export interface Issue { kind: DigestKind; date: string }

export const issueKey = ({ kind, date }: Issue): string => `${kind}:${date}`

export function parseIssue(key: string): Issue | null {
  const [, kind, date] = /^([a-z]+):(\d{4}-\d{2}-\d{2})$/.exec(key) || []
  return kind && date && kinds.some(([id]) => id === kind) ? { kind: kind as DigestKind, date } : null
}

const DAY = 86_400_000
const utc = (date: string) => new Date(`${date}T00:00:00Z`)
const text = (moment: number) => new Date(moment).toISOString().slice(0, 10)
const monthDay = (date: string) => `${Number(date.slice(5, 7))}月${Number(date.slice(8))}日`

/** "12月27日 周日", "12月21日 – 12月27日", "2026年12月", "2026年". */
export function issueName({ kind, date }: Issue, now = Date.now()): string {
  if (kind === 'yearly') return `${date.slice(0, 4)}年`
  if (kind === 'monthly') return `${date.slice(0, 4)}年${Number(date.slice(5, 7))}月`
  if (kind === 'weekly') return `${monthDay(text(utc(date).getTime() - 6 * DAY))} – ${monthDay(date)}`
  return dateHeading(date, now)
}

/** The issues before and after this one; days without one are skipped. */
export function neighbours(dates: DigestDates, { kind, date }: Issue): { earlier: Issue | null; later: Issue | null } {
  const all = dates[kind] || [] // newest first
  const earlier = all.find((other) => other < date)
  const later = all.filter((other) => other > date).at(-1)
  return { earlier: earlier ? { kind, date: earlier } : null, later: later ? { kind, date: later } : null }
}

/** The weeks of a month from Monday to Sunday, with the days of the months around it. */
export function monthWeeks(month: string): string[][] {
  const first = utc(`${month}-01`)
  const start = first.getTime() - ((first.getUTCDay() + 6) % 7) * DAY
  const weeks: string[][] = []
  for (let week = start; week <= start || text(week).slice(0, 7) === month; week += 7 * DAY) weeks.push(Array.from({ length: 7 }, (_, day) => text(week + day * DAY)))
  return weeks
}

/** What one page of the picker shows, as the part of a date it shares: a month of days or weeks, a year of months, all years. */
export function pageOf(kind: DigestKind, date: string): string {
  return kind === 'yearly' ? '' : kind === 'monthly' ? date.slice(0, 4) : date.slice(0, 7)
}

/** Every page with an issue, newest first. A week belongs to the month it ends in. */
export function pagesOf(kind: DigestKind, dates: DigestDates): string[] {
  return [...new Set((dates[kind] || []).map((date) => pageOf(kind, date)))]
}

export function pageName(page: string): string {
  const [year, month] = page.split('-')
  return month ? `${year}年${Number(month)}月` : `${year}年`
}
