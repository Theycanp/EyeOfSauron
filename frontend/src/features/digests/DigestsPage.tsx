import { FileText } from 'lucide-react'
import type { DigestSummary } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useListing } from '../../shared/resource'
import { hrefTo } from '../../shared/routes'
import { dateHeading } from '../../shared/time'
import { Link } from '../../shared/ui/Link'
import { MoreButton } from '../../shared/ui/MoreButton'
import { ResourceView } from '../../shared/ui/ResourceView'

export function DigestsPage() {
  const { api } = useConsole()
  const listing = useListing<DigestSummary, string>('digests', async (before) => {
    const page = await api.digests(before)
    return { items: page.items, next: page.next_before, total: page.total }
  }, (digest) => digest.digest_key)
  return <ResourceView resource={listing} waiting="正在读取日报…">{({ items, total }) => items.length ? <>
    {total !== null && <p className="result-count">共 {total} 期</p>}
    <ul className="read-list panel" aria-label="日报">{items.map((digest) => <li key={digest.digest_key}><Link className="read-row digest-row" href={hrefTo('digests', digest.digest_key)}>
      <strong>{dateHeading(digest.date)}</strong>
      {digest.headlines.length ? <ol>{digest.headlines.slice(0, 3).map((headline) => <li key={headline}>{headline}</li>)}</ol> : <p>{digest.title}</p>}
    </Link></li>)}</ul>
    <MoreButton listing={listing} />
  </> : <section className="empty-state"><div className="empty-icon"><FileText size={29} /></div><h3>还没有日报</h3><p>每天晚上生成一期，第一期出来后就在这里。</p></section>}</ResourceView>
}
