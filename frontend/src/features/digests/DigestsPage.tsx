import { FileText } from 'lucide-react'
import type { DigestKind, DigestSummary } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useListing } from '../../shared/resource'
import { useRoute } from '../../shared/router'
import { hrefTo } from '../../shared/routes'
import { Link } from '../../shared/ui/Link'
import { MoreButton } from '../../shared/ui/MoreButton'
import { ResourceView } from '../../shared/ui/ResourceView'
import { Issues } from './IssuePicker'
import { issueName, kinds } from './issues'

export function DigestsPage() {
  const asked = useRoute().query.get('kind')
  const [kind, name] = kinds.find(([id]) => id === asked) || kinds[0]!
  return <Issues kind={kind}><IssueList key={kind} kind={kind} name={name} /></Issues>
}

function IssueList({ kind, name }: { kind: DigestKind; name: string }) {
  const { api } = useConsole()
  const listing = useListing<DigestSummary, string>(kind === 'daily' ? 'digests' : `digests:${kind}`, async (before) => {
    const page = await api.digests(before, kind)
    return { items: page.items, next: page.next_before, total: page.total }
  }, (digest) => digest.digest_key)
  return <ResourceView resource={listing} waiting={`正在读取${name}…`}>{({ items, total }) => items.length ? <>
    {total !== null && <p className="result-count">共 {total} 期</p>}
    <ul className="read-list panel" aria-label={name}>{items.map((digest) => <li key={digest.digest_key}><Link className="read-row digest-row" href={hrefTo('digests', digest.digest_key)}>
      <strong>{issueName({ kind, date: digest.date })}</strong>
      {digest.headlines.length ? <ol>{digest.headlines.slice(0, 3).map((headline) => <li key={headline}>{headline}</li>)}</ol> : <p>{digest.title}</p>}
    </Link></li>)}</ul>
    <MoreButton listing={listing} />
  </> : <section className="empty-state"><div className="empty-icon"><FileText size={29} /></div><h3>还没有{name}</h3><p>第一期出来后就在这里。</p></section>}</ResourceView>
}
