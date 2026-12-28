import { describe, expect, it } from 'vitest'
import { hrefTo, localHref, pages, parseRoute, type PageId } from './routes'

const read = (address: string) => { const { page, item, query } = parseRoute(address); return [page, item, Object.fromEntries(query)] }

describe('addresses', () => {
  it('understands every link that was ever sent in a notification', () => {
    expect(read('/events/1201')).toEqual(['messages', '1201', {}])
    expect(read('/digests/daily%3A2026-12-27')).toEqual(['digests', 'daily:2026-12-27', {}])
    expect(read('/#/reminders?occurrence=7')).toEqual(['reminders', null, { occurrence: '7' }])
    expect(read('/#/weather')).toEqual(['weather', null, {}])
    expect(read('https://eos.example.com/news/936c00c7')).toEqual(['news', '936c00c7', {}])
  })

  it('still opens the pages of the former console', () => {
    const former: Record<string, PageId> = {
      overview: 'today', reminders: 'reminders', weather: 'weather', sources: 'sources', events: 'messages', 'daily-events': 'news', social: 'social', attention: 'attention', ai: 'ai',
      digests: 'digests', 'source-quality': 'sources', users: 'users', notifications: 'notifications', settings: 'settings',
    }
    for (const [hash, page] of Object.entries(former)) expect(read(`/#/${hash}`)[0]).toBe(page)
    expect(read('/daily-events?hours=48&sort=importance')).toEqual(['news', null, { hours: '48', sort: 'importance' }])
  })

  it('opens the first page for anything unknown and survives broken escapes', () => {
    expect(read('/')).toEqual(['today', null, {}])
    expect(read('/#/no-such-page')[0]).toBe('today')
    expect(read('/digests/%E0%A4%A')).toEqual(['digests', '%E0%A4%A', {}])
    expect(read('/digests/daily%3A2026-12-27#item-3')).toEqual(['digests', 'daily:2026-12-27', {}])
  })

  it('writes addresses it can read back', () => {
    for (const page of Object.keys(pages) as PageId[]) expect(read(hrefTo(page))).toEqual([page, null, {}])
    expect(hrefTo('digests', 'daily:2026-12-27')).toBe('/digests/daily%3A2026-12-27')
    expect(hrefTo('sources', null, { source: 'ft_world', add: null })).toBe('/#/sources?source=ft_world')
    expect(read(hrefTo('messages', null, { category: 'weather', q: '' }))).toEqual(['messages', null, { category: 'weather' }])
  })

  it('keeps links that come with data inside the console', () => {
    expect(localHref('/events/7', '/')).toBe('/events/7')
    expect(localHref(`${window.location.origin}/#/weather`, '/')).toBe('/#/weather')
    for (const foreign of ['https://example.com/x', '//example.com/x', 'javascript:alert(1)', '', null, undefined]) expect(localHref(foreign, '/fallback')).toBe('/fallback')
  })
})
