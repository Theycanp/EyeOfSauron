import { useState, type CSSProperties } from 'react'
import { ChevronDown, LineChart } from 'lucide-react'
import type { MarketGroup, MarketMove, MarketTile } from '../../shared/types'
import { shortTime } from '../../shared/time'
import './markets.css'

type Span = 'day' | 'month'
const ALL = 'eosAllMarkets'
const spans: Array<[Span, string]> = [['day', '当日'], ['month', '近一月']]
const ways = { '-1': 'down', 0: 'flat', 1: 'up' } as const

/** The prices. Colour says which way, its depth how rare such a move is for this instrument, the line how it got there. */
export function Markets({ groups }: { groups: MarketGroup[] }) {
  const [span, choose] = useState<Span>('day')
  const [all, setAll] = useState(() => localStorage.getItem(ALL) === '1')
  const unfold = () => { localStorage.setItem(ALL, all ? '0' : '1'); setAll(!all) }
  const months = groups.some((group) => group.items.some((item) => item.month))
  return <section className="today-section today-markets" aria-label="行情">
    <header><h2><LineChart size={17} />行情</h2>
      <div className="market-tools">{months && <div className="market-span" role="group" aria-label="走势范围">{spans.map(([value, label]) => <button key={value} aria-pressed={span === value} onClick={() => choose(value)}>{label}</button>)}</div>}
        {/* On a phone the first group stands alone, so that the messages stay on the first screen. */}
        {groups.length > 1 && <button className="market-more" aria-expanded={all} onClick={unfold}>{all ? '收起' : '全部'}<ChevronDown size={15} /></button>}</div></header>
    <MarketGroups groups={groups} span={span} all={all} />
  </section>
}

export function MarketGroups({ groups, span, all = true }: { groups: MarketGroup[]; span: Span; all?: boolean }) {
  return <div className={`market-groups${all ? ' all' : ''}`}>{groups.map((group) => <Group key={group.id} group={group} span={span} />)}</div>
}

function Group({ group, span }: { group: MarketGroup; span: Span }) {
  const moves = group.items.map((item) => ({ item, move: item[span] }))
  const count = (direction: number) => moves.filter(({ move }) => move?.direction === direction).length
  const [rose, fell] = group.id === 'yields' ? ['升', '降'] : ['涨', '跌']
  return <div>
    <h3 id={`market-${group.id}`}>{group.name}</h3>
    {group.items.length > 1 && <p className="market-count">{count(1) > 0 && <span className="up">{rose} {count(1)}</span>}{count(-1) > 0 && <span className="down">{fell} {count(-1)}</span>}</p>}
    <ul aria-labelledby={`market-${group.id}`}>{moves.map(({ item, move }) => <Tile key={item.code} item={item} move={move} span={span} />)}</ul>
  </div>
}

function Tile({ item, move, span }: { item: MarketTile; move: MarketMove | null; span: Span }) {
  const way = ways[move?.direction ?? 0]
  const heat = { '--heat': move?.heat ?? 0 } as CSSProperties
  return <li className={`market-tile ${way}${item.unusual && span === 'day' ? ' unusual' : ''}${item.mood ? ' wide' : ''}`} style={heat}
    title={`${item.title}，${shortTime(item.at)} 的价格${item.live ? '，正在交易' : ''}`}>
    {move && move.points.length > 1 && <Course move={move} live={item.live} />}
    <span>{item.name}</span><strong>{item.price}</strong> <small>{move ? move.change : '—'}</small>
    {item.mood && <div className="market-mood"><b>{item.mood.word}</b><div aria-hidden="true"><i style={{ left: `${item.mood.position}%` }} /></div></div>}
  </li>
}

/** The line against the price it is compared with. A stroke of no length is a round dot at any proportion. */
function Course({ move, live }: { move: MarketMove; live: boolean }) {
  const points = move.points.map(([x, y]) => [x, 100 - y] as const)
  const [first, last] = [points[0]!, points.at(-1)!]
  const line = `M${points.map((point) => point.join(' ')).join('L')}`
  const base = 100 - move.base
  return <svg className="market-course" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
    <path className="area" d={`${line}L${last[0]} ${base}L${first[0]} ${base}Z`} />
    <path className="base" d={`M0 ${base}H100`} />
    <path className="line" d={line} />
    <path className={live ? 'end live' : 'end'} d={`M${last[0]} ${last[1]}h0`} />
  </svg>
}
