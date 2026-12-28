import { useEffect, useState } from 'react'
import { CloudRain } from 'lucide-react'
import type { WeatherStatus } from '../../shared/types'
import { shortTime } from '../../shared/time'
import { ResourceView } from '../../shared/ui/ResourceView'
import './weather.css'
import { ForecastChart } from './ForecastChart'
import { CurrentPanel, DaysPanel, LifePanel } from './WeatherOutlook'
import { useWeather } from './useWeather'
import { dayLabel } from './weatherPresentation'

const STALE_SECONDS = 3 * 3600
const channelNames: Record<string, string> = {
  'open_meteo:forecast': '气象模型', 'qweather:hourly': '和风逐小时预报', 'qweather:current': '实况', 'qweather:minutely': '临近雨雪',
  'qweather:alerts': '官方预警', 'qweather:daily': '每日预报', 'qweather:air_quality': '空气质量', 'qweather:history': '历史实况',
  'open_meteo:air_quality': '空气质量（模型）',
}

/** Seconds since 1970, moving on while the page stays open. */
function useClock(): number {
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000))
  useEffect(() => {
    const tick = () => setNow(Math.floor(Date.now() / 1000))
    const timer = window.setInterval(tick, 60_000)
    document.addEventListener('visibilitychange', tick)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', tick) }
  }, [])
  return now
}

/** The forecast as it is now; also shown under every weather notification. */
export function WeatherForecast() {
  const weather = useWeather()
  return <ResourceView resource={weather} waiting="正在读取天气…">{(status) => <Forecast status={status} />}</ResourceView>
}

function Forecast({ status }: { status: WeatherStatus }) {
  const now = useClock()
  const [picked, setPicked] = useState('')
  const { latest, subscription: { timezone } } = status
  const shown = latest?.days.find((day) => day.date === picked) ?? latest?.days[0]
  const broken = status.channels.filter((channel) => channel.consecutive_failures >= 3)
  return <div className="weather-forecast">
    {latest && now - latest.issued_at > STALE_SECONDS && <div className="partial-error" role="status">这份预报是 {shortTime(latest.issued_at)} 的，之后没有取到新数据。</div>}
    {broken.length > 0 && <div className="partial-error" role="status">{broken.map((channel) => `${channelNames[`${channel.provider}:${channel.kind}`] ?? channel.kind}连续 ${channel.consecutive_failures} 次没取到`).join('；')}，正在自动重试。</div>}
    <CurrentPanel status={status} />
    {latest && shown && <>
      <DaysPanel latest={latest} selected={shown.date} onSelect={setPicked} />
      <section className="weather-precipitation" aria-label="逐小时天气预报">
        <div className="weather-section-heading"><CloudRain size={19} /><h3>逐小时</h3></div>
        <ForecastChart hours={latest.hours} timezone={timezone} start={shown.starts_at} title={dayLabel(shown.date, latest.weather_date, shown.weekday)}
          now={Math.max(latest.generated_at, Math.min(now, latest.generated_at + STALE_SECONDS))} />
      </section>
      <LifePanel latest={latest} timezone={timezone} />
    </>}
  </div>
}
