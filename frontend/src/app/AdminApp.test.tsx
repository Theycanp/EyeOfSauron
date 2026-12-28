import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as sample from '../testing/fixtures'
import AdminApp from './AdminApp'
import { followVersion } from './version'

const now = Math.floor(Date.now() / 1000)
const identity = { id: 1, username: 'owner', display_name: 'Owner', role: 'admin', permissions: ['read', 'settings:write'] }
type Reply = () => Response | Promise<Response>
const json = (body: unknown, status = 200): Reply => () => new Response(JSON.stringify(body), { status })

let answers: Record<string, Reply>
let asked: string[]

beforeEach(() => {
  asked = []
  answers = {
    '/api/auth/session': json({ user: identity }), '/api/status': json(sample.status(now)), '/api/today': json(sample.today(now)), '/api/alerts/1201': json(sample.newsAlert(now)),
    '/api/messages': json(sample.messagePage(now)), '/api/digests': json(sample.digestPage()), '/api/digests/daily%3A2026-12-27': json({ digest: sample.digest(now) }), '/api/weather': json(sample.weatherStatus('dry', now)),
  }
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined)
  vi.stubGlobal('ResizeObserver', class { observe() { /* nothing grows here */ } disconnect() { /* nothing to stop */ } })
  vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
    const path = (input as string).split('?')[0]!
    asked.push(path)
    return Promise.resolve((answers[path] || json({ error: 'not mocked' }, 404))())
  })
})
afterEach(() => { window.history.replaceState(null, '', '/'); vi.unstubAllGlobals(); sessionStorage.clear() })

const open = (address: string) => { window.history.replaceState(null, '', address); return render(<AdminApp />) }

describe('starting the console', () => {
  it('asks only for what the first page shows', async () => {
    open('/')
    expect(await screen.findByRole('region', { name: '推送给你的' })).toHaveTextContent('中美同意将贸易休战延长六个月')
    expect(new Set(asked)).toEqual(new Set(['/api/auth/session', '/api/status', '/api/today']))
  })

  it('opens a notification although other parts of the server fail', async () => {
    answers['/api/status'] = json({ error: 'busy' }, 503)
    answers['/api/config'] = json({ error: 'busy' }, 500)
    open('/events/1201')
    expect(await screen.findByRole('heading', { name: '中美同意将贸易休战延长六个月' })).toBeVisible()
  })

  it('shows the login form only when the server says that nobody is signed in', async () => {
    answers['/api/auth/session'] = json({ error: 'unauthorized' }, 401)
    open('/events/1201')
    expect(await screen.findByLabelText('用户名')).toBeVisible()
    answers['/api/auth/login'] = json({ user: identity })
    await userEvent.type(screen.getByLabelText('用户名'), 'owner')
    await userEvent.type(screen.getByLabelText('密码'), 'correct horse')
    await userEvent.click(screen.getByRole('button', { name: '登录' }))
    expect(await screen.findByRole('article', { name: '消息详情' })).toBeVisible()
  })

  it('says that the server is out of reach and opens by itself when it is back', async () => {
    answers['/api/auth/session'] = () => Promise.reject(new TypeError('Failed to fetch'))
    open('/')
    expect(await screen.findByRole('alert')).toHaveTextContent('连接不上服务器')
    expect(screen.queryByLabelText('用户名')).not.toBeInTheDocument()
    answers['/api/auth/session'] = json({ user: identity })
    act(() => { window.dispatchEvent(new Event('online')) })
    expect(await screen.findByRole('heading', { name: '今天' })).toBeVisible()
  })

  it('returns to the login form when the session ends', async () => {
    open('/')
    await screen.findByRole('heading', { name: '今天' })
    answers['/api/today'] = json({ error: 'unauthorized' }, 401)
    await userEvent.click(screen.getByRole('button', { name: '刷新' }))
    expect(await screen.findByLabelText('用户名')).toBeVisible()
  })
})

describe('moving around', () => {
  const menu = () => within(screen.getByRole('navigation', { name: '主导航' }))

  it('keeps the menu working when a page cannot show what it was sent', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    answers['/api/today'] = json({ generated_at: now })
    open('/')
    expect(await screen.findByText('这一页没能显示出来')).toBeVisible()
    await userEvent.click(menu().getByRole('link', { name: '日报' }))
    expect(await screen.findByText('共 60 期')).toBeVisible()
    expect(screen.queryByText('这一页没能显示出来')).not.toBeInTheDocument()
  })

  it('leaves an open item through the menu and closes it with the back gesture', async () => {
    open('/')
    await userEvent.click(within(await screen.findByRole('region', { name: '日报' })).getByRole('link', { name: /利雅得遭导弹袭击/ }))
    expect(await screen.findByRole('article', { name: '日报内容' })).toBeVisible()
    expect(window.location.pathname).toBe('/digests/daily%3A2026-12-27')
    await userEvent.click(menu().getByRole('link', { name: '日报' }))
    expect(await screen.findByText('共 60 期')).toBeVisible()
    expect(screen.queryByRole('article', { name: '日报内容' })).not.toBeInTheDocument()
    act(() => window.history.back())
    expect(await screen.findByRole('article', { name: '日报内容' })).toBeVisible()
  })

  it('refreshes the page on the screen, weather included, and admits a failure', async () => {
    open('/#/weather')
    await screen.findByRole('region', { name: '未来几天' })
    await userEvent.click(screen.getByRole('button', { name: '刷新' }))
    expect(await screen.findByText('已刷新')).toBeVisible()
    expect(asked.filter((path) => path === '/api/weather')).toHaveLength(2)
    answers['/api/weather'] = () => Promise.reject(new TypeError('Failed to fetch'))
    await userEvent.click(screen.getByRole('button', { name: '刷新' }))
    expect(await screen.findByText('没有刷新成功，显示的还是之前的内容')).toBeVisible()
    expect(screen.getByRole('region', { name: '未来几天' })).toBeVisible()
  })

  it('reads an opened message once and does not read it again while it is open', async () => {
    answers['/api/alerts/1199'] = json(sample.newsAlert(now))
    open('/events')
    await userEvent.click((await screen.findAllByRole('link', { name: /中美同意将贸易休战延长六个月/ }))[0]!)
    await waitFor(() => expect(asked.filter((path) => path.startsWith('/api/alerts/'))).toHaveLength(1))
    act(() => { document.dispatchEvent(new Event('visibilitychange')) })
    expect(asked.filter((path) => path.startsWith('/api/alerts/'))).toHaveLength(1)
  })
})

describe('following a release', () => {
  it('reloads once for a new version and never over unsaved input', () => {
    const reload = vi.fn()
    expect(followVersion('test', false, reload)).toBe(false)
    expect(followVersion('', false, reload)).toBe(false)
    expect(followVersion('0.33.0', true, reload)).toBe(false)
    const field = document.body.appendChild(document.createElement('input'))
    field.focus()
    expect(followVersion('0.33.0', false, reload)).toBe(false)
    field.remove()
    expect(followVersion('0.33.0', false, reload)).toBe(true)
    // The server may go on naming a version this build does not carry; that must not become a loop.
    expect(followVersion('0.33.0', false, reload)).toBe(false)
    expect(reload).toHaveBeenCalledOnce()
  })
})
