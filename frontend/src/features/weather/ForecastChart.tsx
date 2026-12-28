import { useRef, useState } from 'react'
import type { WeatherHour } from '../../shared/types'
import { localClock, localDate, localWeekday, precipitationKind } from './weatherPresentation'

const HOURS = 24
const finite = (value: number | null | undefined): value is number => value != null && Number.isFinite(value)
const temperatureText = (value: number) => `${Number(value.toFixed(1))}°`
const phaseLabels = { rain: '雨', snow: '雪', sleet: '雨夹雪', none: '无降水' }

interface Props { hours: WeatherHour[]; timezone: string; now: number; start: number; title: string }

/** Words for a run of wet hours, by its strongest hour. */
function wetSpells(hours: WeatherHour[]): Array<{ from: number; to: number; label: string }> {
  const spells: Array<{ from: number; to: number; peak: number; kind: 'rain' | 'snow' | 'sleet' }> = []
  for (const hour of hours) {
    const kind = precipitationKind(hour)
    if ((hour.precipitation ?? 0) < 0.05 || kind === 'none') continue
    const last = spells.at(-1)
    if (last && last.to === hour.at && last.kind === kind) { last.to = hour.at + 3600; last.peak = Math.max(last.peak, hour.precipitation ?? 0) }
    else spells.push({ from: hour.at, to: hour.at + 3600, peak: hour.precipitation ?? 0, kind })
  }
  return spells.map(({ from, to, peak, kind }) => ({ from, to,
    label: kind === 'sleet' ? '雨夹雪' : `${kind === 'snow' ? peak >= 1 ? '大' : peak >= 0.4 ? '中' : '小' : peak >= 8 ? '大' : peak >= 2.5 ? '中' : '小'}${kind === 'snow' ? '雪' : '雨'}` }))
}

/** One weather day, 06:00 to 06:00: one time axis, separate scales; missing hours stay missing. */
export function ForecastChart({ hours, timezone, now, start, title }: Props) {
  const [selectedAt, setSelectedAt] = useState<number | null>(null)
  const plotRef = useRef<HTMLDivElement>(null)
  const firstAt = start
  const lastAt = firstAt + HOURS * 3600
  const visible = hours.filter(hour => finite(hour.at) && hour.at >= firstAt && hour.at < lastAt).sort((a, b) => a.at - b.at)
  const firstHour = visible[0]
  if (!firstHour) return <p className="weather-chart-empty">暂无逐小时预报，下一次成功查询后更新。</p>
  const temperatures = visible.map(hour => hour.temperature).filter(finite)
  const low = temperatures.length ? Math.min(...temperatures) : null
  const high = temperatures.length ? Math.max(...temperatures) : null
  const minTemp = Math.floor((low ?? 0) - 2)
  const maxTemp = Math.ceil((high ?? 1) + 2)
  const maxPrecip = Math.max(1, ...visible.map(hour => finite(hour.precipitation) ? hour.precipitation : 0))
  const width = 760, left = 42, right = 20, top = 24, tempHeight = 142, precipTop = 217, precipHeight = 60, height = 317
  const chartWidth = width - left - right
  const x = (at: number) => left + (at - firstAt) / (lastAt - firstAt) * chartWidth
  const yTemp = (value: number) => top + (maxTemp - value) / (maxTemp - minTemp) * tempHeight
  const segments: string[] = []
  let points: string[] = []
  for (const [index, hour] of visible.entries()) {
    const previous = visible[index - 1]
    if (!finite(hour.temperature) || (previous && hour.at - previous.at !== 3600)) {
      if (points.length) segments.push(points.join(' '))
      points = []
    }
    if (finite(hour.temperature)) points.push(`${x(hour.at).toFixed(1)},${yTemp(hour.temperature).toFixed(1)}`)
  }
  if (points.length) segments.push(points.join(' '))
  const nearest = (at: number) => visible.reduce((best, hour) => Math.abs(hour.at - at) < Math.abs(best.at - at) ? hour : best, firstHour)
  const closest = nearest(selectedAt != null && selectedAt >= firstAt && selectedAt < lastAt ? selectedAt : now)
  const wet = visible.some(hour => (hour.precipitation ?? 0) >= 0.05)
  const ticks = Array.from({ length: HOURS + 1 }, (_, index) => firstAt + index * 3600)
    .filter(at => Number(localClock(at, timezone).slice(0, 2)) % 3 === 0)
  const midnights = ticks.filter(at => localClock(at, timezone).startsWith('00'))
  const label = (at: number) => `${localDate(at, timezone) === localDate(now, timezone) ? '今天' : localWeekday(at, timezone)} ${localClock(at, timezone)}${at < now - 3600 ? '（已过）' : ''}`
  const pickHour = (event: React.PointerEvent<SVGSVGElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect()
    setSelectedAt(nearest(firstAt + ((event.clientX - bounds.left) / bounds.width * width - left) / chartWidth * (lastAt - firstAt)).at)
  }
  return <div className="weather-chart">
    <div className="weather-chart-heading"><strong>{title} 06:00—次日 06:00</strong><span><i className="legend-line" />气温 <i className="legend-line range" />最高/最低 <i className="legend-dot rain" />雨雪量</span></div>
    <div className="weather-chart-plot" ref={plotRef} tabIndex={0} role="region" aria-label="天气时间轴">
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="按小时显示降水量、雨雪类型与气温" onPointerDown={pickHour}>
        <text x={left} y="13" className="chart-unit">气温 · °C</text>
        {midnights.map(at => <g key={`d-${at}`}><line x1={x(at)} x2={x(at)} y1={top} y2={precipTop + precipHeight} className="chart-midnight" />
          <text x={x(at) + 5} y={top + 11} className="chart-day">{localWeekday(at, timezone)}</text></g>)}
        {[0, .5, 1].map(ratio => <g key={ratio}>
          <line x1={left} x2={width - right} y1={top + ratio * tempHeight} y2={top + ratio * tempHeight} className="chart-grid" />
          <text x={left - 8} y={top + ratio * tempHeight + 4} textAnchor="end" className="chart-scale">{Number((maxTemp - ratio * (maxTemp - minTemp)).toFixed(1))}°</text>
        </g>)}
        {high != null && <g><line x1={left} x2={width - right} y1={yTemp(high)} y2={yTemp(high)} className="temperature-reference" /><text x={width - right - 2} y={yTemp(high) - 7} textAnchor="end" className="temperature-reference-label">最高 {temperatureText(high)}</text></g>}
        {low != null && <g><line x1={left} x2={width - right} y1={yTemp(low)} y2={yTemp(low)} className="temperature-reference" /><text x={width - right - 2} y={yTemp(low) + 14} textAnchor="end" className="temperature-reference-label">最低 {temperatureText(low)}</text></g>}
        {segments.map((segment, index) => <polyline key={index} points={segment} fill="none" className="temperature-line" />)}
        {visible.map(hour => finite(hour.temperature) && <circle key={`t-${hour.at}`} cx={x(hour.at)} cy={yTemp(hour.temperature)} r={hour.at === closest.at ? 4.5 : 1.6} className="temperature-point" />)}
        <text x={left} y={precipTop - 19} className="chart-unit">雨雪 · mm/h</text>
        <line x1={left} x2={width - right} y1={precipTop + precipHeight} y2={precipTop + precipHeight} className="chart-axis" />
        <text x={left - 8} y={precipTop + 4} textAnchor="end" className="chart-scale">{Number(maxPrecip.toFixed(1))}</text>
        <text x={left - 8} y={precipTop + precipHeight + 4} textAnchor="end" className="chart-scale">0</text>
        {visible.map(hour => {
          if (!finite(hour.precipitation) || hour.precipitation < 0.05) return null
          const barHeight = Math.max(2, hour.precipitation / maxPrecip * precipHeight)
          const faint = (hour.rain_probability ?? 0) < 45
          return <rect key={hour.at} x={x(hour.at)} y={precipTop + precipHeight - barHeight} width={chartWidth / HOURS * .75} height={barHeight} rx="1.5" className={`precip-bar ${precipitationKind(hour)}${faint ? ' unlikely' : ''}${hour.at < now - 3600 ? ' past' : ''}`} />
        })}
        {wetSpells(visible).map(spell => <text key={`w-${spell.from}`} x={(x(spell.from) + x(spell.to)) / 2} y={precipTop - 5} textAnchor="middle" className="chart-wet-label">{spell.label}</text>)}
        {!wet && <text x={width / 2} y={precipTop + precipHeight / 2} textAnchor="middle" className="chart-dry-label">无明显降水</text>}
        <line x1={x(closest.at)} x2={x(closest.at)} y1={top} y2={precipTop + precipHeight} className="chart-selection" />
        {ticks.map(at => <text key={at} x={x(at)} y={height - 12} textAnchor="middle" className="chart-time">{localClock(at, timezone)}</text>)}
      </svg>
    </div>
    <div className="weather-hour-detail" aria-live="polite" aria-label="选中小时天气">
      <strong>{label(closest.at)}</strong>
      <span>{finite(closest.temperature) ? `${temperatureText(closest.temperature)}C` : '气温待获取'}</span>
      {closest.condition && <span>{closest.condition}</span>}
      <span>{finite(closest.precipitation) ? closest.precipitation >= 0.05 ? `${phaseLabels[precipitationKind(closest)]} ${closest.precipitation} mm/h` : '无降水' : '降水量待获取'}</span>
      <span>{finite(closest.rain_probability) ? `${closest.rain_probability}% 的模型认为有雨雪` : '概率待获取'}</span>
      {finite(closest.wind_gust) && <span>阵风 {Math.round(closest.wind_gust)} km/h</span>}
    </div>
    <label className="weather-hour-picker">逐小时查看
      <input aria-label="选择预报小时" type="range" min={0} max={visible.length - 1} value={visible.indexOf(closest)} aria-valuetext={label(closest.at)} onChange={event => {
        const hour = visible[Number(event.target.value)]
        if (!hour) return
        setSelectedAt(hour.at)
        const plot = plotRef.current
        if (plot) plot.scrollLeft = x(hour.at) / width * plot.scrollWidth - plot.clientWidth / 2
      }} />
    </label>
  </div>
}
