import { Newspaper, SlidersHorizontal } from 'lucide-react'
import type { NewsEvent, NewsEventSort } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useListing } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { navigate, useRoute } from '../../shared/router'
import { shortTime } from '../../shared/time'
import { Link } from '../../shared/ui/Link'
import { MoreButton } from '../../shared/ui/MoreButton'
import { ResourceView } from '../../shared/ui/ResourceView'
import { TalkedPill } from '../../shared/ui/TalkedPill'

const DEFAULT_HOURS = 28
const windows: Array<[number, string]> = [[DEFAULT_HOURS, '一天'], [72, '三天'], [168, '一周'], [720, '一个月']]
const orders: Array<[NewsEventSort, string]> = [['importance', '重要的在前'], ['newest', '最新的在前']]

function windowLabel(hours: number): string {
  return windows.find(([value]) => value === hours)?.[1] || `${hours} 小时`
}

export function NewsPage() {
  const { api } = useConsole()
  const { query } = useRoute()
  const asked = Number(query.get('hours'))
  const hours = Number.isInteger(asked) && asked >= 1 && asked <= 720 ? asked : DEFAULT_HOURS
  const sort: NewsEventSort = query.get('sort') === 'newest' ? 'newest' : 'importance'
  const listing = useListing<NewsEvent, string>(`news:${hours}:${sort}`, async (cursor) => {
    const { events = [], pagination } = await api.newsEvents({ hours, sort, cursor })
    const next = pagination?.has_more === false ? null : pagination?.next_cursor
    return { items: events, next: next ? String(next) : null }
  }, (event) => event.event_key)
  const show = (change: { hours?: number; sort?: NewsEventSort }) => {
    const next = { hours, sort, ...change }
    navigate(hrefTo('news', null, { hours: next.hours === DEFAULT_HOURS ? null : next.hours, sort: next.sort === 'importance' ? null : next.sort }), { replace: true })
  }
  return <>
    <details className="filters"><summary><SlidersHorizontal size={16} />过去{windowLabel(hours)}，{orders.find(([value]) => value === sort)?.[1]}</summary>
      <div className="segmented" role="group" aria-label="时间范围">{windows.map(([value, label]) => <button key={value} aria-pressed={hours === value} onClick={() => show({ hours: value })}>{label}</button>)}</div>
      <div className="segmented" role="group" aria-label="排序">{orders.map(([value, label]) => <button key={value} aria-pressed={sort === value} onClick={() => show({ sort: value })}>{label}</button>)}</div>
    </details>
    <ResourceView resource={listing} waiting="正在读取新闻…">{({ items }) => items.length ? <>
      <ul className="read-list panel" aria-label="新闻">{items.map((event) => <NewsRow key={event.event_key} event={event} />)}</ul>
      <MoreButton listing={listing} />
    </> : <section className="empty-state"><div className="empty-icon"><Newspaper size={29} /></div><h3>这段时间没有新闻</h3><p>可以在上面换一个更长的时间范围。</p></section>}</ResourceView>
  </>
}

function NewsRow({ event }: { event: NewsEvent }) {
  const reason = event.insight?.reason_zh || event.summary
  return <li><Link className="read-row" href={hrefTo('news', event.event_key)}>
    <strong>{event.insight?.headline_zh || event.title}</strong>
    {reason && <p>{reason}</p>}
    <small><time>{shortTime(event.last_seen_at)}</time>{event.independent_source_count > 1 && <span>{event.independent_source_count} 家媒体</span>}{event.insight?.pushed_at && <span className="status-pill info">推送过</span>}{event.talked && <TalkedPill />}</small>
  </Link></li>
}
