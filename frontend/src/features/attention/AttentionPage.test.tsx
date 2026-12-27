import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { AdminApi } from '../../shared/api'
import type { AttentionSnapshot } from '../../shared/types'
import { AttentionPage } from './AttentionPage'

const snapshot: AttentionSnapshot = {
  settings: {
    enabled: true, push_score: 66, corroborated_score: 60, corroborated_publishers: 3, urgent_score: 84, max_age_minutes: 480,
    daily_limit: 8, story_cooldown_hours: 20, gated_rules: ['bloomberg_breaking'], ai_push_enabled: false, ai_digest_enabled: false, ai_daily_calls: 24,
  },
  revision: 3, window_hours: 48, totals: { push: 1, hold: 4, suppress: 1 }, feedback: {}, learned: null, unassessed: 0, usage: [],
  decisions: [
    { event_key: 'a', outcome: 'suppress', score: 91, push_score: 88, priority: 5, publishers: 3, reasons: ['停火进展'], headline: 'Truce extended', headline_zh: '休战延长六个月', reason_zh: '影响关税谈判', last_push_at: 1_800_000_000, decided_at: 1_800_000_100 },
    { event_key: 'b', outcome: 'hold', score: 55, push_score: null, priority: null, publishers: 1, reasons: ['未达到推送线 66'], headline: 'Bank merger', headline_zh: null, reason_zh: null, last_push_at: null, decided_at: 1_800_000_000 },
  ],
}

function client(attention: () => Promise<AttentionSnapshot> = () => Promise.resolve(snapshot)) {
  const saveAttention = vi.fn().mockResolvedValue({ revision: 4 })
  const eventFeedback = vi.fn().mockResolvedValue({ saved: true })
  return { api: { attention, saveAttention, eventFeedback } as unknown as AdminApi, saveAttention, eventFeedback }
}

describe('AttentionPage', () => {
  it('separates pushed events from near misses and leads with the reviewed headline', async () => {
    render(<AttentionPage api={client().api} canWrite onUnauthorized={vi.fn()} />)
    expect(await screen.findByText('休战延长六个月')).toBeInTheDocument()
    expect(screen.getByText('Truce extended')).toBeInTheDocument()
    expect(screen.getByText('88')).toBeInTheDocument()
    expect(screen.getByText('Bank merger')).toBeInTheDocument()
    expect(screen.getByText(/已推送 ·/)).toBeInTheDocument()
  })

  it('saves edited settings against the revision that was read', async () => {
    const { api, saveAttention } = client()
    render(<AttentionPage api={api} canWrite onUnauthorized={vi.fn()} />)
    const field = await screen.findByLabelText('推送线')
    expect(screen.getByRole('button', { name: '保存推送策略' })).toBeDisabled()
    await userEvent.clear(field)
    await userEvent.type(field, '70')
    await userEvent.click(screen.getByRole('button', { name: '保存推送策略' }))
    await waitFor(() => expect(saveAttention).toHaveBeenCalledWith({ ...snapshot.settings, push_score: 70 }, 3))
    expect(await screen.findByText('推送策略已保存，几秒内生效')).toBeInTheDocument()
  })

  it('records feedback and keeps settings read-only for viewers', async () => {
    const { api, eventFeedback } = client()
    render(<AttentionPage api={api} canWrite={false} onUnauthorized={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: '该推：Bank merger' }))
    expect(eventFeedback).toHaveBeenCalledWith('b', 'should_push')
    expect(screen.getByLabelText('推送线')).toBeDisabled()
  })

  it('shows a readable error when the request fails', async () => {
    render(<AttentionPage api={client(() => Promise.reject(new Error('连接失败'))).api} canWrite onUnauthorized={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('连接失败')
  })
})
