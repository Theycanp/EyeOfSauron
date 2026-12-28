import { lazy, Suspense, useState } from 'react'
import { SlidersHorizontal } from 'lucide-react'
import { WeatherAlertForm } from './WeatherAlertForm'
import { useWeather } from './useWeather'
import { WeatherForecast } from './WeatherForecast'
import { WeatherProvidersPanel } from './WeatherProvidersPanel'
import { WeatherRecord } from './WeatherRecord'

// The map is the heaviest part of the console and only needed to move the place.
const WeatherPlaceForm = lazy(() => import('./WeatherPlaceForm').then((module) => ({ default: module.WeatherPlaceForm })))

function placeName(label: string): string {
  return /^(地图坐标|当前位置) 纬度 /.test(label) ? '已选地点' : label
}

export function WeatherPage() {
  const weather = useWeather()
  const [settings, setSettings] = useState(false)
  const [providers, setProviders] = useState(false)
  const { data: status } = weather
  return <div className="weather-page">
    {status && <h2 className="weather-place">{placeName(status.subscription.label)}</h2>}
    <WeatherForecast />
    {status && <>
      <WeatherRecord status={status} />
      <details className="fold" onToggle={(event) => setSettings(event.currentTarget.open)}><summary><SlidersHorizontal size={17} />地点、早报和提醒设置</summary>
        {settings && <div className="fold-body">
          <WeatherAlertForm settings={status.settings} onSaved={(saved) => weather.change((current) => ({ ...current, settings: saved }))} />
          <Suspense fallback={<p className="quiet-note">正在打开地图…</p>}><WeatherPlaceForm status={status} onStatus={(value) => weather.change(() => value)} /></Suspense>
          <button className="button subtle" aria-expanded={providers} onClick={() => setProviders((value) => !value)}>数据来源与请求上限</button>
          {providers && <WeatherProvidersPanel />}
        </div>}
      </details>
      <p className="weather-credit">预报由{status.latest ? ` ${status.latest.sources.length} 个` : '多个'}气象模型合成，并按当地实况校正。模型数据：<a href="https://open-meteo.com/" target="_blank" rel="noopener noreferrer">Open-Meteo</a>（CC BY 4.0）；实况、临近雨雪、空气质量和官方预警转发：<a href="https://developer.qweather.com/attribution.html" target="_blank" rel="noopener noreferrer">和风天气</a>。预警以发布机构最新公告为准。</p>
    </>}
  </div>
}

