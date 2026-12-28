import { useEffect, useState } from 'react'
import { ArrowLeft, LayoutGrid, LogOut, RefreshCw, WifiOff } from 'lucide-react'
import type { StatusResponse } from '../shared/types'
import { useConsole } from '../shared/console'
import { useResource } from '../shared/resource'
import { goBack, useAddress, useRoute, useScrollPosition } from '../shared/router'
import { hrefTo, maintenancePages, pages, type PageId, type Route } from '../shared/routes'
import { Brand } from '../shared/ui/Brand'
import { ErrorBoundary } from '../shared/ui/ErrorBoundary'
import { Link } from '../shared/ui/Link'
import { icons } from './icons'
import { Page } from './Page'
import { followVersion } from './version'

const main: PageId[] = ['today', 'news', 'social', 'digests', 'weather', 'messages', 'reminders', 'maintenance']
const thumb: PageId[] = ['today', 'news', 'social', 'weather', 'maintenance']
/** The talk is the other side of the news, so it hangs below it in the menu. */
const under: Partial<Record<PageId, PageId>> = { social: 'news' }

/** The page one step up, for everything that is not in the menu itself. */
function parentOf({ page, item, query }: Route): PageId | null {
  if (item || query.get('source') || query.get('add')) return page
  return maintenancePages.includes(page) ? 'maintenance' : null
}

export function Shell({ name, hasUnsaved }: { name: string; hasUnsaved: () => boolean }) {
  const { api, cache, notify, signOut } = useConsole()
  const address = useAddress()
  const route = useRoute()
  useScrollPosition()
  const status = useResource<StatusResponse>('status', () => api.status(), { every: 60 })
  const [refreshing, setRefreshing] = useState(false)
  const version = status.data?.version || ''
  useEffect(() => { followVersion(version, hasUnsaved()) }, [address, hasUnsaved, status.at, version])
  useEffect(() => { document.title = `${pages[route.page].label} · EOS` }, [route.page])

  const refresh = async () => {
    setRefreshing(true)
    const complete = await cache.refresh()
    setRefreshing(false)
    if (complete) notify('已刷新')
    else notify('没有刷新成功，显示的还是之前的内容', 'error')
  }
  const parent = parentOf(route)
  const upkeep = route.page === 'maintenance' || maintenancePages.includes(route.page)
  const problems = status.data?.problems.length || 0
  const { label, subtitle } = pages[route.page]
  return <div className="app-shell">
    <aside className="sidebar"><Brand /><nav className="main-nav" aria-label="主导航">{main.map((page) => <MenuLink key={page} page={page} current={route.page === page} badge={page === 'maintenance' ? problems : 0} />)}
      {upkeep && <div className="sub-nav">{maintenancePages.map((page) => <MenuLink key={page} page={page} current={route.page === page} />)}</div>}</nav>
      <div className="sidebar-foot"><strong>{name}</strong><button onClick={signOut}><LogOut size={17} />退出登录</button></div></aside>
    <section className="workspace">
      <header className="topbar">
        {parent && <button className="icon-button back" aria-label="返回" onClick={() => goBack(hrefTo(parent))}><ArrowLeft size={20} /></button>}
        <div className="page-heading"><h1>{route.page === 'maintenance' ? <><span className="only-wide">维护</span><span className="only-narrow">更多</span></> : label}</h1>{!parent && <p>{subtitle}</p>}</div>
        {status.error && <span className="offline" role="status"><WifiOff size={16} />{status.error}</span>}
        <button className="icon-button" aria-label="刷新" disabled={refreshing} onClick={() => { void refresh() }}><RefreshCw className={refreshing ? 'spin' : ''} size={18} /></button>
      </header>
      <main className={`page-content page-${route.page}`}><ErrorBoundary page={address}><Page route={route} /></ErrorBoundary></main>
    </section>
    <nav className="bottom-bar" aria-label="底部导航">{thumb.map((page) => {
      const Icon = page === 'maintenance' ? LayoutGrid : icons[page]
      const current = page === 'maintenance' ? !thumb.slice(0, -1).includes(route.page) : route.page === page
      return <Link key={page} href={hrefTo(page)} aria-current={current ? 'page' : undefined}><Icon size={21} /><span>{page === 'maintenance' ? '更多' : pages[page].label}</span>{page === 'maintenance' && problems > 0 && <i aria-label={`${problems} 件事要处理`}>{problems}</i>}</Link>
    })}</nav>
  </div>
}

function MenuLink({ page, current, badge = 0 }: { page: PageId; current: boolean; badge?: number }) {
  const Icon = icons[page]
  return <Link className={under[page] ? 'under' : undefined} href={hrefTo(page)} aria-current={current ? 'page' : undefined}><Icon size={18} /><span>{pages[page].label}</span>{badge > 0 && <i aria-label={`${badge} 件事要处理`}>{badge}</i>}</Link>
}
