import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { digest, digestPage } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { DigestPage } from './DigestReader'
import { DigestsPage } from './DigestsPage'
import { citedSummary, representativeReports } from './digestModel'

const now = Math.floor(Date.now() / 1000)

describe('digests', () => {
  it('lists every digest there is, by date', async () => {
    const digests = vi.fn().mockImplementation((before: string | null) => Promise.resolve(digestPage(before)))
    renderPage(<DigestsPage />, { digests })
    expect(await screen.findByText('共 60 期')).toBeVisible()
    const rows = screen.getAllByRole('link')
    expect(rows[0]).toHaveTextContent(/12月27日 周日.*利雅得遭导弹袭击/)
    expect(rows[0]).toHaveAttribute('href', '/digests/daily%3A2026-12-27')
    await userEvent.click(screen.getByRole('button', { name: '更早的' }))
    await waitFor(() => expect(screen.getAllByRole('link')).toHaveLength(60))
    expect(digests).toHaveBeenLastCalledWith('2026-11-28')
    expect(screen.queryByRole('button', { name: '更早的' })).not.toBeInTheDocument()
  })

  it('keeps the numbers the summary cites when it groups the items, and leads to them', async () => {
    renderPage(<DigestPage digestKey="daily:2026-12-27" />, { digest: vi.fn().mockResolvedValue({ digest: digest(now) }) })
    const technology = await screen.findByRole('region', { name: '科技' })
    expect(within(technology).getByRole('heading', { level: 3 })).toHaveTextContent('3SK 海力士提前量产下一代高带宽内存')
    expect(screen.getByRole('region', { name: '要闻' })).toHaveTextContent('4英国更新黎巴嫩旅行建议')
    expect(screen.getByRole('region', { name: '社会热点' })).toHaveTextContent('某超市用猪肉冒充卤牛腱出售')
    const citation = screen.getByRole('link', { name: '看第 4 条' })
    expect(citation).toHaveAttribute('href', '#item-4')
    expect(document.getElementById('item-4')).toHaveTextContent('英国更新黎巴嫩旅行建议')
    expect(screen.getByRole('heading', { name: '安全与出行' })).toBeVisible()
  })

  it('leads from an item to its event and names who reported it', async () => {
    renderPage(<DigestPage digestKey="daily:2026-12-27" />, { digest: vi.fn().mockResolvedValue({ digest: digest(now) }) })
    expect(await screen.findByRole('link', { name: /规模以上工业企业利润前 11 个月增长/ })).toHaveAttribute('href', '/news/profit')
    const item = within(document.getElementById('item-2')!)
    expect(item.getByRole('link', { name: '国家统计局官方' })).toHaveAttribute('href', 'https://example.com/stats')
    expect(item.getByRole('link', { name: 'Financial Times同样报道' })).toHaveAttribute('href', 'https://example.com/ft')
    expect(screen.getByText(/2 个来源里有 1 个这一天工作正常/)).toBeVisible()
  })

  it('turns only real citations into links', () => {
    expect(citedSummary('开头[1][3]，中间 [2, 9]，结尾[2、1]。', 3)).toEqual([{ text: '开头' }, { cites: 1 }, { cites: 3 }, { text: '，中间 [2, 9]，结尾' }, { cites: 2 }, { cites: 1 }, { text: '。' }])
    expect(citedSummary('没有引用', 3)).toEqual([{ text: '没有引用' }])
  })

  it('names each source once, by its representative report', () => {
    const base = { cluster_key: 'x', title: '', summary: '', score: 1, importance: 1, urgency: 1, relevance: 1, confidence: 1 }
    const reports = representativeReports({ ...base, reports: [
      { source_id: 'official', source_tier: 'primary', url: 'https://example.com/first', published_at: 1 }, { source_id: 'wire', source_tier: 'secondary', url: 'https://example.com/wire' },
      { source_id: 'official', source_tier: 'primary', url: 'https://example.com/update', published_at: 0, is_representative: true }, { source_id: 'nowhere' },
    ] })
    expect(reports.map((item) => item.link)).toEqual(['https://example.com/update', 'https://example.com/wire'])
    expect(representativeReports({ ...base, source_ids: ['a'], links: ['https://example.com/1', 'https://example.com/2'] })).toHaveLength(1)
  })
})
