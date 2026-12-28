import { Bell, Target } from 'lucide-react'
import type { WeatherAccuracyRow, WeatherStatus } from '../../shared/types'
import { formatDate } from '../../shared/utils'

const outcomes = { true: '说中了', partly: '部分说中', false: '没有发生' }
const providers: Record<string, string> = { eos: 'EOS 合成预报', qweather: '和风天气', single_model: '单一气象模型' }

function rain(row: WeatherAccuracyRow): string {
  const wet = row.rain_hit + row.rain_missed
  if (!wet && !row.rain_false) return '期间无雨雪'
  return `${wet ? `${wet} 个雨雪天报中 ${row.rain_hit} 个` : '没有雨雪天'}${row.rain_false ? `，空报 ${row.rain_false} 次` : ''}`
}

/** What was promised and what happened, so that trust can be earned or lost. */
export function WeatherRecord({ status }: { status: WeatherStatus }) {
  const rows = status.accuracy.providers.filter(row => row.lead_days === 1)
    .sort((a, b) => Object.keys(providers).indexOf(a.provider) - Object.keys(providers).indexOf(b.provider))
  return <section className="weather-record" aria-label="准确度与提醒记录">
    <div className="weather-section-heading"><Target size={19} /><h3>提前一天的预报准不准</h3></div>
    {rows.length ? <div className="weather-accuracy"><table>
      <thead><tr><th>近 30 天</th><th>最低温平均差</th><th>最高温平均差</th><th>雨雪</th></tr></thead>
      <tbody>{rows.map(row => <tr key={row.provider}><th scope="row">{providers[row.provider] ?? row.provider}<small>{row.days} 天</small></th>
        <td>{row.low.toFixed(1)}℃</td><td>{row.high.toFixed(1)}℃</td><td>{rain(row)}</td></tr>)}</tbody>
    </table></div> : <p className="weather-chart-note">每晚 8 点把次日预报留档，与实况对比；第一份对比在留档两天后出现。</p>}
    <div className="weather-section-heading"><Bell size={19} /><h3>最近的提醒</h3></div>
    {status.notices.length ? <ul className="weather-notices">{status.notices.slice(0, 12).map(notice => <li key={notice.id}>
      <time>{formatDate(notice.created_at)}</time><span>{notice.title}</span>
      {notice.outcome && <em className={`outcome-${notice.outcome}`}>{outcomes[notice.outcome]}</em>}</li>)}</ul>
      : <p className="weather-chart-note">还没有发过提醒。</p>}
  </section>
}
