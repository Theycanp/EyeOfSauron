import { describe, expect, it } from 'vitest'
import { dateHeading, dayHeading, relativeTime, shortTime } from './time'

const at = (text: string) => new Date(text).getTime() / 1000
const now = new Date('2026-12-28T09:30:00').getTime()

describe('times as the owner reads them', () => {
  it('is as short as it can be and still be clear', () => {
    expect(shortTime(at('2026-12-28T00:05:00'), now)).toBe('00:05')
    expect(shortTime(at('2026-12-27T21:43:00'), now)).toBe('昨天 21:43')
    expect(shortTime(at('2026-12-29T07:00:00'), now)).toBe('明天 07:00')
    expect(shortTime(at('2026-12-25T08:00:00'), now)).toBe('12月25日 08:00')
    expect(shortTime(at('2025-12-28T08:00:00'), now)).toBe('2025年12月28日 08:00')
    expect(shortTime(null, now)).toBe('还没有')
  })

  it('names days and calendar dates', () => {
    expect(dayHeading(at('2026-12-28T01:00:00'), now)).toBe('今天')
    expect(dayHeading(at('2026-12-25T01:00:00'), now)).toBe('12月25日 周五')
    expect(dateHeading('2026-12-27', now)).toBe('昨天 12月27日 周日')
    expect(dateHeading('2026-12-25', now)).toBe('12月25日 周五')
    expect(dateHeading('not a date', now)).toBe('not a date')
  })

  it('counts from the given moment', () => {
    expect(relativeTime(1000, 1000 + 7 * 3600)).toBe('7 小时前')
    expect(relativeTime(1000 + 20 * 60, 1000)).toBe('20 分钟后')
  })
})
