import { screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { TodayResponse } from '../../shared/types'
import { today } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { TodayPage } from './TodayPage'

const now = Math.floor(Date.now() / 1000)
const show = (data: TodayResponse) => renderPage(<TodayPage />, { today: vi.fn().mockResolvedValue(data) })
const section = (name: string) => screen.findByRole('region', { name })

describe('TodayPage', () => {
  it('says what was pushed, what else matters and leads to each of them', async () => {
    show(today(now))
    const pushes = within(await section('推送给你的'))
    expect(pushes.getByRole('link', { name: /中美同意将贸易休战延长六个月.*为关税谈判争取时间/ })).toHaveAttribute('href', '/events/1201')
    const others = await section('其他重要的事')
    expect(within(others).getByRole('link', { name: /日本央行把利率提高到 1.25%.*日元走强.*4 家媒体/ })).toHaveAttribute('href', '/news/boj')
    // What was pushed is not listed a second time.
    expect(others).not.toHaveTextContent('中美同意')
    expect(within(await section('天气')).getByRole('link')).toHaveAttribute('href', '/#/weather')
    expect(await section('天气')).toHaveTextContent('大风蓝色预警')
    expect(within(await section('日报')).getByRole('link', { name: /利雅得遭导弹袭击/ })).toHaveAttribute('href', '/digests/daily%3A2026-12-27')
    expect(within(await section('社会热点')).getAllByRole('listitem')).toHaveLength(3)
    expect(within(await section('提醒')).getByRole('link', { name: '新建提醒' })).toHaveAttribute('href', '/#/reminders?new=1')
  })

  it('shows the prices in their groups and marks an unusual move', async () => {
    show(today(now))
    const markets = within(await section('行情'))
    expect(markets.getAllByRole('heading', { level: 3 }).map((heading) => heading.textContent)).toEqual(['股指', '巨头', '国债收益率', '汇率与商品', '情绪'])
    const items = within(markets.getByRole('list', { name: '国债收益率' })).getAllByRole('listitem')
    expect(items).toHaveLength(8)
    expect(items[3]).toHaveTextContent('10年期日债2.81% +10 基点')
    expect(items[3]).toHaveClass('unusual')
    expect(items[0]).not.toHaveClass('unusual')
  })

  it('says what comes next, and nothing when there is nothing', async () => {
    const { unmount } = show(today(now))
    const lines = within(await section('接下来')).getAllByRole('listitem')
    expect(lines[0]).toHaveTextContent('21:30 美国 CPI：同比预期 3.4%，前值 3.6%')
    expect(lines).toHaveLength(3)
    unmount()
    show(today(now, { agenda: [] }))
    await section('行情')
    expect(screen.queryByRole('region', { name: '接下来' })).not.toBeInTheDocument()
  })

  it('mentions the system only when something needs a hand', async () => {
    const { unmount } = show(today(now))
    await section('推送给你的')
    expect(screen.queryByRole('list', { name: '需要处理' })).not.toBeInTheDocument()
    unmount()
    show(today(now, { problems: [{ kind: 'source', text: '《经济学人》财经已经 7 小时取不到了', href: '/#/sources?source=economist_finance' }, { kind: 'x', text: '别处', href: 'https://example.com' }] }))
    const problems = within(await screen.findByRole('list', { name: '需要处理' })).getAllByRole('link')
    expect(problems[0]).toHaveAttribute('href', '/#/sources?source=economist_finance')
    expect(problems[1]).toHaveAttribute('href', '/#/maintenance')
  })

  it('reads well on a day when nothing happened', async () => {
    show(today(now, { weather: null, pushes: [], events: [], social: [], digest: null, markets: [], agenda: [], reminders: [] }))
    expect(await screen.findByText('过去 24 小时没有需要打断你的事。')).toBeVisible()
    expect(screen.getByText('今天还没有其他重要的事。')).toBeVisible()
    expect(screen.queryByRole('region', { name: '日报' })).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '行情' })).not.toBeInTheDocument()
  })
})
