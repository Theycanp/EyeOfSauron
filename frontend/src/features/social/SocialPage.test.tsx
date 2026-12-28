import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SocialSnapshot } from '../../shared/types'
import { renderPage } from '../../testing/renderPage'
import { lastVisit, rememberVisit } from './lastVisit'
import { SocialPage } from './SocialPage'

const topic = (topic_id: number, changes: Partial<SocialSnapshot['topics'][number]>): SocialSnapshot['topics'][number] => ({
  topic_id, title: '湖北一超市用猪肉冒充卤牛腱', reason: '触及食品诚信', category: '食品药品', value: 4, region: 'CN', heat: 61.4, url: 'https://x.test/1',
  boards: [{ name: '知乎热榜', rank: 8 }, { name: '澎湃热榜', rank: 12 }], first_seen_at: 1_800_000_000, last_seen_at: 1_800_003_600, original: '原题', detail: '当地已立案。', reviewed: true, listed_at: 1_800_000_600, news: null, ...changes,
})
const snapshot: SocialSnapshot = {
  window_hours: 24, server_time: 1_800_010_000, totals: { accepted: 2, rejected: 90, merged: 3, new: 40 },
  topics: [topic(1, {}), topic(2, { title: '两名被调换的新生儿起诉医院', category: '医疗健康', region: 'INTL', value: 3, reviewed: false, boards: [{ name: '纽约时报最多阅读', rank: 6 }], url: '' })],
}

describe('SocialPage', () => {
  beforeEach(() => { localStorage.clear(); window.history.replaceState(null, '', '/#/social') })

  it('shows home and abroad in one list and says where a topic was seen', async () => {
    renderPage(<SocialPage />, { social: vi.fn().mockResolvedValue(snapshot) })
    const [home, abroad] = within(await screen.findByRole('list', { name: '社会热点' })).getAllByRole('listitem')
    expect(home).toHaveTextContent('湖北一超市用猪肉冒充卤牛腱')
    expect(home).toHaveTextContent('知乎热榜 第 8 · 澎湃热榜 第 12')
    expect(home).toHaveTextContent('反映一类问题')
    expect(home).not.toHaveTextContent('国外')
    expect(abroad).toHaveTextContent('国外')
    expect(abroad).toHaveTextContent('未经 AI 筛选')
    expect(within(abroad!).queryByRole('link')).toBeNull()
    expect(screen.getByText(/看过 95 个上榜话题，收录 2 个/)).toBeInTheDocument()
  })

  it('narrows to one side and keeps that for another window', async () => {
    const social = vi.fn().mockResolvedValue(snapshot)
    renderPage(<SocialPage />, { social })
    await screen.findByText('湖北一超市用猪肉冒充卤牛腱')
    await userEvent.click(screen.getByRole('button', { name: '国外' }))
    expect(screen.queryByText('湖北一超市用猪肉冒充卤牛腱')).toBeNull()
    expect(screen.getByText('共 1 条，重要的在前')).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByRole('combobox', { name: '时间范围' }), '三天')
    await waitFor(() => expect(social).toHaveBeenLastCalledWith(72))
    expect(window.location.hash).toBe('#/social?hours=72&place=abroad')
    expect(screen.getByRole('button', { name: '国外' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('shows thirty at first and more when asked', async () => {
    const topics = Array.from({ length: 70 }, (_, index) => topic(index + 1, { title: `话题 ${index + 1}` }))
    renderPage(<SocialPage />, { social: vi.fn().mockResolvedValue({ ...snapshot, topics }) })
    const rows = () => within(screen.getByRole('list', { name: '社会热点' })).getAllByRole('listitem')
    await userEvent.click(await screen.findByRole('button', { name: '再看 30 条' }))
    expect(rows()).toHaveLength(60)
    await userEvent.click(screen.getByRole('button', { name: '再看 10 条' }))
    expect(rows()).toHaveLength(70)
    expect(screen.queryByRole('button', { name: /再看/ })).toBeNull()
  })

  it('leads from the talk to the reporting where both have the same matter', async () => {
    renderPage(<SocialPage />, { social: vi.fn().mockResolvedValue({ ...snapshot, topics: [topic(1, { news: { event_key: 'crash', publishers: 4 } }), topic(2, {})] }) })
    const links = await screen.findAllByRole('link', { name: '看报道4 家媒体' })
    expect(links).toHaveLength(1)
    expect(links[0]).toHaveAttribute('href', '/news/crash')
  })

  it('marks what came since the last visit and can show only that', async () => {
    const seconds = Date.now() / 1000
    localStorage.setItem('eosSocialVisit', JSON.stringify({ at: seconds - 7200, before: null }))
    const social = vi.fn().mockResolvedValue({ ...snapshot, server_time: seconds, topics: [topic(1, { listed_at: seconds - 9000 }), topic(2, { title: '新来的话题', listed_at: seconds - 600 })] })
    renderPage(<SocialPage />, { social })
    await userEvent.click(await screen.findByRole('button', { name: '上次看后新增 1 条' }))
    const rows = within(screen.getByRole('list', { name: '社会热点' })).getAllByRole('listitem')
    expect(rows).toHaveLength(1)
    expect(rows[0]).toHaveTextContent('新增：新来的话题')
    await userEvent.click(screen.getByRole('button', { name: '上次看后新增 1 条' }))
    expect(within(screen.getByRole('list', { name: '社会热点' })).getAllByRole('listitem')).toHaveLength(2)
  })

  it('counts a quick return as the same visit and marks nothing on the first', () => {
    expect(lastVisit(1000)).toBeNull()
    rememberVisit(1000, null)
    expect(lastVisit(1300)).toBeNull()
    expect(lastVisit(5000)).toBe(1000)
    rememberVisit(5000, 1000)
    expect(lastVisit(5100)).toBe(1000)
    localStorage.setItem('eosSocialVisit', 'broken')
    expect(lastVisit(9000)).toBeNull()
  })

  it('filters by category and reloads for another window', async () => {
    const social = vi.fn().mockResolvedValue(snapshot)
    renderPage(<SocialPage />, { social })
    await userEvent.selectOptions(await screen.findByLabelText('类别'), '医疗健康')
    expect(screen.queryByText('湖北一超市用猪肉冒充卤牛腱')).toBeNull()
    await userEvent.selectOptions(screen.getByRole('combobox', { name: '时间范围' }), '一周')
    await waitFor(() => expect(social).toHaveBeenLastCalledWith(168))
  })

  it('never shows the topics of another window than the chosen one', async () => {
    let answerWeek: (value: SocialSnapshot) => void = () => undefined
    const social = vi.fn((hours: number) => hours === 168 ? new Promise<SocialSnapshot>((resolve) => { answerWeek = resolve }) : Promise.resolve(snapshot))
    renderPage(<SocialPage />, { social })
    await screen.findByText('湖北一超市用猪肉冒充卤牛腱')
    await userEvent.selectOptions(screen.getByRole('combobox', { name: '时间范围' }), '一周')
    await userEvent.selectOptions(screen.getByRole('combobox', { name: '时间范围' }), '今天')
    await act(async () => { answerWeek({ ...snapshot, topics: [topic(3, { title: '上周的话题' })] }); await Promise.resolve() })
    expect(screen.queryByText('上周的话题')).not.toBeInTheDocument()
    expect(screen.getByText('湖北一超市用猪肉冒充卤牛腱')).toBeInTheDocument()
  })

  it('explains an empty window', async () => {
    renderPage(<SocialPage />, { social: vi.fn().mockResolvedValue({ ...snapshot, topics: [], totals: {} }) })
    expect(await screen.findByText('这段时间没有收录社会热点')).toBeInTheDocument()
  })
})
