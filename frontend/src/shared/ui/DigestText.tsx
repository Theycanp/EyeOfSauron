import { digestBlocks } from '../digestText'
import { Link } from './Link'

/** The written part of a digest. Without `entries` there is nothing the numbers could lead to, and they are left out. */
export function DigestText({ text, entries }: { text: string; entries?: number }) {
  return <div className="digest-summary">{digestBlocks(text, entries ?? 999).map((block, index) => <div key={index} className={block.kind}>
    {block.title && <h2>{block.title}</h2>}
    <p>{block.parts.map((part, position) => !('cites' in part) ? part.text : entries === undefined ? null
      : <Link className="citation" key={position} href={`#item-${part.cites}`} aria-label={`看第 ${part.cites} 条`}>{part.cites}</Link>)}</p>
  </div>)}</div>
}
