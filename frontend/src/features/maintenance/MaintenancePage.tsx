import { ChevronRight, CircleCheck, LogOut } from 'lucide-react'
import type { StatusResponse } from '../../shared/types'
import { icons } from '../../app/icons'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo, maintenancePages, pages, type PageId } from '../../shared/routes'
import { relativeTime } from '../../shared/time'
import { Link } from '../../shared/ui/Link'
import { ResourceView } from '../../shared/ui/ResourceView'
import { ProblemList } from '../today/ProblemList'

/** On a phone also the way to the pages that have no place in the bottom bar. */
export function MaintenancePage() {
  const { api, can, signOut } = useConsole()
  const status = useResource<StatusResponse>('status', () => api.status())
  const list = (ids: PageId[]) => <ul className="read-list panel">{ids.map((id) => { const Icon = icons[id]; return <li key={id}><Link className="read-row menu-row" href={hrefTo(id)}><Icon size={20} /><span><strong>{pages[id].label}</strong><small>{pages[id].subtitle}</small></span><ChevronRight size={17} /></Link></li> })}</ul>
  return <div className="page-stack">
    <nav className="only-narrow" aria-label="其他页面">{list(['digests', 'messages', 'reminders'])}</nav>
    <ResourceView resource={status} waiting="正在读取运行情况…">{(data) => <section aria-label="运行情况">
      {data.problems.length ? <ProblemList problems={data.problems} /> : <p className="all-well"><CircleCheck size={18} />一切正常</p>}
      <p className="quiet-note">{data.counts.sources} 个来源在用{data.counts.failing ? `，${data.counts.failing} 个取不到` : ''}{data.counts.pending ? `，${data.counts.pending} 条消息等着发` : ''}。{data.engine.heartbeat_age_seconds !== null && `收集程序${relativeTime(data.now - data.engine.heartbeat_age_seconds, data.now)}有动静`}{data.version && `，版本 ${data.version}`}。</p>
    </section>}</ResourceView>
    <nav aria-label="维护"><h2 className="day-heading only-narrow">维护</h2>{list(maintenancePages.filter((id) => id !== 'users' || can('users:manage')))}</nav>
    <button className="button subtle only-narrow" onClick={signOut}><LogOut size={17} />退出登录</button>
  </div>
}
