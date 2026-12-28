import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { ResourceView } from '../../shared/ui/ResourceView'
import { EventContent } from './EventContent'

export function EventPage({ eventKey }: { eventKey: string }) {
  const { api } = useConsole()
  const event = useResource(`event:${eventKey}`, () => api.newsEvent(eventKey), { fresh: 60 })
  return <ResourceView resource={event} waiting="正在读取这件事…">{(data) => <article className="reader" aria-label="新闻详情">
    <h2 className="reader-title">{data.brief?.headline || data.title}</h2>
    {data.brief && !/\p{Script=Han}/u.test(data.title) && <p className="reader-original">{data.title}</p>}
    <EventContent event={data} reason={data.brief?.reason} onVerdict={(verdict) => event.change((current) => ({ ...current, verdict }))} />
  </article>}</ResourceView>
}
