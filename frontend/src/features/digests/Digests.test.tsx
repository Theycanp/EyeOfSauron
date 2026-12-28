import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { digest, digestPage } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { DigestPage } from './DigestReader'
import { DigestsPage } from './DigestsPage'
import { citedText, digestBlocks } from '../../shared/digestText'
import { representativeReports } from './digestModel'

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

  it('says what is new since the owner last read about it, and what is doubtful', async () => {
    renderPage(<DigestPage digestKey="daily:2026-12-27" />, { digest: vi.fn().mockResolvedValue({ digest: digest(now) }) })
    await screen.findByRole('article', { name: '日报内容' })
    const followed = document.getElementById('item-1')!
    expect(followed).toHaveTextContent('Missile Hits Riyadh, Two Dead')
    expect(followed).toHaveTextContent('新进展沙特宣布关闭北部领空，双方仍在互相攻击。上次告诉你的是：胡塞武装向沙特发射导弹')
    expect(followed).not.toHaveTextContent('一方说法')
    expect(document.getElementById('item-4')).toHaveTextContent('目前只有一方说法，还没有得到证实')
    // Entries nobody reviewed simply show their summary.
    expect(document.getElementById('item-5')).toHaveTextContent('明年起各国按人口分担申请人。')
  })

  it('reads the summaries of the AI and the free prose of older digests', () => {
    const points = digestBlocks('一句话说完今天。\n【中东】冲突扩大。 [1][4]\n【经济】利润回升。 [2]', 5)
    expect(points.map(({ kind, title }) => [kind, title])).toEqual([['lead', null], ['point', '中东'], ['point', '经济']])
    expect(points[1]!.parts).toEqual([{ text: '冲突扩大。' }, { cites: 1 }, { cites: 4 }])
    const prose = digestBlocks('【安全与出行】两条材料共同凸显风险。[2][4]\n\n另有一段没有标题的话。[3]', 5)
    expect(prose.map(({ kind, title }) => [kind, title])).toEqual([['point', '安全与出行'], ['text', null]])
    expect(digestBlocks('本期共 12 条，按重要程度排列。', 12)).toEqual([{ kind: 'text', title: null, parts: [{ text: '本期共 12 条，按重要程度排列。' }] }])
  })

  it('turns only real citations into links', () => {
    expect(citedText('开头[1][3]，中间 [2, 9]，结尾[2、1]。', 3)).toEqual([{ text: '开头' }, { cites: 1 }, { cites: 3 }, { text: '，中间 [2, 9]，结尾' }, { cites: 2 }, { cites: 1 }, { text: '。' }])
    expect(citedText('没有引用', 3)).toEqual([{ text: '没有引用' }])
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
