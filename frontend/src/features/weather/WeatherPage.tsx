import { useCallback, useEffect, useState } from 'react'
import { CloudRain, RefreshCw } from 'lucide-react'
import type { AdminApi } from '../../shared/api'
import type { WeatherChannelState, WeatherStatus } from '../../shared/types'
import { formatDate } from '../../shared/utils'
import './weather.css'
import { ForecastChart } from './ForecastChart'
import { WeatherAlertForm } from './WeatherAlertForm'
import { CurrentPanel, DaysPanel, LifePanel } from './WeatherOutlook'
import { WeatherPlaceForm } from './WeatherPlaceForm'
import { WeatherProvidersPanel } from './WeatherProvidersPanel'
import { WeatherRecord } from './WeatherRecord'
import { dayLabel } from './weatherPresentation'

const STALE_SECONDS = 3 * 3600
const channelNames: Record<string, string> = {
  'open_meteo:forecast': '气象模型', 'qweather:hourly': '和风逐小时预报', 'qweather:current': '实况', 'qweather:minutely': '临近雨雪',
  'qweather:alerts': '官方预警', 'qweather:daily': '每日预报', 'qweather:air_quality': '空气质量', 'qweather:history': '历史实况',
  'open_meteo:air_quality': '空气质量（模型）',
}

function locationTitle(label: string): string {
  return /^(地图坐标|当前位置) 纬度 /.test(label) ? '已选地点' : label
}

interface Props {
  api: AdminApi
  canWrite: boolean
  onUnauthorized: () => void
}

export function WeatherPage({ api, canWrite, onUnauthorized }: Props) {
  const [status, setStatus] = useState<WeatherStatus | null>(null)
  const [loadedAt, setLoadedAt] = useState(0)
  const [showProviders, setShowProviders] = useState(false)
  const [picked, setPicked] = useState('')
  const [error, setError] = useState('')

  const accept = useCallback((value: WeatherStatus) => {
    setStatus(value)
    setLoadedAt(Math.floor(Date.now() / 1000))
    setError('')
  }, [])
  const refuse = useCallback((cause: unknown) => {
    if (cause instanceof Error && cause.message.includes('登录')) onUnauthorized()
    else setError(cause instanceof Error ? cause.message : '天气数据暂时无法读取')
  }, [onUnauthorized])
  const load = () => { void api.weather().then(accept).catch(refuse) }

  useEffect(() => {
    let active = true
    void api.weather().then(value => { if (active) accept(value) }).catch((cause: unknown) => { if (active) refuse(cause) })
    return () => { active = false }
  }, [api, accept, refuse])

  if (!status) return error ? <div className="form-error" role="alert">{error}<button className="button subtle" onClick={load}>重试</button></div>
    : <div className="loading-state"><RefreshCw className="spin" size={20} />正在读取天气…</div>

  const latest = status.latest
  const shown = latest?.days.find(day => day.date === picked) ?? latest?.days[0]
  const timezone = status.subscription.timezone
  const stale = latest != null && loadedAt - latest.issued_at > STALE_SECONDS
  const broken = status.channels.filter((channel: WeatherChannelState) => channel.consecutive_failures >= 3)
  return <div className="weather-page">
    <div className="page-actions"><div><h2>本地天气 · {locationTitle(status.subscription.label)}</h2><p className="weather-location-detail">
      <span>纬度 {status.subscription.latitude.toFixed(4)}</span><span>经度 {status.subscription.longitude.toFixed(4)}</span><span>{timezone}</span></p></div>
      <button className="icon-button" aria-label="刷新天气状态" title="刷新天气状态" onClick={load}><RefreshCw size={18} /></button></div>
    {error && <div className="form-error" role="alert">{error}</div>}
    {stale && <div className="partial-error" role="status">这份预报是 {formatDate(latest.issued_at)} 的，之后没有取到新数据。</div>}
    {broken.length > 0 && <div className="partial-error" role="status">{broken.map(channel => `${channelNames[`${channel.provider}:${channel.kind}`] ?? channel.kind}连续 ${channel.consecutive_failures} 次没取到`).join('；')}，正在自动重试。</div>}
    <CurrentPanel status={status} />
    {latest && shown && <>
      <DaysPanel latest={latest} selected={shown.date} onSelect={setPicked} />
      <section className="weather-precipitation" aria-label="逐小时天气预报">
        <div className="weather-section-heading"><CloudRain size={19} /><h3>逐小时</h3></div>
        <ForecastChart hours={latest.hours} timezone={timezone} start={shown.starts_at} title={dayLabel(shown.date, latest.weather_date, shown.weekday)}
          now={Math.max(latest.generated_at, Math.min(loadedAt, latest.generated_at + STALE_SECONDS))} />
      </section>
      <LifePanel latest={latest} timezone={timezone} />
    </>}
    <WeatherRecord status={status} />
    <WeatherAlertForm key={`settings-${status.settings.revision}`} api={api} canWrite={canWrite} settings={status.settings} onSaved={load} />
    <WeatherPlaceForm api={api} canWrite={canWrite} status={status} onStatus={accept} />
    <div className="page-actions"><button className="button subtle" aria-expanded={showProviders} onClick={() => setShowProviders(value => !value)}>数据来源与请求上限</button></div>
    {showProviders && <WeatherProvidersPanel api={api} canWrite={canWrite} onUnauthorized={onUnauthorized} />}
    <p className="weather-credit">预报由{latest ? ` ${latest.sources.length} 个` : '多个'}气象模型合成，并按当地实况校正。模型数据：<a href="https://open-meteo.com/" target="_blank" rel="noopener noreferrer">Open-Meteo</a>（CC BY 4.0）；实况、临近雨雪、空气质量和官方预警转发：<a href="https://developer.qweather.com/attribution.html" target="_blank" rel="noopener noreferrer">和风天气</a>。预警以发布机构最新公告为准。</p>
  </div>
}
