import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { eventDetail, newsEvents } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { EventPage } from './EventPage'
import { NewsPage } from './NewsPage'

const now = Math.floor(Date.now() / 1000)
beforeEach(() => window.history.replaceState(null, '', '/news'))

describe('NewsPage', () => {
  it('starts with the most important events of the day, in Chinese where there is a headline', async () => {
    const load = vi.fn().mockResolvedValue({ events: newsEvents(now) })
    renderPage(<NewsPage />, { newsEvents: load })
    const rows = within(await screen.findByRole('list', { name: '新闻' })).getAllByRole('link')
    expect(load).toHaveBeenCalledWith({ hours: 28, sort: 'importance', cursor: null })
    expect(rows[0]).toHaveTextContent('中美同意将贸易休战延长六个月')
    expect(rows[0]).toHaveTextContent('推送过')
    expect(rows[0]).toHaveAttribute('href', '/news/truce')
    expect(rows.at(-1)).toHaveTextContent('Lawmakers Approve a Sweeping Overhaul')
  })

  it('takes its filters from the address and writes them there', async () => {
    window.history.replaceState(null, '', '/daily-events?hours=72&sort=newest')
    const load = vi.fn().mockResolvedValue({ events: [] })
    renderPage(<NewsPage />, { newsEvents: load })
    await waitFor(() => expect(load).toHaveBeenLastCalledWith({ hours: 72, sort: 'newest', cursor: null }))
    expect(await screen.findByText('这段时间没有新闻')).toBeVisible()
    await userEvent.click(screen.getByText('过去三天，最新的在前'))
    await userEvent.click(screen.getByRole('button', { name: '一周' }))
    await waitFor(() => expect(load).toHaveBeenLastCalledWith({ hours: 168, sort: 'newest', cursor: null }))
    expect(window.location.search).toBe('?hours=168&sort=newest')
    act(() => {
      window.history.replaceState(null, '', '/news?hours=48')
      window.dispatchEvent(new PopStateEvent('popstate'))
    })
    await waitFor(() => expect(load).toHaveBeenLastCalledWith({ hours: 48, sort: 'importance', cursor: null }))
  })

  it('reads on by cursor', async () => {
    const [first, second, ...rest] = newsEvents(now)
    const load = vi.fn().mockResolvedValueOnce({ events: [first, second], pagination: { next_cursor: 'cursor-1', has_more: true } }).mockResolvedValueOnce({ events: [second, ...rest], pagination: { next_cursor: null, has_more: false } })
    renderPage(<NewsPage />, { newsEvents: load })
    await userEvent.click(await screen.findByRole('button', { name: '更早的' }))
    await waitFor(() => expect(within(screen.getByRole('list', { name: '新闻' })).getAllByRole('listitem')).toHaveLength(6))
    expect(load).toHaveBeenLastCalledWith({ hours: 28, sort: 'importance', cursor: 'cursor-1' })
  })
})

describe('EventPage', () => {
  it('tells what happened, how sure it is, what is new and where it began', async () => {
    renderPage(<EventPage eventKey="truce" />, { newsEvent: vi.fn().mockResolvedValue(eventDetail(now)) })
    expect(await screen.findByRole('heading', { name: '中美同意将贸易休战延长六个月' })).toBeVisible()
    expect(screen.getByText(/原定的加税在半年内不会生效/)).toBeVisible()
    expect(screen.getByText('已经证实，不是传言')).toBeVisible()
    const steps = within(screen.getByRole('region', { name: '新进展' })).getAllByRole('listitem')
    expect(steps.map((step) => step.querySelector('strong')?.textContent)).toEqual(['双方正式宣布延长六个月', '谈判代表称“接近达成一致”'])
    expect(screen.getByRole('link', { name: /这件事的前情.*中美达成为期九十天的贸易休战/ })).toHaveAttribute('href', '/news/truce-first')
    const reports = within(screen.getByRole('region', { name: '全部报道' })).getAllByRole('link')
    expect(reports).toHaveLength(3)
    expect(reports[0]).toHaveAttribute('href', 'https://example.com/statement')
    expect(reports[0]).toHaveTextContent('官方')
    expect(screen.getByRole('link', { name: /推送过$/ })).toHaveAttribute('href', '/events/1201')
  })

  it.each([['claimed', '目前只有一方说法，还没有得到证实'], ['disputed', '各方说法不一，情况还不清楚']] as const)('puts %s into plain words', async (certainty, words) => {
    const event = eventDetail(now)
    renderPage(<EventPage eventKey="truce" />, { newsEvent: vi.fn().mockResolvedValue({ ...event, brief: { ...event.brief!, certainty } }) })
    expect(await screen.findByText(words)).toBeVisible()
  })

  it('says what people make of an event that is on the hot lists too', async () => {
    renderPage(<EventPage eventKey="truce" />, { newsEvent: vi.fn().mockResolvedValue(eventDetail(now)) })
    const talk = await screen.findByRole('region', { name: '大家在议论' })
    expect(talk).toHaveTextContent('讨论最多的问题')
    expect(talk).toHaveTextContent('百度热搜 第 2 · 头条热榜 第 7')
  })

  it('is still useful before anybody has written about the event', async () => {
    renderPage(<EventPage eventKey="truce" />, { newsEvent: vi.fn().mockResolvedValue(eventDetail(now, { brief: null, pushed: [] })) })
    expect(await screen.findByRole('heading', { name: 'US, China Agree to Six-Month Extension of Trade Truce' })).toBeVisible()
    expect(screen.getByText(/还没有更详细的说明/)).toBeVisible()
    expect(screen.getByText('没有为这件事打断过你。')).toBeVisible()
  })

  it('folds the reports of a long story', async () => {
    const [report] = eventDetail(now).reports
    renderPage(<EventPage eventKey="truce" />, { newsEvent: vi.fn().mockResolvedValue(eventDetail(now, { reports: Array.from({ length: 172 }, () => report!) })) })
    const reports = within(await screen.findByRole('region', { name: '全部报道' }))
    expect(reports.getAllByRole('link')).toHaveLength(8)
    await userEvent.click(reports.getByRole('button', { name: '显示全部 172 篇' }))
    expect(reports.getAllByRole('link')).toHaveLength(172)
  })

  it('remembers the verdict, takes it back and says when it was not saved', async () => {
    const eventFeedback = vi.fn().mockResolvedValue({ saved: true })
    renderPage(<EventPage eventKey="truce" />, { newsEvent: vi.fn().mockResolvedValue(eventDetail(now, { verdict: 'push' })), eventFeedback })
    const yes = await screen.findByRole('button', { name: /^该推：/ })
    const no = screen.getByRole('button', { name: /^不该推：/ })
    expect(yes).toHaveAttribute('aria-pressed', 'true')
    await userEvent.click(no)
    expect(eventFeedback).toHaveBeenLastCalledWith('truce', 'no_push')
    expect(no).toHaveAttribute('aria-pressed', 'true')
    expect(yes).toHaveAttribute('aria-pressed', 'false')
    await userEvent.click(no)
    expect(eventFeedback).toHaveBeenLastCalledWith('truce', null)
    expect(no).toHaveAttribute('aria-pressed', 'false')
    eventFeedback.mockRejectedValue(new Error('网络不通'))
    await userEvent.click(yes)
    expect(await screen.findByRole('alert')).toHaveTextContent('网络不通')
    expect(yes).toHaveAttribute('aria-pressed', 'false')
  })
})
