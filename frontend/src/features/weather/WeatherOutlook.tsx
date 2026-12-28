import { AlertTriangle, CloudRain, CloudSun, Moon, Snowflake, Sun, Wind } from 'lucide-react'
import type { WeatherDay, WeatherSnapshot, WeatherStatus } from '../../shared/types'
import { formatDate } from '../../shared/utils'
import { dayLabel, localClock, wholeDegrees } from './weatherPresentation'

const uvLevel = (value: number) => value >= 11 ? '极强' : value >= 8 ? '很强' : value >= 6 ? '强' : value >= 3 ? '中等' : '弱'

function nowcastText(latest: WeatherSnapshot, timezone: string): string {
  const nowcast = latest.nowcast
  if (!nowcast) return ''
  const wet = nowcast.slots.filter(([, amount]) => amount >= 0.05)
  const first = wet[0]
  return first && nowcast.total >= 0.3 ? `${localClock(first[0], timezone)} 前后有雨雪，两小时累计约 ${nowcast.total} 毫米` : '未来两小时无降水'
}

export function CurrentPanel({ status }: { status: WeatherStatus }) {
  const latest = status.latest
  const timezone = status.subscription.timezone
  const today = latest?.days.find(day => day.date === latest.weather_date)
  const current = latest?.current
  if (!latest || !today) return <section className="weather-current" aria-label="当前天气"><div className="weather-current-icon"><CloudSun size={34} /></div>
    <div><h3>还没有数据</h3><p>新地点保存后，几秒内会取到第一份预报。</p></div></section>
  const notes = latest.hazards.filter(hazard => hazard.date === latest.weather_date && hazard.level >= 1)
  return <>
    <section className="weather-current" aria-label="当前天气">
      <div className="weather-current-icon"><CloudSun size={34} /></div>
      <div className="weather-current-body">
        <span className="eyebrow">{current ? `${localClock(current.observed_at, timezone)} 实况` : '暂无实况，以下为预报'}</span>
        <div className="weather-current-main"><strong className="weather-current-temperature">{current ? `${wholeDegrees(current.temperature)}°` : '—'}</strong><h3>{current?.text || today.condition}</h3></div>
        <p>今天 {wholeDegrees(today.low)}~{wholeDegrees(today.high)}℃ · {today.condition}{current?.feels_like != null ? ` · 体感 ${wholeDegrees(current.feels_like)}℃` : ''}{current?.wind_scale != null ? ` · ${current.wind_direction_name}风 ${current.wind_scale} 级` : ''}{current?.humidity != null ? ` · 湿度 ${Math.round(current.humidity)}%` : ''}</p>
      </div>
      <div className="weather-current-side"><CloudRain size={15} />{nowcastText(latest, timezone) || '临近降水待获取'}<span>预报更新于 {formatDate(latest.issued_at)}</span></div>
    </section>
    {(status.warnings.length > 0 || notes.length > 0) && <ul className="weather-attention" aria-label="今天需要注意">
      {status.warnings.map(warning => <li key={`${warning.title}-${warning.expires_at}`} className="official"><AlertTriangle size={16} /><strong>{warning.title}</strong><span>官方发布，有效至 {formatDate(warning.expires_at)}</span></li>)}
      {notes.map(hazard => <li key={hazard.kind}><AlertTriangle size={16} /><strong>{hazard.phrase}</strong><span>{hazard.detail}</span></li>)}
    </ul>}
  </>
}

function DayRow({ day, today, low, high, notes, selected, onSelect }: { day: WeatherDay; today: string; low: number; high: number; notes: string[]; selected: boolean; onSelect: () => void }) {
  const span = Math.max(1, high - low)
  const wet = day.wet_chance >= 30 && day.precipitation >= 0.2
  const Icon = day.snow_amount >= 0.2 && wet ? Snowflake : wet ? CloudRain : (day.weather_code ?? 0) <= 1 ? Sun : CloudSun
  return <li><button type="button" className="weather-day" aria-pressed={selected} onClick={onSelect}>
    <strong>{dayLabel(day.date, today, day.weekday)}<small>{Number(day.date.slice(5, 7))}/{Number(day.date.slice(8))}</small></strong>
    <span className="weather-day-sky"><Icon size={17} />{day.condition}</span>
    <span className="weather-day-rain">{wet ? `${day.wet_chance}% · ${day.precipitation} mm` : ''}</span>
    <span className="weather-day-range" aria-label={`${wholeDegrees(day.low)} 到 ${wholeDegrees(day.high)} 摄氏度`}>
      <span>{wholeDegrees(day.low)}°</span>
      <i><b style={{ left: `${(day.low - low) / span * 100}%`, right: `${(high - day.high) / span * 100}%` }} /></i>
      <span>{wholeDegrees(day.high)}°</span>
    </span>
    <span className="weather-day-notes">{notes.join('，') || (day.gust_scale != null && day.gust_scale >= 5 ? `阵风 ${day.gust_scale} 级` : '')}</span>
  </button></li>
}

export function DaysPanel({ latest, selected, onSelect }: { latest: WeatherSnapshot; selected: string; onSelect: (date: string) => void }) {
  const low = Math.min(...latest.days.map(day => day.low))
  const high = Math.max(...latest.days.map(day => day.high))
  return <section className="weather-days" aria-label="未来几天">
    <div className="weather-section-heading"><CloudSun size={19} /><h3>未来几天</h3><small>每天从 6 点算到次日 6 点，点一天看逐小时</small></div>
    <ul>{latest.days.map(day => <DayRow key={day.date} day={day} today={latest.weather_date} low={low} high={high} selected={day.date === selected} onSelect={() => onSelect(day.date)}
      notes={latest.hazards.filter(hazard => hazard.date === day.date && hazard.level >= 1 && !['rain', 'snow'].includes(hazard.kind)).map(hazard => hazard.phrase)} />)}</ul>
  </section>
}

export function LifePanel({ latest, timezone }: { latest: WeatherSnapshot; timezone: string }) {
  const air = latest.air_quality
  const uv = latest.days.find(day => day.date === latest.date)?.uv_index
  return <section className="weather-details" aria-label="空气、日月与历法">
    <div className="weather-section-heading"><Wind size={19} /><h3>空气、日月与历法</h3></div>
    <div className="weather-metrics">
      <div><Wind size={16} /><span>空气质量</span><strong>{air ? `${air.category} · AQI ${air.aqi}${air.scale === 'us' ? '（模型估计）' : ''}` : '—'}{air?.pm2_5 != null ? ` · PM2.5 ${air.pm2_5}` : ''}</strong></div>
      <div><Sun size={16} /><span>今日紫外线</span><strong>{uv != null ? `${uv} · ${uvLevel(uv)}` : '—'}</strong></div>
      <div><Sun size={16} /><span>日出 / 日落</span><strong>{localClock(latest.sun.sunrise, timezone)} / {localClock(latest.sun.sunset, timezone)}</strong></div>
      <div><Sun size={16} /><span>正午太阳高度</span><strong>{latest.sun.noon_elevation.toFixed(1)}° · {localClock(latest.sun.noon_at, timezone)}</strong></div>
      <div><Moon size={16} /><span>月升 / 月落</span><strong>{latest.moon?.moonrise || '—'} / {latest.moon?.moonset || '—'}{latest.moon?.phase ? ` · ${latest.moon.phase}` : ''}</strong></div>
      <div><CloudSun size={16} /><span>日期</span><strong>{latest.date} · {latest.calendar.lunar} {latest.calendar.festivals}</strong></div>
    </div>
  </section>
}
