/** Every page of the console. The address alone decides which page and which item is shown. */
export const pages = {
  today: { path: '/', label: '今天', subtitle: '值得知道的事', also: ['overview'] },
  news: { path: '/news', label: '新闻', subtitle: '发生了什么，按有多重要排', also: ['daily-events'] },
  social: { path: '/#/social', label: '社会热点', subtitle: '大家在议论什么，按有多受关注排', also: [] },
  digests: { path: '/digests', label: '日报', subtitle: '每晚一份，新闻和热点合在一起', also: [] },
  weather: { path: '/#/weather', label: '天气', subtitle: '接下来几天怎么准备', also: [] },
  messages: { path: '/events', label: '消息', subtitle: '发到手机上的每一条', also: [] },
  reminders: { path: '/#/reminders', label: '提醒', subtitle: '到时间叫你', also: [] },
  maintenance: { path: '/#/maintenance', label: '维护', subtitle: '系统怎么运行', also: ['more'] },
  attention: { path: '/#/attention', label: '推送策略', subtitle: '什么值得打断你，以及为什么', also: [] },
  ai: { path: '/#/ai', label: 'AI 模型', subtitle: '谁来判断、备用是谁、花了多少', also: [] },
  sources: { path: '/#/sources', label: '监测来源', subtitle: '从哪里收集，各贡献了什么', also: ['source-quality'] },
  notifications: { path: '/#/notifications', label: '通知主题', subtitle: '哪类消息发到哪里，哪些没送达', also: ['outbox'] },
  'digest-runs': { path: '/#/digest-runs', label: '日报运行', subtitle: '每期日报是怎么生成的', also: [] },
  'add-event': { path: '/#/add-event', label: '添加事件', subtitle: '手工发一条消息', also: [] },
  settings: { path: '/#/settings', label: '设置', subtitle: '日报、地区、外观和安装', also: [] },
  users: { path: '/#/users', label: '用户', subtitle: '账户和登录记录', also: [] },
} as const satisfies Record<string, { path: string; label: string; subtitle: string; also: readonly string[] }>

export type PageId = keyof typeof pages
export interface Route { page: PageId; item: string | null; query: URLSearchParams }

const ids = Object.keys(pages) as PageId[]
export const maintenancePages: PageId[] = ['attention', 'ai', 'sources', 'notifications', 'digest-runs', 'add-event', 'settings', 'users']

/** Pages that hold items, by the first part of their address. `/daily-events` is the old name of the news. */
const folders: Record<string, PageId> = { digests: 'digests', news: 'news', events: 'messages', 'daily-events': 'news' }

function named(name: string): PageId | undefined {
  return folders[name] || ids.find((id) => id === name || (pages[id].also as readonly string[]).includes(name))
}

function readable(part: string): string {
  try { return decodeURIComponent(part) } catch { return part }
}

/** Understands the present addresses and every one that was ever sent in a notification. */
export function parseRoute(address: string): Route {
  const url = new URL(address, 'https://console.invalid')
  if (url.hash.startsWith('#/')) {
    const [name = '', query = ''] = url.hash.slice(2).split('?')
    const page = named(name)
    if (page) return { page, item: null, query: new URLSearchParams(query) }
  }
  const [folder = '', item = ''] = url.pathname.split('/').filter(Boolean)
  return { page: folders[folder] || 'today', item: folders[folder] && item ? readable(item) : null, query: url.searchParams }
}

export function hrefTo(page: PageId, item?: string | number | null, query?: Record<string, string | number | null | undefined>): string {
  const path = item === undefined || item === null ? pages[page].path : `${pages[page].path}/${encodeURIComponent(item)}`
  const given = Object.entries(query || {}).flatMap(([name, value]) => value === undefined || value === null || value === '' ? [] : [[name, String(value)]])
  return given.length ? `${path}?${new URLSearchParams(given)}` : path
}

/** Links that come with data may only lead into this console. */
export function localHref(href: string | null | undefined, otherwise: string): string {
  if (!href) return otherwise
  try {
    const url = new URL(href, window.location.origin)
    return url.origin === window.location.origin ? `${url.pathname}${url.search}${url.hash}` : otherwise
  } catch { return otherwise }
}
