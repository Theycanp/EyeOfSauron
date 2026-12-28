import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { OutboxAlert } from '../../shared/types'
import { renderPage } from '../../testing/renderPage'
import { UndeliveredPanel } from './UndeliveredPanel'

const lost = (id: number, title: string): OutboxAlert => ({ id, title, rule_id: 'x', topic: 'eos-news', message: '内容', priority: 3, status: 'dead', attempts: 12, created_at: 1_798_000_000 })

describe('UndeliveredPanel', () => {
  it('clears old messages in one go after asking', async () => {
    const outbox = vi.fn().mockResolvedValueOnce({ alerts: [lost(1, '旧天气'), lost(2, '旧日报')] }).mockResolvedValue({ alerts: [] })
    const mutate = vi.fn().mockResolvedValue({ removed: true })
    const { console } = renderPage(<UndeliveredPanel />, { outbox, mutate })
    await userEvent.click(await screen.findByRole('button', { name: '全部清除' }))
    expect(console.confirm).toHaveBeenCalledWith(expect.objectContaining({ title: '清除列出的 2 条？' }))
    expect(await screen.findByText('所有消息都送达了')).toBeVisible()
    expect(mutate.mock.calls).toEqual([['/api/outbox/1', 'DELETE'], ['/api/outbox/2', 'DELETE']])
  })

  it('does nothing without a yes and reports a message whose state has changed', async () => {
    const outbox = vi.fn().mockResolvedValue({ alerts: [lost(1, '旧天气')] })
    const mutate = vi.fn().mockResolvedValue({ removed: false })
    const { unmount } = renderPage(<UndeliveredPanel />, { outbox, mutate }, { confirm: false })
    await userEvent.click(await screen.findByRole('button', { name: '删除消息 旧天气' }))
    expect(mutate).not.toHaveBeenCalled()
    unmount()
    renderPage(<UndeliveredPanel />, { outbox, mutate })
    await userEvent.click(await screen.findByRole('button', { name: '删除消息 旧天气' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('没有删除')
    expect(screen.getByText('旧天气')).toBeVisible()
  })

  it('sends a message again and calls back one that is still waiting', async () => {
    const outbox = vi.fn().mockResolvedValue({ alerts: [lost(1, '还有用')] })
    const mutate = vi.fn().mockResolvedValue({ changed: true })
    renderPage(<UndeliveredPanel />, { outbox, mutate })
    await userEvent.click(await screen.findByRole('button', { name: '重发' }))
    await waitFor(() => expect(mutate).toHaveBeenLastCalledWith('/api/outbox/1/retry', 'POST', {}))
    await userEvent.click(screen.getByRole('button', { name: '等待发送' }))
    await userEvent.click(await screen.findByRole('button', { name: '不发了' }))
    await waitFor(() => expect(mutate).toHaveBeenLastCalledWith('/api/outbox/1/cancel', 'POST', {}))
    expect(outbox).toHaveBeenCalledWith('pending', undefined)
  })
})
