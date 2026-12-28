import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { digest, digestDates, digestPage, review } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { DigestPage } from './DigestReader'
import { DigestsPage } from './DigestsPage'
import { issueName, monthWeeks, neighbours, pagesOf, parseIssue } from './issues'
import { citedText, digestBlocks } from '../../shared/digestText'
import { representativeReports } from './digestModel'

const now = Math.floor(Date.now() / 1000)
const dates = { digestDates: vi.fn().mockResolvedValue({ dates: digestDates() }) }
afterEach(() => window.history.replaceState(null, '', '/'))

describe('digests', () => {
  it('lists every digest there is, by date', async () => {
    const digests = vi.fn().mockImplementation((before: string | null) => Promise.resolve(digestPage(before)))
    renderPage(<DigestsPage />, { digests, digestDates: vi.fn().mockResolvedValue({ dates: {} }) })
    expect(await screen.findByText('共 60 期')).toBeVisible()
    const rows = screen.getAllByRole('link')
    expect(rows[0]).toHaveTextContent(/12月27日 周日.*利雅得遭导弹袭击/)
    expect(rows[0]).toHaveAttribute('href', '/digests/daily%3A2026-12-27')
    await userEvent.click(screen.getByRole('button', { name: '更早的' }))
    await waitFor(() => expect(screen.getAllByRole('link')).toHaveLength(60))
    expect(digests).toHaveBeenLastCalledWith('2026-11-28', 'daily')
    expect(screen.queryByRole('button', { name: '更早的' })).not.toBeInTheDocument()
  })

  it('finds a day in the calendar and skips days without an issue', async () => {
    renderPage(<DigestPage digestKey="daily:2026-12-25" />, { ...dates, digest: vi.fn().mockResolvedValue({ digest: digest(now) }) })
    const picker = within(await screen.findByRole('complementary', { name: '选日期' }))
    expect(picker.getByRole('link', { current: 'page' })).toHaveAccessibleName('12月25日 周五')
    expect(picker.getByRole('link', { name: '12月23日 周三' })).toHaveAttribute('href', '/digests/daily%3A2026-12-23')
    expect(picker.queryByRole('link', { name: '12月24日 周四' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: '前一期' })).toHaveAttribute('href', '/digests/daily%3A2026-12-23')
    expect(screen.getByRole('link', { name: '后一期' })).toHaveAttribute('href', '/digests/daily%3A2026-12-26')
    await userEvent.click(picker.getByRole('button', { name: '更早' }))
    expect(picker.getByRole('combobox', { name: '月份' })).toHaveValue('2026-11')
    expect(picker.getByRole('link', { name: '11月1日 周日' })).toBeVisible()
    expect(picker.queryByRole('link', { name: '11月30日 周一' })).not.toBeInTheDocument()
    await userEvent.selectOptions(picker.getByRole('combobox', { name: '月份' }), '2026年10月')
    expect(picker.getByRole('button', { name: '更早' })).toBeDisabled()
  })

  it('offers the same for weeks and months once there are any', async () => {
    window.history.replaceState(null, '', '/digests?kind=weekly')
    const digests = vi.fn().mockResolvedValue({ items: [{ digest_key: 'weekly:2026-12-27', date: '2026-12-27', title: '', headlines: ['一周'], generated_at: now }], next_before: null, total: 1 })
    renderPage(<DigestsPage />, { ...dates, digests })
    expect(await screen.findByRole('link', { name: /12月21日 – 12月27日.*一周/ })).toBeVisible()
    expect(digests).toHaveBeenCalledWith(null, 'weekly')
    const bar = within(screen.getByRole('navigation', { name: '翻看往期' }))
    expect(bar.getAllByRole('link').map((link) => [link.textContent, link.getAttribute('href')])).toEqual([['日报', '/digests'], ['周报', '/digests?kind=weekly'], ['月报', '/digests?kind=monthly']])
    const picker = within(screen.getByRole('complementary', { name: '选日期' }))
    expect(picker.getAllByRole('link').map((link) => link.getAttribute('aria-label'))).toEqual(['11月30日 – 12月6日', '12月14日 – 12月20日', '12月21日 – 12月27日'])
  })

  it('reads a week with what each claim rests on', async () => {
    const get = vi.fn().mockResolvedValue({ review: review(now) })
    renderPage(<DigestPage digestKey="weekly:2026-12-27" />, { ...dates, review: get })
    const point = within(await screen.findByRole('region', { name: '休战延期，芯片另走一轨' }))
    expect(get).toHaveBeenCalledWith('weekly:2026-12-27')
    expect(screen.getByRole('heading', { level: 2, name: '12月21日 – 12月27日' })).toBeVisible()
    await userEvent.click(point.getByText('依据 2 件事'))
    expect(point.getByRole('link', { name: '中美同意将贸易休战延长六个月' })).toHaveAttribute('href', '/news/truce')
    expect(point.getByText(/Bloomberg：US, China Agree to Six-Month Extension/)).toBeVisible()
    expect(within(screen.getByRole('region', { name: '接下来' })).getByRole('listitem')).toHaveTextContent('12-31 03:00 美联储公布会议纪要')
    expect(within(screen.getByRole('list', { name: '股指' })).getAllByRole('listitem')[0]).toHaveTextContent('恒指22,697 +3.1%')
    expect(screen.queryByRole('region', { name: '最重要的事' })).not.toBeInTheDocument()
  })

  it('lists what mattered most while no model could write the week', async () => {
    renderPage(<DigestPage digestKey="weekly:2026-12-27" />, { ...dates, review: vi.fn().mockResolvedValue({ review: review(now, { points: [], market: '', watch: [], evidence: {}, written: false }) }) })
    const list = within(await screen.findByRole('region', { name: '最重要的事' }))
    expect(list.getAllByRole('link').map((link) => link.getAttribute('href'))).toEqual(['/news/truce', '/news/kyiv'])
  })

  it('still reads when the calendar does not load', async () => {
    renderPage(<DigestPage digestKey="daily:2026-12-27" />, { digestDates: vi.fn().mockRejectedValue(new Error('nope')), digest: vi.fn().mockResolvedValue({ digest: digest(now) }) })
    expect(await screen.findByRole('article', { name: '日报内容' })).toBeVisible()
    expect(screen.queryByRole('complementary')).not.toBeInTheDocument()
  })

  it('names every kind of issue by the time it covers', () => {
    const all = digestDates()
    expect(parseIssue('weekly:2026-12-27')).toEqual({ kind: 'weekly', date: '2026-12-27' })
    expect([parseIssue('hourly:2026-12-27'), parseIssue('daily')]).toEqual([null, null])
    expect(issueName({ kind: 'monthly', date: '2026-11-30' })).toBe('2026年11月')
    expect(issueName({ kind: 'yearly', date: '2026-12-31' })).toBe('2026年')
    expect(neighbours(all, { kind: 'weekly', date: '2026-12-20' })).toEqual({ earlier: { kind: 'weekly', date: '2026-12-06' }, later: { kind: 'weekly', date: '2026-12-27' } })
    expect(neighbours(all, { kind: 'daily', date: '2026-12-27' }).later).toBeNull()
    expect(pagesOf('monthly', all)).toEqual(['2026'])
    expect(monthWeeks('2026-02')).toHaveLength(5)
    expect(monthWeeks('2027-02').map((week) => week[0])).toEqual(['2027-02-01', '2027-02-08', '2027-02-15', '2027-02-22'])
  })

  it('keeps the numbers the summary cites when it groups the items, and leads to them', async () => {
    renderPage(<DigestPage digestKey="daily:2026-12-27" />, { ...dates, digest: vi.fn().mockResolvedValue({ digest: digest(now) }) })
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
    renderPage(<DigestPage digestKey="daily:2026-12-27" />, { ...dates, digest: vi.fn().mockResolvedValue({ digest: digest(now) }) })
    expect(await screen.findByRole('link', { name: /规模以上工业企业利润前 11 个月增长/ })).toHaveAttribute('href', '/news/profit')
    const item = within(document.getElementById('item-2')!)
    expect(item.getByRole('link', { name: '国家统计局官方' })).toHaveAttribute('href', 'https://example.com/stats')
    expect(item.getByRole('link', { name: 'Financial Times同样报道' })).toHaveAttribute('href', 'https://example.com/ft')
    expect(screen.getByText(/2 个来源里有 1 个这一天工作正常/)).toBeVisible()
  })

  it('says what is new since the owner last read about it, and what is doubtful', async () => {
    renderPage(<DigestPage digestKey="daily:2026-12-27" />, { ...dates, digest: vi.fn().mockResolvedValue({ digest: digest(now) }) })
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
