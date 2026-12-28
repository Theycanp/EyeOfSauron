import type { Message, OutboxStatus } from '../../shared/types'
import { hrefTo, localHref } from '../../shared/routes'

export const categories = [
  ['', '全部'], ['news', '新闻与日报'], ['weather', '天气'], ['reminders', '提醒'], ['system', '系统'],
] as const

export function categoryLabel(category: string): string {
  return categories.find(([value]) => value === category)?.[1] || '其他'
}

/** Only what is out of the ordinary is worth a word; nearly every message has simply arrived. */
export function deliveryNote(status: OutboxStatus): string | null {
  return { delivered: null, pending: '等待发送', sending: '正在发送', dead: '没有送达', cancelled: '没有发送' }[status]
}

/** Whether two texts say the same in other words, by the pairs of characters they share. */
export function saysTheSame(one: string, other: string): boolean {
  const pairs = (text: string) => { const plain = text.replace(/[\p{P}\p{S}\s]/gu, ''); return new Set(Array.from({ length: Math.max(0, plain.length - 1) }, (_, index) => plain.slice(index, index + 2))) }
  const [small, large] = [pairs(one), pairs(other)].sort((a, b) => a.size - b.size) as [Set<string>, Set<string>]
  return small.size > 0 && [...small].filter((pair) => large.has(pair)).length / small.size >= 0.5
}

export function messageHref(message: Message): string {
  return localHref(message.href, hrefTo('messages', message.id))
}
