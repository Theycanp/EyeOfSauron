import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AlertDetailResponse, ContentDocument, Message } from '../../shared/types'
import { messagePage, newsAlert, sourceAlert, weatherAlert, weatherStatus } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { MessagePage } from './MessagePage'
import { MessagesPage } from './MessagesPage'
import { gist, saysTheSame } from './messageModel'

const now = Math.floor(Date.now() / 1000)
beforeEach(() => window.history.replaceState(null, '', '/events'))
const open = (detail: AlertDetailResponse, more: object = {}) => {
  const alert = vi.fn().mockResolvedValue(detail)
  renderPage(<MessagePage id="1201" />, { alert, ...more })
  return alert
}

const report: AlertDetailResponse = {
  alert: { id: 7, title: 'Bloomberg 重大新闻：首相辞职', message: '来源：Bloomberg Markets', priority: 5, status: 'delivered', created_at: now, delivered_at: now, rule_id: 'bloomberg_breaking', notification_category: 'news', source_url: 'https://example.com/a' },
  observation: { id: 42, source_id: 'bloomberg_markets', publisher: 'Bloomberg', published_at: now - 60, fetched_at: now, title: 'Prime Minister Resigns', summary: 'Saved summary.', url: 'https://example.com/a', importance: 5, urgency: 5, relevance: 4, confidence: 0.9, region: 'GLOBAL', topic: 'politics', source_tier: 'secondary', information_type: 'report', handling: 'immediate' },
  incident: null, documents: [], event_key: null, event: null,
}
const document = (level: ContentDocument['level'], body: string): ContentDocument => ({ id: 1, observation_id: 42, level, source_method: 'rss', body, media_type: 'text/plain', canonical_url: '', content_hash: '', rights_policy: '', fetched_at: now, created_at: now })

describe('the page behind a notification', () => {
  it('leads with the headline that was tapped and shows the whole event', async () => {
    const alert = open(newsAlert(now))
    expect(await screen.findByRole('heading', { level: 2, name: '中美同意将贸易休战延长六个月' })).toBeVisible()
    expect(alert).toHaveBeenCalledWith(1201)
    // The message is the reason; it is not told twice, and the page does not link to itself.
    expect(screen.getAllByText(/为关税谈判争取时间/)).toHaveLength(1)
    expect(screen.queryByRole('link', { name: /推送过/ })).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: '新进展' })).toBeVisible()
    expect(screen.getByRole('region', { name: '全部报道' })).toHaveTextContent('Financial Times')
    expect(screen.getByRole('button', { name: /^该推：/ })).toBeVisible()
  })

  it('puts the current forecast under a weather message', async () => {
    open(weatherAlert(now), { weather: vi.fn().mockResolvedValue(weatherStatus('snow', now)) })
    expect(await screen.findByText(/骑车请改坐地铁/)).toBeVisible()
    expect(await screen.findByRole('region', { name: '未来几天' })).toBeVisible()
    expect(screen.getByRole('link', { name: '天气页' })).toHaveAttribute('href', '/#/weather')
  })

  it('says a system message once and leads to the source it is about', async () => {
    const detail = sourceAlert(now)
    open({ ...detail, alert: { ...detail.alert, message: detail.alert.title } })
    expect(await screen.findAllByText('《经济学人》财经取不到了')).toHaveLength(1)
    expect(screen.getByRole('link', { name: '看这个来源的情况' })).toHaveAttribute('href', '/#/sources?source=economist_finance')
  })

  it('leads from a digest or a reminder to what it is about, but never to a foreign address', async () => {
    const plain = { ...sourceAlert(now), incident: null }
    open({ ...plain, alert: { ...plain.alert, rule_id: 'digest.daily', source_url: `${window.location.origin}/digests/daily%3A2026-12-27` } })
    expect(await screen.findByRole('link', { name: '打开这期日报' })).toHaveAttribute('href', '/digests/daily%3A2026-12-27')
  })

  it.each([['attention.morning', 'news', '昨夜要闻：利雅得遭导弹袭击 等 2 条'], ['system.absence', 'system', 'EOS 停了 3 小时，刚恢复'], ['system.channel_recovery', 'system', '通知中断了 2 小时，已恢复'], ['digest.late', 'system', '今天的日报还没有写出来']])('shows title and message of %s and nothing it does not have', async (rule, category, title) => {
    const plain = { ...sourceAlert(now), incident: null }
    open({ ...plain, alert: { ...plain.alert, rule_id: rule, notification_category: category, title, message: '· 第一条\n· 第二条' } })
    expect(await screen.findByRole('heading', { name: title })).toBeVisible()
    expect(screen.getByText(/第一条/)).toBeVisible()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /该推：/ })).not.toBeInTheDocument()
  })

  it('tells a doubt once although both the message and the event carry it', async () => {
    const detail = newsAlert(now)
    open({ ...detail, alert: { ...detail.alert, title: '续报：中美同意将贸易休战延长六个月', message: '新进展：双方互换了文本。\n为关税谈判争取时间，直接影响两国贸易。\n目前只有一方说法，尚未得到证实。\n来源：Reuters' },
      event: { ...detail.event!, brief: { ...detail.event!.brief!, certainty: 'claimed' }, pushed: [{ id: 1100, title: '中美同意将贸易休战延长六个月', at: now - 90000 }, { id: 1150, title: '续报：中美同意将贸易休战延长六个月', at: now - 80000 }, { id: 1160, title: '续报：美方公布清单', at: now - 70000 }] } })
    expect(await screen.findByRole('heading', { name: '续报：中美同意将贸易休战延长六个月' })).toBeVisible()
    expect(screen.getAllByText(/一方说法/)).toHaveLength(1)
    expect(screen.getAllByRole('link', { name: /推送过|续报过/ }).map((link) => link.textContent?.replace(/^.*\d\d:\d\d /, ''))).toEqual(['推送过', '续报过', '续报过：美方公布清单'])
  })

  it('shows the original where no event is known', async () => {
    open({ ...report, documents: [document('excerpt', 'Saved excerpt.')], content_fetch: { status: 'dead', failure_kind: 'http_403', attempts: 1, updated_at: now } })
    const original = within(await screen.findByRole('region', { name: '原文' }))
    expect(original.getByRole('heading', { name: 'Prime Minister Resigns' })).toBeVisible()
    expect(original.getByText('Saved excerpt.')).toBeVisible()
    expect(original.getByText(/原网站不让自动读取全文/)).toBeVisible()
    expect(original.getByRole('link', { name: '查看原文' })).toHaveAttribute('href', 'https://example.com/a')
  })

  it('prefers the full text over the excerpt and unfolds a long one', async () => {
    open({ ...report, documents: [document('excerpt', 'Saved excerpt.'), document('document', `Opening. ${'word '.repeat(200)}The very end.`)] })
    expect(await screen.findByText(/^Opening\./)).toBeVisible()
    expect(screen.queryByText('Saved excerpt.')).not.toBeInTheDocument()
    expect(screen.queryByText(/The very end/)).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '展开全文' }))
    expect(screen.getByText(/The very end/)).toBeVisible()
  })

  it('explains an address that is no message', async () => {
    const alert = vi.fn()
    renderPage(<MessagePage id="abc" />, { alert })
    expect(await screen.findByRole('alert')).toHaveTextContent('这条消息的地址不对')
    expect(alert).not.toHaveBeenCalled()
  })

  it('recognises a reason that has been worded anew', () => {
    expect(saysTheSame('为关税谈判争取时间，直接影响两国贸易和供应链安排。', '为关税谈判争取时间，直接影响两国贸易与供应链预期。')).toBe(true)
    expect(saysTheSame('来源：Bloomberg Markets', '为关税谈判争取时间，直接影响两国贸易。')).toBe(false)
  })

  it('lists what a message says without its sources', () => {
    const of = (message: string) => gist({ title: '标题', message } as Message)
    expect(of('导弹曾闯入领空。\n来源：联合早报、BBC')).toBe('导弹曾闯入领空。')
    expect(of('• 阵风可达 8–9 级\n数据：Open-Meteo (CC BY 4.0) https://open-meteo.com/')).toBe('• 阵风可达 8–9 级')
    expect(of('标题\n来源：BBC')).toBe('')
  })
})

describe('MessagesPage', () => {
  it('lists every kind by day, with the true total and a word on what did not arrive', async () => {
    const messages = vi.fn().mockImplementation(({ before }: { before: number | null }) => Promise.resolve(messagePage(now, before)))
    renderPage(<MessagesPage />, { messages })
    expect(await screen.findByText('共 982 条')).toBeVisible()
    expect(screen.getAllByRole('link')).toHaveLength(20)
    expect(screen.getAllByText('没有送达')).toHaveLength(1)
    await userEvent.click(screen.getByRole('button', { name: '更早的' }))
    await waitFor(() => expect(screen.getAllByRole('link')).toHaveLength(40))
    expect(messages).toHaveBeenLastCalledWith({ category: '', query: '', before: 1182 })
  })

  it('searches after a pause in typing and filters by kind', async () => {
    const messages = vi.fn().mockResolvedValue({ items: [], next_before: null, total: 0 })
    renderPage(<MessagesPage />, { messages })
    await userEvent.type(await screen.findByRole('searchbox', { name: '搜索消息' }), '小雪')
    await waitFor(() => expect(messages).toHaveBeenLastCalledWith({ category: '', query: '小雪', before: null }))
    expect(messages).toHaveBeenCalledTimes(2)
    await userEvent.click(screen.getByRole('button', { name: '天气' }))
    await waitFor(() => expect(messages).toHaveBeenLastCalledWith({ category: 'weather', query: '小雪', before: null }))
    expect(await screen.findByText('没有符合的消息')).toBeVisible()
    expect(window.location.pathname + decodeURIComponent(window.location.search)).toBe('/events?category=weather&q=小雪')
  })
})
