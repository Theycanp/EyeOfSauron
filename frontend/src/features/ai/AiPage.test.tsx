import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../shared/api'
import type { AiModel, AiSnapshot } from '../../shared/types'
import { renderPage } from '../../testing/renderPage'
import { AiPage } from './AiPage'

const now = 1_800_000_000
function model(model_id: string, changes: Partial<AiModel> = {}): AiModel {
  return { model_id, display_name: model_id, kind: 'text', available: true, first_seen_at: now - 90 * 86400, last_seen_at: now, failures: 0, blocked_until: 0, error_kind: null, error: null, last_ok_at: now - 60, last_failed_at: null, trial: null, ...changes }
}
const snapshot: AiSnapshot = {
  settings: { triage_headlines: true, review_pushes: true, review_digest: true, link_events: false, sort_hot_topics: true, daily_calls: 1500, models: {} },
  revision: 4, catalogue_at: now, server_time: now, links: { checked: 50, same: 6 }, waiting_review: 0,
  models: [model('gpt-6-luna'), model('gpt-7-luna', { first_seen_at: now - 86400, last_ok_at: null }), model('gpt-6.1-sol', { blocked_until: now + 600, error_kind: 'quota' }), model('gpt-image-2', { kind: 'image' }), model('gpt-5-old', { available: false })],
  families: [{ value: 'latest:luna', family: 'luna', current: 'gpt-7-luna' }, { value: 'latest:sol', family: 'sol', current: 'gpt-6.1-sol' }],
  tasks: { triage: { default: ['gpt-6-luna'], resolved: ['gpt-6-luna'] }, review: { default: ['gpt-6-luna', 'gpt-6.1-sol'], resolved: ['gpt-6-luna', 'gpt-6.1-sol'] }, link: { default: ['gpt-6-luna'], resolved: ['gpt-6-luna'] }, social: { default: ['gpt-6-luna'], resolved: ['gpt-6-luna'] }, digest: { default: ['gpt-6.1-sol'], resolved: ['gpt-6.1-sol'] } },
  gateway: { failures: 0, blocked_until: 0, kind: null, error: null, last_ok_at: now - 60, last_failed_at: null },
  usage: [{ budget_day: '2027-01-15', purpose: 'link', model: 'gpt-6-luna', calls: 12, items: 40, failed: 1, input_tokens: 900, output_tokens: 80, average_ms: 2400 }],
}

function client(data: AiSnapshot = snapshot) {
  const calls = {
    ai: vi.fn().mockResolvedValue(data), saveAi: vi.fn().mockResolvedValue({ revision: 5 }), resumeAi: vi.fn().mockResolvedValue({ resumed: true }),
    refreshAiModels: vi.fn().mockResolvedValue({ job: { id: 'j1', status: 'queued' } }), tryAiModel: vi.fn().mockResolvedValue({ job: { id: 'j2', status: 'queued' } }),
    aiJob: vi.fn().mockResolvedValue({ job: { id: 'j1', status: 'succeeded', result: { added: ['gpt-8-luna'] } } }),
  }
  return { api: calls, ...calls }
}

describe('AiPage', () => {
  it('offers every text model and family, but never an image model', async () => {
    renderPage(<AiPage />, client().api)
    const first = await screen.findByLabelText('重要性复核：首选')
    expect(first).toHaveValue('gpt-6-luna')
    const options = within(first).getAllByRole('option').map((item) => item.textContent)
    expect(options).toContain('luna 最新版（现为 gpt-7-luna）')
    expect(options).toContain('gpt-6.1-sol')
    expect(options).not.toContain('gpt-image-2')
    expect(options).not.toContain('gpt-5-old（已下架）')
    expect(screen.getAllByText('新')).toHaveLength(1)
    expect(screen.getAllByText(/额度用完/).length).toBeGreaterThan(0)
  })

  it('saves a changed chain against the revision that was read', async () => {
    const { api, saveAi } = client()
    renderPage(<AiPage />, api)
    await userEvent.selectOptions(await screen.findByLabelText('重要性复核：首选'), 'latest:luna')
    await userEvent.selectOptions(screen.getByLabelText('重要性复核：备用 1'), 'gpt-6-luna')
    await userEvent.click(screen.getByLabelText('启用归并'))
    await userEvent.click(screen.getByRole('button', { name: '保存 AI 设置' }))
    await waitFor(() => expect(saveAi).toHaveBeenCalledWith({ ...snapshot.settings, link_events: true, models: { review: ['latest:luna', 'gpt-6-luna'] } }, 4))
    expect(await screen.findByText('AI 设置已保存，几秒内生效')).toBeInTheDocument()
  })

  it('refuses to overwrite a change made elsewhere while a draft is open', async () => {
    const { api, ai, saveAi } = client()
    renderPage(<AiPage />, api)
    await userEvent.click(await screen.findByLabelText('启用归并'))
    ai.mockResolvedValue({ ...snapshot, revision: 9 })
    await userEvent.click(screen.getByRole('button', { name: '更新清单' }))
    expect(await screen.findByText(/刚在别处改过/)).toBeInTheDocument()
    saveAi.mockRejectedValue(new ApiError('AI 设置已被其他人修改，请刷新后重试', 409))
    await userEvent.click(screen.getByRole('button', { name: '保存 AI 设置' }))
    expect(saveAi).toHaveBeenCalledWith(expect.anything(), 4)
    expect(await screen.findByText(/已被其他人修改/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '放弃修改' }))
    await waitFor(() => expect(screen.getByLabelText('启用归并')).not.toBeChecked())
  })

  it('refreshes the list through a background job', async () => {
    const { api, aiJob } = client()
    renderPage(<AiPage />, api)
    await userEvent.click(await screen.findByRole('button', { name: '更新清单' }))
    expect(await screen.findByText('发现 1 个新模型：gpt-8-luna')).toBeInTheDocument()
    expect(aiJob).toHaveBeenCalledWith('j1')
  })

  it('shows trial scores and explains a failed trial', async () => {
    const { api, aiJob } = client()
    aiJob.mockResolvedValue({ job: { id: 'j2', status: 'succeeded', result: { tested_at: now, duration_ms: 4200, review_right: 11, review_total: 12, link_right: 14, link_total: 15, cost_usd: 0.0012 } } })
    renderPage(<AiPage />, api)
    await userEvent.click(await screen.findByRole('button', { name: '试用 gpt-7-luna' }))
    expect(await screen.findByText('gpt-7-luna：复核 11/12 · 归并 14/15 · 4.2 秒 · $0.0012')).toBeInTheDocument()
    aiJob.mockResolvedValue({ job: { id: 'j2', status: 'succeeded', result: { tested_at: now, duration_ms: 90, error_kind: 'quota', error: 'x' } } })
    await userEvent.click(screen.getByRole('button', { name: '试用 gpt-7-luna' }))
    expect(await screen.findByText('gpt-7-luna：试用失败：额度用完')).toBeInTheDocument()
  })

  it('can switch the first look at headlines off', async () => {
    const { api, saveAi } = client()
    renderPage(<AiPage />, api)
    await userEvent.click(await screen.findByLabelText('启用初筛'))
    await userEvent.click(screen.getByRole('button', { name: '保存 AI 设置' }))
    await waitFor(() => expect(saveAi).toHaveBeenCalledWith({ ...snapshot.settings, triage_headlines: false }, 4))
  })

  it('shows how a tried model writes a digest', async () => {
    const trial = { tested_at: now, duration_ms: 4200, review_right: 11, review_total: 12, link_right: 14, link_total: 15, digest_sample: '今天有两件大事。\n【央行】日本加息。 [1]\n【贸易】休战延长。 [2][3]' }
    renderPage(<AiPage />, client({ ...snapshot, models: [model('gpt-6-luna', { trial })] }).api)
    await userEvent.click(await screen.findByText('看它写的日报综述'))
    expect(screen.getByRole('heading', { name: '央行' })).toBeVisible()
    expect(screen.getByText('休战延长。')).toBeVisible()
    // The sample is about an invented day; its numbers lead nowhere.
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('says that rules take over while the gateway rests and can retry at once', async () => {
    const { api, resumeAi } = client({ ...snapshot, waiting_review: 3, gateway: { ...snapshot.gateway, blocked_until: now + 900, kind: 'quota' } })
    renderPage(<AiPage />, api)
    expect(await screen.findByText('AI 暂停中：额度用完')).toBeInTheDocument()
    expect(screen.getByText(/3 个事件等待补看/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '立即再试' }))
    expect(resumeAi).toHaveBeenCalled()
  })

  it('is read-only for viewers', async () => {
    renderPage(<AiPage />, client().api, { canWrite: false })
    expect(await screen.findByLabelText('重要性复核：首选')).toBeDisabled()
    expect(screen.getByRole('button', { name: '更新清单' })).toBeDisabled()
  })

  it('counts the calls since the day began where they are counted, which is 08:00 in Beijing', async () => {
    renderPage(<AiPage />, client().api)
    expect(await screen.findByText(/从 .*起调用 12 次，失败 1 次/)).toBeInTheDocument()
  })
})
