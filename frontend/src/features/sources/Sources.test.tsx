import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { hrefTo } from '../../shared/routes'
import { catalog, config, sourceReport } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { deletionDetail, sourceCondition, sourceRows } from './sourceModel'
import { SourcesPage } from './SourcesPage'

const now = Math.floor(Date.now() / 1000)
const health = { health: { source_id: 'x', as_of: now, current: { source_id: 'x', last_success_at: now - 7 * 3600, consecutive_failures: 41, last_error: 'HTTP 403' }, polling: { attempts: 10, successes: 9, failures: 1, success_rate: 0.9 }, evidence: { observations_24h: 0, observations_7d: 9, with_full_text: 6, content_jobs: { dead: 2 }, content_failure_kinds: {} } } }

function open(query: Record<string, string> | undefined = undefined) {
  window.history.replaceState(null, '', hrefTo('sources', null, query))
  const calls = {
    config: vi.fn().mockResolvedValue(config(now)), sourceReport: vi.fn().mockResolvedValue(sourceReport(now)), newsCatalog: vi.fn().mockResolvedValue({ sources: catalog() }),
    sourceHealth: vi.fn().mockResolvedValue(health), configMutate: vi.fn().mockResolvedValue({ revision: 28 }), testSource: vi.fn().mockResolvedValue({ observations: 3, elapsed_ms: 1200 }),
  }
  return { ...calls, ...renderPage(<SourcesPage />, calls) }
}
beforeEach(() => window.history.replaceState(null, '', '/'))

describe('the list of sources', () => {
  it('begins with the owner\'s sources: broken ones first, then by what they gave', async () => {
    const { newsCatalog } = open()
    const rows = within(await screen.findByRole('list', { name: '监测来源' })).getAllByRole('link')
    await screen.findByText('收到 2210 条，重要 180，进日报 96，推送 21')
    expect(rows.map((row) => row.querySelector('strong')?.textContent)).toEqual(['The Economist · Finance and economics', 'Bloomberg · Markets', 'Financial Times · World', '财政部 · Policy', 'Old Weekly · News'])
    expect(rows[0]).toHaveTextContent('取不到，7 小时前开始')
    expect(rows[4]).toHaveTextContent('已停用')
    expect(rows[1]).toHaveAttribute('href', '/#/sources?source=bloomberg_markets')
    expect(newsCatalog).not.toHaveBeenCalled()
  })

  it('finds one by name', async () => {
    open()
    await userEvent.type(await screen.findByRole('searchbox', { name: '搜索来源' }), '财政')
    expect(within(screen.getByRole('list', { name: '监测来源' })).getAllByRole('link')).toHaveLength(1)
  })

  it('judges a source by the report, the runtime and the switch', () => {
    const [broken] = sourceRows([], [], sourceReport(now).items.filter((item) => item.failing_since))
    expect(sourceCondition(broken!)).toMatchObject({ tone: 'negative' })
    const [waiting] = sourceRows([{ id: 'new', kind: 'rss', publisher: 'New' }], [], [])
    expect(sourceCondition(waiting!)).toEqual({ text: '等待第一次检查', tone: 'neutral' })
    const [old] = sourceRows([{ id: 'old', kind: 'rss', enabled: false }], [{ source_id: 'old', consecutive_failures: 9 }], [])
    expect(sourceCondition(old!)).toEqual({ text: '已停用', tone: 'neutral' })
  })
})

describe('one source', () => {
  it('explains a failure and keeps blocked full texts apart from it', async () => {
    open({ source: 'economist_finance' })
    expect(await screen.findByRole('heading', { name: 'The Economist · Finance and economics' })).toBeVisible()
    expect(await screen.findByText('41 次')).toBeVisible()
    expect(screen.getByText(/2 条，多半是原网站不允许；标题和摘要不受影响/)).toBeVisible()
    expect(screen.getByText('错误信息：HTTP 403')).toBeVisible()
  })

  it('says which rules go with a source and which stay', async () => {
    const { console, configMutate } = open({ source: 'china_mof' })
    await userEvent.click(await screen.findByRole('button', { name: '删除' }))
    expect(console.confirm).toHaveBeenCalledWith(expect.objectContaining({ title: '删除“财政部 · Policy”？', detail: expect.stringContaining('共用的 1 条规则继续对其他来源有效') as string }))
    await waitFor(() => expect(configMutate).toHaveBeenCalledWith('/api/source-bundles/china_mof', 'DELETE', 27))
    expect(deletionDetail('a', [{ id: 'own', kind: 'x', source_ids: ['a'] }])).toContain('只为它设的通知规则一起删除')
  })

  it('does not offer to change a source that came with the installation', async () => {
    open({ source: 'bloomberg_markets' })
    expect(await screen.findByText(/安装时自带的来源/)).toBeVisible()
    expect(screen.queryByRole('button', { name: '修改' })).not.toBeInTheDocument()
  })
})

describe('adding a source', () => {
  const dialog = () => within(screen.getByRole('dialog'))

  it('adds news from the catalogue without a rule, so that importance decides', async () => {
    const { configMutate } = open({ add: '1' })
    await userEvent.click(await screen.findByRole('button', { name: '添加 The Wall Street Journal 市场' }))
    await screen.findByRole('dialog')
    expect(dialog().getByText(/由重要性判断决定是否推送/)).toBeInTheDocument()
    await userEvent.click(dialog().getByRole('button', { name: '保存来源' }))
    await waitFor(() => expect(configMutate).toHaveBeenCalledOnce())
    const [path, method, revision, body] = configMutate.mock.calls[0] as [string, string, number, { source: unknown; rule: unknown }]
    expect([path, method, revision]).toEqual(['/api/source-bundles', 'POST', 27])
    expect(body).toMatchObject({ source: { id: 'wsj_markets', enabled: true, settings: { catalog_entry: 'wsj' } }, rule: null })
  })

  it('sends a rule for the words that were asked for', async () => {
    const { configMutate } = open({ add: '1' })
    await userEvent.click(await screen.findByRole('button', { name: '添加 The Wall Street Journal 市场' }))
    await screen.findByRole('dialog')
    await userEvent.type(dialog().getByLabelText('出现这些词就通知（可以不填）'), 'ceasefire')
    await userEvent.click(dialog().getByRole('button', { name: '保存来源' }))
    await waitFor(() => expect(configMutate).toHaveBeenCalledOnce())
    expect((configMutate.mock.calls[0] as unknown[])[3]).toMatchObject({ rule: { source_ids: ['wsj_markets'], patterns: [{ regex: '(?i)(?:ceasefire)' }] } })
  })

  it('saves with the revision the form was opened with', async () => {
    const { config: load, configMutate, console } = open({ add: '1' })
    await userEvent.click(await screen.findByRole('button', { name: '添加 The Wall Street Journal 市场' }))
    await screen.findByRole('dialog')
    load.mockResolvedValue({ ...config(now), revision: { revision: 40 } })
    await act(async () => { await console.cache.entry('config').reload() })
    await userEvent.click(dialog().getByRole('button', { name: '保存来源' }))
    await waitFor(() => expect(configMutate).toHaveBeenCalledWith('/api/source-bundles', 'POST', 27, expect.anything()))
  })

  it('tests the connection without saving', async () => {
    const { configMutate, testSource } = open({ add: '1' })
    await userEvent.click(await screen.findByRole('button', { name: /RSS \/ Atom/ }))
    await screen.findByRole('dialog')
    await userEvent.type(dialog().getByLabelText('名称'), 'Example')
    await userEvent.type(dialog().getByLabelText(/官方 RSS/), 'https://example.com/feed.xml')
    await userEvent.click(dialog().getByRole('button', { name: '测试连接' }))
    expect(await dialog().findByText('连接成功，读到 3 条，用了 1.2 秒')).toBeInTheDocument()
    expect(testSource).toHaveBeenCalledOnce()
    expect(configMutate).not.toHaveBeenCalled()
  })

  it('keeps the kinds nobody uses behind one more tap', async () => {
    open({ add: '1' })
    expect(await screen.findByRole('button', { name: /RSS \/ Atom/ })).toBeVisible()
    expect(screen.getByText('YouTube')).not.toBeVisible()
    await userEvent.click(screen.getByText('更多类型'))
    expect(screen.getByText('YouTube')).toBeVisible()
  })
})
