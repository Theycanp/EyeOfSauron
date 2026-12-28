import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../shared/api'
import type { ConfigResponse } from '../../shared/types'
import { config } from '../../testing/fixtures'
import { renderPage } from '../../testing/renderPage'
import { SettingsPage } from './SettingsPage'

const now = Math.floor(Date.now() / 1000)

function open(data: ConfigResponse = config(now), options: { canWrite?: boolean } = {}) {
  const calls = { config: vi.fn().mockResolvedValue(data), configMutate: vi.fn().mockResolvedValue({ revision: 28 }), revisions: vi.fn().mockResolvedValue({ revisions: [{ revision: 27, reason: '现在', actor: 'owner' }, { revision: 26, reason: '以前', actor: 'owner' }] }) }
  return { ...calls, ...renderPage(<SettingsPage />, calls, options) }
}
const part = async (name: string) => within(await screen.findByRole('region', { name }))

describe('SettingsPage', () => {
  it('changes one value without touching any other, least of all the regions', async () => {
    const { configMutate } = open()
    await userEvent.click(await screen.findByText('接口、历史和高级设置'))
    const card = await part('AI 接口')
    await userEvent.clear(card.getByLabelText('最多等几秒'))
    await userEvent.type(card.getByLabelText('最多等几秒'), '46')
    await userEvent.click(card.getByRole('button', { name: '保存接口设置' }))
    await waitFor(() => expect(configMutate).toHaveBeenCalledOnce())
    expect(configMutate).toHaveBeenCalledWith('/api/analysis', 'POST', 27, { ...config(now).managed.analysis, timeout_seconds: 46 })
  })

  it('shows exactly the regions that are stored, and the defaults only when there are none', async () => {
    const { unmount } = open()
    const stored = await part('更关心哪里')
    expect(stored.getAllByRole('spinbutton')).toHaveLength(6)
    expect(stored.queryByLabelText('日本')).not.toBeInTheDocument()
    unmount()
    const empty = config(now)
    empty.managed.analysis = { enabled: true }
    open(empty)
    expect((await part('更关心哪里')).getByLabelText('南美')).toHaveValue(2)
  })

  it('keeps the draft and its revision when saving is refused', async () => {
    const { config: load, configMutate, console } = open()
    const digest = await part('日报')
    await userEvent.clear(digest.getByLabelText(/最多多少条/))
    await userEvent.type(digest.getByLabelText(/最多多少条/), '30')
    load.mockResolvedValue({ ...config(now), revision: { revision: 31 } })
    await console.cache.entry('config').reload()
    expect(await digest.findByText(/刚在别处改过/)).toBeVisible()
    configMutate.mockRejectedValue(new ApiError('配置已在别处修改。请先刷新数据，核对后再改一次。', 409, 'revision_conflict'))
    await userEvent.click(digest.getByRole('button', { name: '保存日报设置' }))
    expect(configMutate).toHaveBeenCalledWith('/api/digest-config', 'POST', 27, expect.objectContaining({ item_limit: 30, prompt_id: 'digest', observation_limit: 5000 }))
    expect(await digest.findByText(/配置已在别处修改/)).toBeVisible()
    expect(digest.getByLabelText(/最多多少条/)).toHaveValue(30)
    await userEvent.click(digest.getByRole('button', { name: '放弃修改' }))
    expect(digest.getByLabelText(/最多多少条/)).toHaveValue(50)
  })

  it('asks for the name of a variable, never for the secret', async () => {
    open()
    await userEvent.click(await screen.findByText('接口、历史和高级设置'))
    expect(screen.getByText('只填变量名，不要填密钥本身。')).toBeInTheDocument()
  })

  it('restores an earlier revision after asking', async () => {
    const { configMutate, console } = open()
    await userEvent.click(await screen.findByText('接口、历史和高级设置'))
    await userEvent.click(await screen.findByRole('button', { name: '恢复' }))
    expect(console.confirm).toHaveBeenCalledWith(expect.objectContaining({ title: '恢复到第 26 版？' }))
    await waitFor(() => expect(configMutate).toHaveBeenCalledWith('/api/revisions/26/rollback', 'POST', 27, {}))
  })

  it('explains broken JSON before anything is sent', async () => {
    const { configMutate } = open()
    await userEvent.click(await screen.findByText('接口、历史和高级设置'))
    const card = await part('高级 JSON')
    await userEvent.click(card.getByRole('button', { name: '放一个例子进来' }))
    await userEvent.type(card.getByLabelText('JSON'), 'x')
    await userEvent.click(card.getByRole('button', { name: '保存 JSON' }))
    expect(await card.findByRole('alert')).toHaveTextContent('这不是完整的 JSON')
    expect(configMutate).not.toHaveBeenCalled()
  })

  it('is read-only for viewers', async () => {
    open(undefined, { canWrite: false })
    expect((await part('日报')).getByLabelText('生成时间')).toBeDisabled()
    expect((await part('更关心哪里')).getByLabelText('东亚')).toBeDisabled()
  })
})
