import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../shared/api'
import type { ReminderOccurrence } from '../../shared/types'
import { openOccurrence, reminderPreview, reminders } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { RemindersPage } from './Reminders'
import { emptyReminderDraft, reminderDraft, reminderLine, reminderPayload, reminderText } from './reminderModel'

const now = Math.floor(Date.now() / 1000)
const [heating, vitamins, birthday, report] = reminders(now) as [ReturnType<typeof reminders>[number], ReturnType<typeof reminders>[number], ReturnType<typeof reminders>[number], ReturnType<typeof reminders>[number]]
const occurrence: ReminderOccurrence = {
  id: 7, reminder_id: 'rem_1234567890abcdef', title: '检查供水', message: '确认传感器读数',
  scheduled_for: 1790410000, acknowledged_at: null, repeat_count: 1,
  next_repeat_at: 1790413600, ack_enabled: true,
}

function open(address: string, { item = occurrence, waiting = [] as ReturnType<typeof openOccurrence>[] } = {}) {
  window.history.replaceState(null, '', address)
  const mutate = vi.fn().mockResolvedValue({})
  const previewReminder = vi.fn().mockResolvedValue({ preview: reminderPreview(now) })
  const load = vi.fn().mockResolvedValue({ reminders: reminders(now), open: waiting })
  return { mutate, previewReminder, load, ...renderPage(<RemindersPage />, { reminderOccurrence: vi.fn().mockResolvedValue({ occurrence: item }), reminders: load, mutate, previewReminder }) }
}
beforeEach(() => window.history.replaceState(null, '', '/'))

describe('reminder acknowledgement', () => {
  it('defaults new acknowledgement reminders to five minutes without rewriting saved intervals', () => {
    const fresh = { ...emptyReminderDraft(), ackEnabled: true }
    expect(fresh.repeatIntervalSeconds).toBe(300)
    expect(reminderPayload(fresh, reminderPreview(now)).repeat_interval_seconds).toBe(300)
    expect(reminderDraft({ ...heating, repeat_interval_seconds: 3600 }).repeatIntervalSeconds).toBe(3600)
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
    open('/#/reminders?occurrence=7', { item: { ...occurrence, acknowledged_at: 1790411000 } })
    expect(await screen.findByText('检查供水')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '已收到' })).not.toBeInTheDocument()
  })

  it('lists what rang and still waits, once, and confirms it', async () => {
    const { mutate, load } = open('/#/reminders?occurrence=7', { waiting: [openOccurrence(now), { ...openOccurrence(now), id: 7, title: '检查供水' }] })
    const waiting = within(await screen.findByRole('region', { name: '响过还没确认' }))
    expect(waiting.getAllByRole('article')).toHaveLength(1)
    expect(waiting.getByText(/响过，.*再提醒/)).toBeVisible()
    load.mockResolvedValue({ reminders: reminders(now), open: [] })
    await userEvent.click(waiting.getByRole('button', { name: '已收到：关火' }))
    expect(mutate).toHaveBeenCalledWith('/api/reminders/occurrences/9/acknowledge', 'POST', {})
    expect(await screen.findByText('“关火”已确认')).toBeVisible()
    expect(screen.queryByRole('region', { name: '响过还没确认' })).not.toBeInTheDocument()
  })
})

describe('writing a reminder', () => {
  it('opens the form at once when that is what was asked for, shows what was understood and saves that', async () => {
    const { mutate, previewReminder } = open('/#/reminders?new=1')
    const dialog = within(await screen.findByRole('dialog'))
    expect(window.location.hash).toBe('#/reminders')
    expect(dialog.getByRole('button', { name: '创建提醒' })).toBeDisabled()
    await userEvent.type(dialog.getByLabelText('什么时候，提醒什么'), '每周一 9 点 交周报')
    const understood = await dialog.findByRole('status', { name: '会这样提醒' })
    expect(understood).toHaveTextContent(/交周报每周一 09:00接下来：.*、.*、/)
    expect(previewReminder).toHaveBeenCalledOnce()
    await userEvent.click(dialog.getByRole('button', { name: '创建提醒' }))
    await waitFor(() => expect(mutate).toHaveBeenCalledOnce())
    // Read once more on saving: "半小时后" counts from then.
    expect(previewReminder).toHaveBeenCalledTimes(2)
    const [, , body] = mutate.mock.calls[0] as [string, string, Record<string, unknown>]
    expect(body).toMatchObject({ title: '交周报', rule: { kind: 'weekly', time: '09:00', days: [1] }, ack_enabled: false, enabled: true })
    expect(body).not.toHaveProperty('message')
  })

  it('says why a line is not understood and does not save it', async () => {
    const { previewReminder } = open('/#/reminders?new=1')
    previewReminder.mockRejectedValue(new ApiError('还没写要提醒什么事', 400))
    const dialog = within(await screen.findByRole('dialog'))
    await userEvent.type(dialog.getByLabelText('什么时候，提醒什么'), '每周一 9 点')
    expect(await dialog.findByText('还没写要提醒什么事')).toBeInTheDocument()
    expect(dialog.getByRole('button', { name: '创建提醒' })).toBeDisabled()
  })

  it('writes a saved reminder as one line and finds nothing to explain where the text only repeats it', () => {
    expect(reminderLine(heating)).toBe('12月29日 07:00 交供暖费')
    expect(reminderLine(vitamins)).toBe('每天 08:30 吃维生素')
    expect(reminderText(heating)).toBe('最后一天，网上可以交。')
    expect(reminderText(vitamins)).toBe('')
    expect(reminderText(birthday)).toBe('')
    expect(reminderDraft(report).enabled).toBe(true)
  })

  it('keeps the rule of a saved reminder when only its details change', async () => {
    const { mutate, previewReminder } = open('/#/reminders')
    await userEvent.click(await screen.findByRole('button', { name: '编辑提醒 妈妈生日' }))
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByRole('status', { name: '会这样提醒' })).toHaveTextContent('每年农历八月十五，提前 3 天 09:00')
    await userEvent.click(dialog.getByText('更多选项'))
    await userEvent.type(dialog.getByLabelText(/详细内容/), '订蛋糕')
    await userEvent.click(dialog.getByRole('button', { name: '保存修改' }))
    await waitFor(() => expect(mutate).toHaveBeenCalledOnce())
    expect(mutate).toHaveBeenCalledWith('/api/reminders', 'POST', expect.objectContaining({ id: 'rem_4', title: '妈妈生日', rule: birthday.rule, message: '订蛋糕' }))
    expect(previewReminder).not.toHaveBeenCalled()
  })
})

describe('managing reminders', () => {
  it('separates what is running from what is done, each with its rule in words', async () => {
    open('/#/reminders')
    expect(await screen.findByText('交供暖费')).toBeVisible()
    expect(screen.getByText('吃维生素')).toBeVisible()
    expect(screen.getByText(/每年农历八月十五，提前 3 天 09:00/)).toBeVisible()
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
