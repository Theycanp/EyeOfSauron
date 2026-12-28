import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Reminder, ReminderOccurrence } from '../../shared/types'
import { reminders } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { RemindersPage } from './Reminders'
import { emptyReminderDraft, reminderDraft, reminderPayload } from './reminderModel'

const now = Math.floor(Date.now() / 1000)
const occurrence: ReminderOccurrence = {
  id: 7, reminder_id: 'rem_1234567890abcdef', title: '检查供水', message: '确认传感器读数',
  scheduled_for: 1790410000, acknowledged_at: null, repeat_count: 1,
  next_repeat_at: 1790413600, ack_enabled: true,
}

function open(address: string, item: ReminderOccurrence = occurrence) {
  window.history.replaceState(null, '', address)
  const mutate = vi.fn().mockResolvedValue({})
  return { mutate, ...renderPage(<RemindersPage />, { reminderOccurrence: vi.fn().mockResolvedValue({ occurrence: item }), reminders: vi.fn().mockResolvedValue({ reminders: reminders(now) }), mutate }) }
}
beforeEach(() => window.history.replaceState(null, '', '/'))

describe('reminder acknowledgement', () => {
  it('defaults new acknowledgement reminders to five minutes without rewriting saved intervals', () => {
    const fresh = { ...emptyReminderDraft(), ackEnabled: true }
    expect(fresh.repeatIntervalSeconds).toBe(300)
    expect(reminderPayload(fresh).repeat_interval_seconds).toBe(300)
    const saved = { id: 'rem_1234567890abcdef', title: '检查供水', message: '查看',
      schedule_kind: 'daily', daily_time: '09:00', timezone: 'Asia/Shanghai',
      priority: 3, enabled: true, ack_enabled: true, repeat_interval_seconds: 3600,
      repeat_max_attempts: 3 } as Reminder
    expect(reminderDraft(saved).repeatIntervalSeconds).toBe(3600)
  })

  it('shows the exact occurrence behind the link in the notification before offering acknowledgement', async () => {
    const { mutate } = open('/#/reminders?occurrence=7')
    const notice = within(screen.getByRole('region', { name: '这次提醒' }))
    expect(await notice.findByText('检查供水')).toBeInTheDocument()
    expect(notice.getByText(/确认传感器读数/)).toBeInTheDocument()
    await userEvent.click(notice.getByRole('button', { name: '已收到' }))
    expect(mutate).toHaveBeenCalledWith('/api/reminders/occurrences/7/acknowledge', 'POST', {})
    expect(await notice.findByText('已确认，不会再重复提醒')).toBeVisible()
    expect(notice.queryByRole('button', { name: '已收到' })).not.toBeInTheDocument()
  })

  it('does not offer a second acknowledgement for a completed occurrence', async () => {
    open('/#/reminders?occurrence=7', { ...occurrence, acknowledged_at: 1790411000 })
    expect(await screen.findByText('检查供水')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '已收到' })).not.toBeInTheDocument()
  })
})

describe('managing reminders', () => {
  it('opens the form at once when that is what was asked for', async () => {
    const { mutate } = open('/#/reminders?new=1')
    const dialog = within(await screen.findByRole('dialog'))
    expect(window.location.hash).toBe('#/reminders')
    await userEvent.type(dialog.getByLabelText('提醒内容'), '去取体检报告{enter}带身份证')
    await userEvent.click(dialog.getByRole('button', { name: '创建提醒' }))
    await waitFor(() => expect(mutate).toHaveBeenCalledOnce())
    // Without a title of its own the phone shows the first line.
    expect(mutate).toHaveBeenCalledWith('/api/reminders', 'POST', expect.objectContaining({ title: '去取体检报告', message: '去取体检报告\n带身份证' }))
  })

  it('separates what is running from what is done', async () => {
    open('/#/reminders')
    expect(await screen.findByText('交供暖费')).toBeVisible()
    expect(screen.queryByText('体检报告')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '已完成' }))
    expect(screen.getByText('体检报告')).toBeVisible()
  })

  it('deletes after asking', async () => {
    const { mutate, console } = open('/#/reminders')
    await userEvent.click(await screen.findByRole('button', { name: '删除提醒 交供暖费' }))
    expect(console.confirm).toHaveBeenCalledWith(expect.objectContaining({ title: '删除“交供暖费”？' }))
    await waitFor(() => expect(mutate).toHaveBeenCalledWith('/api/reminders/rem_1', 'DELETE'))
  })
})
