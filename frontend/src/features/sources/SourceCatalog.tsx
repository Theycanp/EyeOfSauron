import { useState } from 'react'
import { ExternalLink, Plus, Search } from 'lucide-react'
import type { ManagedSource, NewsCatalogEntry, NewsCatalogFeed, SourceKind } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useResource } from '../../shared/resource'
import { ResourceView } from '../../shared/ui/ResourceView'
import { otherKinds, providerRegistry, usualKinds } from './providers'
import { catalogAccess } from './sourceModel'

/** Everything that can be added: checked feeds from the catalogue first, then an address of one's own. */
export function SourceCatalog({ sources, known, onFeed, onKind }: { sources: ManagedSource[]; known: Set<string>; onFeed: (entry: NewsCatalogEntry, feed: NewsCatalogFeed) => void; onKind: (kind: SourceKind) => void }) {
  const { api, can } = useConsole()
  const catalog = useResource('catalog', async () => (await api.newsCatalog()).sources || [], { fresh: 3600 })
  const [query, setQuery] = useState('')
  const needle = query.trim().toLowerCase()
  const locked = !can('sources:write')
  const added = (entry: NewsCatalogEntry, feed: NewsCatalogFeed) => known.has(`${entry.id}_${feed.id}`) || sources.some((source) => source.settings?.catalog_entry === entry.id && source.settings?.catalog_feed === feed.id)
  const kindButtons = (kinds: SourceKind[]) => <div className="kind-buttons">{kinds.map((kind) => { const { icon: Icon, label, description } = providerRegistry[kind]; return <button key={kind} className="kind-button" disabled={locked} onClick={() => onKind(kind)}><Icon size={20} /><span><strong>{label}</strong><small>{description}</small></span></button> })}</div>
  return <div className="page-stack">
    <section aria-label="自己填地址"><h2 className="day-heading">自己填地址</h2>{kindButtons(usualKinds)}
      <details className="inline-advanced"><summary>更多类型</summary>{kindButtons(otherKinds)}</details></section>
    <section aria-label="新闻目录"><h2 className="day-heading">从目录里选</h2>
      <div className="search-field"><Search size={17} /><input value={query} onChange={(event) => setQuery(event.target.value)} type="search" aria-label="搜索新闻目录" placeholder="搜索媒体或机构" /></div>
      <ResourceView resource={catalog} waiting="正在读取新闻目录…">{(entries) => {
        const shown = entries.filter((entry) => !needle || [entry.publisher, entry.id, ...entry.feeds.flatMap((feed) => [feed.label, feed.section])].some((value) => value.toLowerCase().includes(needle)))
        return shown.length ? <div className="catalog-grid">{shown.map((entry) => { const access = catalogAccess(entry); return <article className="catalog-card" key={entry.id}>
          <header><h3>{entry.publisher}</h3><span className={`status-pill ${access.tone}`}>{access.label}</span></header>
          <p>{entry.notes} <a href={entry.homepage_url} target="_blank" rel="noreferrer">官网<ExternalLink size={13} /></a></p>
          {entry.integration_mode === 'licensed_provider' ? <p className="quiet-note">需要另外购买授权，这里加不了。</p>
            : <ul>{entry.feeds.map((feed) => <li key={feed.id}><span>{feed.label}</span><button className="button subtle" aria-label={`添加 ${entry.publisher} ${feed.label}`} disabled={locked || added(entry, feed)} onClick={() => onFeed(entry, feed)}>{added(entry, feed) ? '已添加' : <><Plus size={15} />添加</>}</button></li>)}</ul>}
        </article> })}</div> : <p className="quiet-note">目录里没有找到。可以在上面自己填地址。</p>
      }}</ResourceView></section>
  </div>
}
