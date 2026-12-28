import { useState } from 'react'
import { ChevronRight, CloudSun, ExternalLink, FileText, Radar } from 'lucide-react'
import type { AlertDetailResponse, ContentFetchState } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { hrefTo, localHref, parseRoute, type PageId } from '../../shared/routes'
import { shortTime } from '../../shared/time'
import { Link } from '../../shared/ui/Link'
import { ResourceView } from '../../shared/ui/ResourceView'
import { EventContent } from '../news/EventContent'
import { WeatherForecast } from '../weather/WeatherForecast'
import { deliveryNote, saysTheSame } from './messageModel'

/** The page a tap on a notification opens. */
export function MessagePage({ id }: { id: string }) {
  const { api } = useConsole()
  const known = /^[1-9]\d{0,15}$/.test(id)
  const message = useResource(`message:${id}`, () => known ? api.alert(Number(id)) : Promise.reject(new Error('这条消息的地址不对')), { fresh: 60 })
  return <ResourceView resource={message} waiting="正在读取这条消息…">{(detail) => <MessageReader detail={detail}
    onVerdict={(verdict) => message.change((current) => current.event ? { ...current, event: { ...current.event, verdict } } : current)} />}</ResourceView>
}

function MessageReader({ detail, onVerdict }: { detail: AlertDetailResponse; onVerdict: Parameters<typeof EventContent>[0]['onVerdict'] }) {
  const { alert, event } = detail
  const note = deliveryNote(alert.status)
  const weather = alert.notification_category === 'weather' || Boolean(alert.rule_id?.startsWith('weather.'))
  const reason = event?.brief?.reason
  return <article className="reader" aria-label="消息详情">
    <h2 className="reader-title">{alert.title}</h2>
    <p className="reader-when">{shortTime(alert.delivered_at || alert.created_at)}{note && <span className="status-pill warning">{note}</span>}</p>
    {alert.message && alert.message !== alert.title && <p className="reader-text">{alert.message}</p>}
    {event ? <EventContent event={event} reason={reason && !saysTheSame(reason, alert.message) ? reason : null} doubtTold={/尚未得到证实|说法不一/.test(alert.message)} currentMessage={alert.id} onVerdict={onVerdict} />
      : detail.observation ? <OriginalReport detail={detail} /> : null}
    {weather ? <><WeatherForecast /><Link className="button subtle wide" href={hrefTo('weather')}><CloudSun size={17} />天气页</Link></> : !event && <Onward detail={detail} />}
  </article>
}

const leads: Partial<Record<PageId, string>> = { digests: '打开这期日报', reminders: '打开这条提醒' }

/** Where a message that is no news leads: the source that broke, the digest, the reminder. */
function Onward({ detail: { alert, incident } }: { detail: AlertDetailResponse }) {
  const source = alert.rule_id?.startsWith('system.source') ? incident?.source_ids?.[0] : undefined
  if (source) return <Link className="button subtle wide" href={hrefTo('sources', null, { source })}><Radar size={17} />看这个来源的情况</Link>
  const inside = localHref(alert.source_url, '')
  if (inside && inside !== '/') return <Link className="button subtle wide" href={inside}>{leads[parseRoute(inside).page] || '打开相关页面'}<ChevronRight size={17} /></Link>
  return null
}

const LONG = 600

function OriginalReport({ detail: { alert, observation, documents = [], content_fetch: fetch } }: { detail: AlertDetailResponse }) {
  const [whole, setWhole] = useState(false)
  if (!observation) return null
  const saved = documents.filter((item) => item.body.trim())
  const full = saved.find((item) => item.level === 'document' || item.level === 'full_text')
  const text = (full || saved.find((item) => item.level === 'excerpt'))?.body || observation.summary
  const url = observation.url || alert.source_url
  const shown = whole || text.length <= LONG ? text : `${text.slice(0, LONG)}…`
  return <section className="event-block" aria-label="原文"><h2>原文<small>{observation.publisher}，{shortTime(observation.published_at)}</small></h2>
    {observation.title !== alert.title && <h3>{observation.title}</h3>}
    {text && text !== alert.message && <p className="reader-text">{shown}</p>}
    {shown !== text && <button className="button subtle" onClick={() => setWhole(true)}><FileText size={16} />展开全文</button>}
    {!full && fetch && fetch.status !== 'completed' && <p className="quiet-note">{fetchNote(fetch)}</p>}
    {url && /^https?:/.test(url) && <a className="button subtle" href={url} target="_blank" rel="noreferrer"><ExternalLink size={16} />查看原文</a>}
  </section>
}

function fetchNote(fetch: ContentFetchState): string {
  if (['pending', 'leased', 'retry'].includes(fetch.status)) return '正文还没取到，过一会儿会自动再试。'
  if (['http_401', 'http_403'].includes(fetch.failure_kind || '')) return '原网站不让自动读取全文，请点下面的按钮去看。'
  return '没能取到全文，请点下面的按钮去看。'
}
