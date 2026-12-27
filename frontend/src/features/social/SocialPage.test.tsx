import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiError, type AdminApi } from '../../shared/api'
import type { SocialSnapshot } from '../../shared/types'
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
  it('separates home from abroad and says where a topic was seen', async () => {
    render(<SocialPage api={{ social: vi.fn().mockResolvedValue(snapshot) } as unknown as AdminApi} onUnauthorized={vi.fn()} />)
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
    render(<SocialPage api={{ social } as unknown as AdminApi} onUnauthorized={vi.fn()} />)
    await userEvent.selectOptions(await screen.findByLabelText('类别'), '医疗健康')
    expect(screen.queryByText('湖北一超市用猪肉冒充卤牛腱')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: '一周' }))
    await waitFor(() => expect(social).toHaveBeenLastCalledWith(168))
  })

  it('explains an empty window and signs out on 401', async () => {
    const empty = { ...snapshot, topics: [], totals: {} }
    const { rerender } = render(<SocialPage api={{ social: vi.fn().mockResolvedValue(empty) } as unknown as AdminApi} onUnauthorized={vi.fn()} />)
    expect(await screen.findByText('这段时间没有收录社会热点')).toBeInTheDocument()
    const onUnauthorized = vi.fn()
    rerender(<SocialPage key="second" api={{ social: vi.fn().mockRejectedValue(new ApiError('expired', 401)) } as unknown as AdminApi} onUnauthorized={onUnauthorized} />)
    await waitFor(() => expect(onUnauthorized).toHaveBeenCalled())
  })
})
