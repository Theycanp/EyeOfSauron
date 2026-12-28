import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { SocialSnapshot } from '../../shared/types'
import { renderPage } from '../../testing/renderPage'
import { SocialPage } from './SocialPage'

const topic = (topic_id: number, changes: Partial<SocialSnapshot['topics'][number]>): SocialSnapshot['topics'][number] => ({
  topic_id, title: '湖北一超市用猪肉冒充卤牛腱', reason: '触及食品诚信', category: '食品药品', value: 4, region: 'CN', heat: 61.4, url: 'https://x.test/1',
  boards: [{ name: '知乎热榜', rank: 8 }, { name: '澎湃热榜', rank: 12 }], first_seen_at: 1_800_000_000, last_seen_at: 1_800_003_600, original: '原题', detail: '当地已立案。', reviewed: true, ...changes,
})
const snapshot: SocialSnapshot = {
  window_hours: 24, server_time: 1_800_010_000, totals: { accepted: 2, rejected: 90, merged: 3, new: 40 },
  topics: [topic(1, {}), topic(2, { title: '两名被调换的新生儿起诉医院', category: '医疗健康', region: 'INTL', value: 3, reviewed: false, boards: [{ name: '纽约时报最多阅读', rank: 6 }], url: '' })],
}

describe('SocialPage', () => {
  beforeEach(() => window.history.replaceState(null, '', '/#/social'))

  it('separates home from abroad and says where a topic was seen', async () => {
    renderPage(<SocialPage />, { social: vi.fn().mockResolvedValue(snapshot) })
    const home = await screen.findByRole('region', { name: '国内' })
    expect(within(home).getByText('湖北一超市用猪肉冒充卤牛腱')).toBeInTheDocument()
    expect(within(home).getByText(/知乎热榜 第 8 · 澎湃热榜 第 12/)).toBeInTheDocument()
    expect(within(home).getByText('反映一类问题')).toBeInTheDocument()
    const abroad = screen.getByRole('region', { name: '国外' })
    expect(within(abroad).getByText('未经 AI 筛选')).toBeInTheDocument()
    expect(within(abroad).queryByRole('link')).toBeNull()
    expect(screen.getByText(/看过 95 个上榜话题，收录 2 个/)).toBeInTheDocument()
  })

  it('filters by category and reloads for another window', async () => {
    const social = vi.fn().mockResolvedValue(snapshot)
    renderPage(<SocialPage />, { social })
    await userEvent.selectOptions(await screen.findByLabelText('类别'), '医疗健康')
    expect(screen.queryByText('湖北一超市用猪肉冒充卤牛腱')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: '一周' }))
    await waitFor(() => expect(social).toHaveBeenLastCalledWith(168))
  })

  it('never shows the topics of another window than the chosen one', async () => {
    let answerWeek: (value: SocialSnapshot) => void = () => undefined
    const social = vi.fn((hours: number) => hours === 168 ? new Promise<SocialSnapshot>((resolve) => { answerWeek = resolve }) : Promise.resolve(snapshot))
    renderPage(<SocialPage />, { social })
    await screen.findByRole('region', { name: '国内' })
    await userEvent.click(screen.getByRole('button', { name: '一周' }))
    await userEvent.click(screen.getByRole('button', { name: '今天' }))
    await act(async () => { answerWeek({ ...snapshot, topics: [topic(3, { title: '上周的话题' })] }); await Promise.resolve() })
    expect(screen.queryByText('上周的话题')).not.toBeInTheDocument()
    expect(screen.getByText('湖北一超市用猪肉冒充卤牛腱')).toBeInTheDocument()
  })

  it('explains an empty window', async () => {
    renderPage(<SocialPage />, { social: vi.fn().mockResolvedValue({ ...snapshot, topics: [], totals: {} }) })
    expect(await screen.findByText('这段时间没有收录社会热点')).toBeInTheDocument()
  })
})
