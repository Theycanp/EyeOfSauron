import { expect, type Page, type Route } from '@playwright/test'
import * as sample from '../src/testing/fixtures'

export const now = () => Math.floor(Date.now() / 1000)

const PIXEL = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64')

const user = {
  id: 1, username: 'owner', display_name: 'Owner', role: 'admin',
  permissions: ['read', 'sources:write', 'reminders:write', 'events:write', 'quality:write', 'operations:write', 'settings:write', 'users:manage'],
}

export type Answers = Record<string, unknown>

/** Serves the whole API from memory. Nothing outside the page's own server is ever contacted. */
export async function mockApi(page: Page, { signedIn = true, answers = {} }: { signedIn?: boolean; answers?: Answers } = {}) {
  let authenticated = signedIn
  const strangers: string[] = []
  await page.route((url) => url.hostname !== '127.0.0.1', (route) => {
    const url = route.request().url()
    if (url.startsWith('https://tile.openstreetmap.org/')) return route.fulfill({ contentType: 'image/png', body: PIXEL })
    strangers.push(url)
    return route.abort()
  })
  await page.route('**/api/**', async (route: Route) => {
    const url = new URL(route.request().url())
    const path = decodeURIComponent(url.pathname)
    const at = now()
    if (path === '/api/auth/login') { authenticated = true; return route.fulfill({ json: { user } }) }
    if (path === '/api/auth/logout') { authenticated = false; return route.fulfill({ json: { logged_out: true } }) }
    if (!authenticated) return route.fulfill({ status: 401, json: { error: 'unauthorized' } })
    if (path === '/api/auth/session') return route.fulfill({ json: { user } })
    if (path in answers) return route.fulfill({ json: answers[path] })
    if (path === '/api/reminders/preview') return route.fulfill({ json: { preview: sample.reminderPreview(at) } })
    if (route.request().method() !== 'GET') return route.fulfill({ status: 404, json: { error: `not mocked: ${path}` } })
    const before = url.searchParams.get('before_id')
    const known: Answers = {
      '/api/status': sample.status(at, { version: '' }),
      '/api/today': sample.today(at),
      '/api/messages': sample.messagePage(at, before ? Number(before) : null),
      '/api/alerts/1201': sample.newsAlert(at), '/api/alerts/1198': sample.weatherAlert(at), '/api/alerts/1199': sample.sourceAlert(at),
      '/api/news-events': { events: sample.newsEvents(at), pagination: { next_cursor: null, has_more: false } },
      '/api/news-events/truce': sample.eventDetail(at),
      '/api/news-events/truce-first': sample.eventDetail(at, { event_key: 'truce-first', title: 'US and China Announce Truce', brief: null, pushed: [] }),
      '/api/digest-dates': { dates: sample.digestDates() },
      '/api/digests': sample.digestPage(url.searchParams.get('before')), '/api/digests/daily:2026-12-27': { digest: sample.digest(at) },
      '/api/reviews': { settings: { weekly: true, monthly: false } }, '/api/reviews/weekly:2026-12-27': { review: sample.review(at) },
      '/api/reviews/weekly:2026-12-20': { review: sample.review(at, { digest_key: 'weekly:2026-12-20', written: false, points: [], market: '', watch: [], evidence: {}, lead: 'AI 暂时用不了，先列出这段时间最重要的事，写好后再发给你。' }) },
      '/api/social': sample.social(at, Number(url.searchParams.get('hours'))),
      '/api/weather': sample.weatherStatus('snow', at),
      '/api/weather/providers': { subscription_id: 'home', policies: [] },
      '/api/reminders': { reminders: sample.reminders(at), open: [sample.openOccurrence(at)] },
      '/api/config': sample.config(at), '/api/source-report': sample.sourceReport(at), '/api/news-catalog': { sources: sample.catalog() },
      '/api/revisions': { revisions: Array.from({ length: 12 }, (_, index) => ({ revision: 27 - index, actor: 'owner', reason: 'source bundle saved', created_at: at - index * 90_000 })) },
      '/api/outbox': { alerts: [], pagination: { next_cursor: null } },
    }
    if (path in known) return route.fulfill({ json: known[path] })
    return route.fulfill({ status: 404, json: { error: `not mocked: ${path}` } })
  })
  return { strangers }
}

/** What must hold on every page: nothing runs off the side, nothing is too small to read or to press. */
export async function expectReadable(page: Page) {
  const faults = await page.evaluate(() => {
    const found: string[] = []
    const width = document.documentElement.clientWidth
    if (document.documentElement.scrollWidth > width) found.push(`page is ${document.documentElement.scrollWidth - width}px too wide`)
    const visible = (node: Element) => node.checkVisibility({ visibilityProperty: true, opacityProperty: true }) && node.getBoundingClientRect().width > 1
    const name = (node: Element) => `${node.tagName.toLowerCase()}.${typeof node.className === 'string' ? node.className : ''} "${(node.textContent || node.getAttribute('aria-label') || '').trim().slice(0, 24)}"`
    for (const node of document.querySelectorAll('body *')) {
      if (!visible(node)) continue
      const own = [...node.childNodes].some((child) => child.nodeType === Node.TEXT_NODE && child.textContent?.trim())
      if (!own) continue
      let size = parseFloat(getComputedStyle(node).fontSize)
      const drawing = node instanceof SVGElement ? node.ownerSVGElement : null
      if (drawing) size *= drawing.getBoundingClientRect().width / drawing.viewBox.baseVal.width
      if (size < 11.9) found.push(`${size.toFixed(1)}px text: ${name(node)}`)
    }
    if (width <= 900) for (const node of document.querySelectorAll('button, select, input:not([type=checkbox]):not([type=radio]), summary, nav a, a.button, .read-row, .icon-button')) {
      if (!visible(node) || node.closest('.leaflet-container, .sr-only')) continue
      const box = node.getBoundingClientRect()
      if (box.height < 43.5) found.push(`${box.height.toFixed(0)}px high: ${name(node)}`)
    }
    return [...new Set(found)]
  })
  expect(faults).toEqual([])
}
