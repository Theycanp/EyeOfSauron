import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from './api'
import { useListing, useResource } from './resource'
import { ResourceView } from './ui/ResourceView'
import { MoreButton } from './ui/MoreButton'
import { renderPage } from '../testing/renderPage'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((accept) => { resolve = accept })
  return { promise, resolve }
}

function Topics({ hours, load, every }: { hours: number; load: (hours: number) => Promise<{ text: string }>; every?: number }) {
  const topics = useResource(`topics:${hours}`, () => load(hours), { every })
  return <><ResourceView resource={topics}>{(data) => <p>{data.text}</p>}</ResourceView><button onClick={() => { void topics.reload() }}>再读</button><button onClick={() => topics.change(() => ({ text: '自己改的' }))}>改</button></>
}

function returnToTab() { act(() => { document.dispatchEvent(new Event('visibilitychange')) }) }

afterEach(() => vi.useRealTimers())

describe('useResource', () => {
  it('never shows the answer to a question that is no longer asked', async () => {
    const week = deferred<{ text: string }>()
    const day = deferred<{ text: string }>()
    const load = vi.fn((hours: number) => hours === 168 ? week.promise : day.promise)
    const { show } = renderPage(<Topics hours={168} load={load} />, {})
    show(<Topics hours={24} load={load} />)
    act(() => day.resolve({ text: '今天的话题' }))
    expect(await screen.findByText('今天的话题')).toBeVisible()
    await act(async () => { week.resolve({ text: '一周的话题' }); await week.promise })
    expect(screen.queryByText('一周的话题')).not.toBeInTheDocument()
    expect(screen.getByText('今天的话题')).toBeVisible()
  })

  it('drops an older answer to the same question', async () => {
    const first = deferred<{ text: string }>()
    const load = vi.fn().mockReturnValueOnce(first.promise).mockResolvedValueOnce({ text: '新的' })
    renderPage(<Topics hours={24} load={load} />, {})
    await userEvent.click(screen.getByRole('button', { name: '再读' }))
    expect(await screen.findByText('新的')).toBeVisible()
    await act(async () => { first.resolve({ text: '旧的' }); await first.promise })
    expect(screen.queryByText('旧的')).not.toBeInTheDocument()
  })

  it('keeps what was read before with its time, and clears the error on the next success', async () => {
    const load = vi.fn().mockResolvedValueOnce({ text: '保留的内容' }).mockRejectedValueOnce(new ApiError('网络不通', 0, 'network')).mockResolvedValueOnce({ text: '新内容' })
    renderPage(<Topics hours={24} load={load} />, {})
    expect(await screen.findByText('保留的内容')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: '再读' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/网络不通，显示的是 \d\d:\d\d 的内容/)
    expect(screen.getByText('保留的内容')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByText('新内容')).toBeVisible()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('reads again on returning to the tab once the data has aged, and at the given pace', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    const load = vi.fn().mockResolvedValue({ text: 'x' })
    renderPage(<Topics hours={24} load={load} every={300} />, {})
    await waitFor(() => expect(screen.getByText('x')).toBeVisible())
    returnToTab()
    expect(load).toHaveBeenCalledTimes(1)
    vi.setSystemTime(Date.now() + 5 * 3600_000)
    returnToTab()
    expect(load).toHaveBeenCalledTimes(2)
    await act(() => vi.advanceTimersByTimeAsync(300_000))
    expect(load).toHaveBeenCalledTimes(3)
  })

  it('asks once when two parts of a page want the same', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    const load = vi.fn().mockResolvedValue({ text: 'x' })
    renderPage(<><Topics hours={24} load={load} every={300} /><Topics hours={24} load={load} every={300} /></>, {})
    await waitFor(() => expect(screen.getAllByText('x')).toHaveLength(2))
    expect(load).toHaveBeenCalledTimes(1)
    await act(() => vi.advanceTimersByTimeAsync(300_000))
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('does not undo a local change with an answer that was asked for before it', async () => {
    const late = deferred<{ text: string }>()
    const load = vi.fn().mockResolvedValueOnce({ text: '原来的' }).mockReturnValueOnce(late.promise)
    renderPage(<Topics hours={24} load={load} />, {})
    await screen.findByText('原来的')
    await userEvent.click(screen.getByRole('button', { name: '再读' }))
    await userEvent.click(screen.getByRole('button', { name: '改' }))
    await act(async () => { late.resolve({ text: '迟到的' }); await late.promise })
    expect(screen.getByText('自己改的')).toBeVisible()
  })

  it('refreshes what is on the screen and tells whether all of it arrived', async () => {
    const load = vi.fn().mockResolvedValueOnce({ text: '一' }).mockResolvedValueOnce({ text: '二' }).mockRejectedValueOnce(new Error('坏了'))
    const { console } = renderPage(<Topics hours={24} load={load} />, {})
    await screen.findByText('一')
    let complete = false
    await act(async () => { complete = await console.cache.refresh() })
    expect(complete).toBe(true)
    expect(screen.getByText('二')).toBeVisible()
    await act(async () => { complete = await console.cache.refresh() })
    expect(complete).toBe(false)
  })
})

function Numbers({ load }: { load: (cursor: number | null) => Promise<{ items: number[]; next: number | null }> }) {
  const listing = useListing<number, number>('numbers', load, (item) => item)
  return <ResourceView resource={listing}>{({ items }) => <><p>{items.join(' ')}</p><MoreButton listing={listing} /></>}</ResourceView>
}

describe('useListing', () => {
  it('grows page by page without repeating items and offers a failed page again', async () => {
    const load = vi.fn().mockResolvedValueOnce({ items: [9, 8], next: 8 }).mockRejectedValueOnce(new Error('网络不通')).mockResolvedValueOnce({ items: [8, 7], next: null })
    renderPage(<Numbers load={load} />, {})
    await userEvent.click(await screen.findByRole('button', { name: '更早的' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('网络不通')
    expect(screen.getByText('9 8')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: '更早的' }))
    expect(await screen.findByText('9 8 7')).toBeVisible()
    expect(load).toHaveBeenLastCalledWith(8)
    expect(screen.queryByRole('button', { name: '更早的' })).not.toBeInTheDocument()
  })

  it('does not shorten a list the reader has unfolded when the tab returns', async () => {
    const load = vi.fn().mockResolvedValueOnce({ items: [9, 8], next: 8 }).mockResolvedValue({ items: [7], next: null })
    renderPage(<Numbers load={load} />, {})
    await userEvent.click(await screen.findByRole('button', { name: '更早的' }))
    await screen.findByText('9 8 7')
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(Date.now() + 3600_000)
    returnToTab()
    expect(load).toHaveBeenCalledTimes(2)
  })
})
