import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { AttentionSnapshot } from '../../shared/types'
import { status } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { AttentionPage } from './AttentionPage'

const snapshot: AttentionSnapshot = {
  settings: {
    enabled: true, push_score: 66, corroborated_score: 60, corroborated_publishers: 3, urgent_score: 84, max_age_minutes: 480,
    daily_limit: 8, story_cooldown_hours: 20, market_brief: true, gated_rules: ['bloomberg_breaking'],
  },
  revision: 3, window_hours: 48, totals: { push: 1, hold: 4, suppress: 1 }, learned: null, unassessed: 0,
  decisions: [
    { event_key: 'a', outcome: 'suppress', score: 91, push_score: 88, priority: 5, publishers: 3, reasons: ['停火进展'], headline: 'Truce extended', headline_zh: '休战延长六个月', reason_zh: '影响关税谈判', last_push_at: 1_800_000_000, decided_at: 1_800_000_100 },
    { event_key: 'b', outcome: 'hold', score: 55, push_score: null, priority: null, publishers: 1, reasons: ['未达到推送线 66'], headline: 'Bank merger', headline_zh: null, reason_zh: null, last_push_at: null, decided_at: 1_800_000_000 },
  ],
}

function client(attention: () => Promise<AttentionSnapshot> = () => Promise.resolve(snapshot)) {
  const saveAttention = vi.fn().mockResolvedValue({ revision: 4 })
  const eventFeedback = vi.fn().mockResolvedValue({ saved: true })
  return { api: { attention, saveAttention, eventFeedback, status: () => Promise.resolve(status(1_800_000_000)) }, saveAttention, eventFeedback }
}

describe('AttentionPage', () => {
  it('separates pushed events from near misses and leads with the reviewed headline', async () => {
    renderPage(<AttentionPage />, client().api)
    expect(await screen.findByText('休战延长六个月')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '休战延长六个月' })).toHaveAttribute('href', '/news/a')
    expect(screen.getByText('88')).toBeInTheDocument()
    expect(screen.getByText('Bank merger')).toBeInTheDocument()
    expect(screen.getByText(/已推送 ·/)).toBeInTheDocument()
  })

  it('saves edited settings against the revision that was read', async () => {
    const { api, saveAttention } = client()
    renderPage(<AttentionPage />, api)
    const field = await screen.findByLabelText('推送线')
    expect(screen.getByRole('button', { name: '保存推送策略' })).toBeDisabled()
    await userEvent.clear(field)
    await userEvent.type(field, '70')
    await userEvent.click(screen.getByRole('button', { name: '保存推送策略' }))
    await waitFor(() => expect(saveAttention).toHaveBeenCalledWith({ ...snapshot.settings, push_score: 70 }, 3))
    expect(await screen.findByText('推送策略已保存，几秒内生效')).toBeInTheDocument()
  })

  it('records feedback', async () => {
    const { api, eventFeedback } = client()
    renderPage(<AttentionPage />, api)
    await userEvent.click(await screen.findByRole('button', { name: '该推：Bank merger' }))
    expect(eventFeedback).toHaveBeenCalledWith('b', 'push')
    expect(screen.getByRole('button', { name: '该推：Bank merger' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('lets viewers read but neither judge nor change the policy', async () => {
    renderPage(<AttentionPage />, client().api, { canWrite: false })
    expect(await screen.findByLabelText('推送线')).toBeDisabled()
    expect(screen.queryByRole('button', { name: /该推：/ })).not.toBeInTheDocument()
  })

  it('shows a verdict given earlier, in the words of either release', async () => {
    const [first, second] = snapshot.decisions
    renderPage(<AttentionPage />, client(() => Promise.resolve({ ...snapshot, decisions: [{ ...first!, verdict: 'should_push' }, { ...second!, verdict: 'no_push' }] })).api)
    expect(await screen.findByRole('button', { name: '该推：休战延长六个月' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: '不该推：Bank merger' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('counts only what was pushed within the window, not old pushes judged again', async () => {
    const [first, second] = snapshot.decisions
    const now = Math.floor(Date.now() / 1000)
    renderPage(<AttentionPage />, client(() => Promise.resolve({ ...snapshot, decisions: [{ ...first!, last_push_at: now - 60 }, { ...second!, last_push_at: now - 50 * 3600, decided_at: now }] })).api)
    expect(await screen.findByText(/过去 48 小时推送 1 件/)).toBeInTheDocument()
    expect(screen.queryByText('Bank merger')).not.toBeInTheDocument()
  })

  it('says whether nights are silent and where to change it', async () => {
    renderPage(<AttentionPage />, client().api)
    expect(await screen.findByRole('link', { name: /夜间静音：关.*夜里的消息马上响/ })).toHaveAttribute('href', '/#/weather')
  })

  it('shows a readable error when the request fails', async () => {
    renderPage(<AttentionPage />, client(() => Promise.reject(new Error('连接失败'))).api)
    expect(await screen.findByRole('alert')).toHaveTextContent('连接失败')
  })
})
