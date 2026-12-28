import { useEffect, useRef, useState, type FormEvent } from 'react'
import L from 'leaflet'
import markerIconUrl from 'leaflet/dist/images/marker-icon.png'
import markerShadowUrl from 'leaflet/dist/images/marker-shadow.png'
import { CloudSun, LocateFixed, MapPin, RefreshCw, Search } from 'lucide-react'
import type { WeatherPlace, WeatherStatus, WeatherSubscription } from '../../shared/types'
import { useConsole, useUnsaved } from '../../shared/console'
import 'leaflet/dist/leaflet.css'

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

interface WeatherMapProps {
  latitude: number
  longitude: number
  disabled: boolean
  onPick: (latitude: number, longitude: number) => void
}

function WeatherMap({ latitude, longitude, disabled, onPick }: WeatherMapProps) {
  const nodeRef = useRef<HTMLDivElement>(null)
  const mapRef = useRef<L.Map | null>(null)
  const markerRef = useRef<L.Marker | null>(null)
  const pickRef = useRef(onPick)
  const disabledRef = useRef(disabled)
  const initialPointRef = useRef({ latitude, longitude })
  const [mapError, setMapError] = useState(false)
  useEffect(() => {
    pickRef.current = onPick
    disabledRef.current = disabled
  }, [onPick, disabled])
  useEffect(() => {
    if (!nodeRef.current || mapRef.current) return
    try {
      const map = L.map(nodeRef.current, { zoomControl: true, attributionControl: true }).setView([initialPointRef.current.latitude, initialPointRef.current.longitude], 11)
      const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19, attribution: '&copy; OpenStreetMap contributors',
      }).addTo(map)
      let tileLoaded = false
      tiles.on('tileload', () => { tileLoaded = true; setMapError(false) })
      tiles.on('tileerror', () => { if (!tileLoaded) setMapError(true) })
      map.on('click', (event) => { if (!disabledRef.current) pickRef.current(Number(event.latlng.lat.toFixed(6)), Number(event.latlng.lng.toFixed(6))) })
      mapRef.current = map
      markerRef.current = L.marker([initialPointRef.current.latitude, initialPointRef.current.longitude], {
        icon: L.icon({ iconUrl: markerIconUrl, shadowUrl: markerShadowUrl, iconSize: [25, 41],
          iconAnchor: [12, 41], popupAnchor: [1, -34], shadowSize: [41, 41] }),
      }).addTo(map)
      window.setTimeout(() => map.invalidateSize(), 0)
    } catch {
      window.setTimeout(() => setMapError(true), 0)
    }
    return () => { mapRef.current?.remove(); mapRef.current = null; markerRef.current = null }
  }, [])
  useEffect(() => {
    if (!mapRef.current || !markerRef.current) return
    const point: L.LatLngExpression = [latitude, longitude]
    markerRef.current.setLatLng(point)
    mapRef.current.setView(point)
  }, [latitude, longitude])
  return <div className="weather-map-wrap">
    <div className="weather-map" ref={nodeRef} aria-label="地图选取天气地点" />
    {mapError && <div className="weather-map-fallback">地图暂时不可用，请使用搜索或下方坐标输入。你仍可以保存坐标。</div>}
    <span className="weather-map-caption">点击地图设置地点（地图数据 © OpenStreetMap contributors）</span>
  </div>
}

interface Props {
  status: WeatherStatus
  onStatus: (value: WeatherStatus) => void
}

/** Where the forecast is for, and when the morning message comes. */
export function WeatherPlaceForm({ status, onStatus }: Props) {
  const { api, can } = useConsole()
  const canWrite = can('settings:write')
  const [draft, setDraft] = useState<WeatherSubscription>(status.subscription)
  useUnsaved(JSON.stringify(draft) !== JSON.stringify(status.subscription))
  const [query, setQuery] = useState('')
  const [places, setPlaces] = useState<WeatherPlace[]>([])
  const [busy, setBusy] = useState(false)
  const [searching, setSearching] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [geoState, setGeoState] = useState<'idle' | 'requesting' | 'denied' | 'unavailable' | 'timeout'>('idle')
  const [refreshing, setRefreshing] = useState(false)
  const [resolvingTimezone, setResolvingTimezone] = useState(false)
  const [timezoneWarning, setTimezoneWarning] = useState('')
  const [locationNameNotice, setLocationNameNotice] = useState('')
  const locationRequest = useRef(0)
  const timezoneEdit = useRef(0)
  useEffect(() => () => { locationRequest.current += 1 }, [])

  const pickCoordinates = async (latitude: number, longitude: number, label: string) => {
    const request = ++locationRequest.current
    const timezoneVersion = timezoneEdit.current
    setGeoState('idle')
    setDraft((current) => ({ ...current, label, latitude, longitude }))
    setTimezoneWarning('')
    setLocationNameNotice('')
    setResolvingTimezone(true)
    try {
      await delay(350)
      if (request !== locationRequest.current) return
      const result = await api.weatherPlaceResolution(latitude, longitude)
      if (request !== locationRequest.current) return
      if (!result.timezone) throw new Error('时区解析结果为空')
      setDraft((current) => ({ ...current,
        timezone: timezoneVersion === timezoneEdit.current ? result.timezone : current.timezone,
        label: current.label === label && result.label ? result.label : current.label,
      }))
      setLocationNameNotice(result.label
        ? '已识别附近行政区域，可将名称改为学校、住宅或其他便于辨认的名称。'
        : '暂未识别到地名，请手动填写地点名称。')
    } catch {
      if (request === locationRequest.current) setTimezoneWarning('无法自动确认该坐标的时区；已保留原时区，请核对并修改后再保存。')
      if (request === locationRequest.current) setLocationNameNotice('地点识别暂不可用，请手动填写地点名称。')
    } finally {
      if (request === locationRequest.current) setResolvingTimezone(false)
    }
  }

  const search = async () => {
    if (query.trim().length < 2) return
    setSearching(true)
    setError('')
    try {
      const response = await api.weatherPlaces(query)
      setPlaces(response.places)
      if (!response.places.length) setMessage('没有找到匹配地点，可以直接填写坐标。')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '地点搜索失败')
    } finally {
      setSearching(false)
    }
  }

  const requestLocation = () => {
    if (!navigator.geolocation) {
      setGeoState('unavailable')
      setError('当前浏览器不支持定位，请搜索地点或填写坐标。')
      return
    }
    setGeoState('requesting')
    const request = ++locationRequest.current
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => {
        if (request !== locationRequest.current) return
        const latitude = Number(coords.latitude.toFixed(6))
        const longitude = Number(coords.longitude.toFixed(6))
        void pickCoordinates(latitude, longitude, '当前位置')
        setGeoState('idle')
        setError('')
      },
      (cause) => {
        if (request !== locationRequest.current) return
        const state = cause.code === 1 ? 'denied' : cause.code === 3 ? 'timeout' : 'unavailable'
        setGeoState(state)
        setError(cause.code === 1
          ? '浏览器拒绝了定位。请在地址栏的网站权限中允许位置访问，然后再次点击“浏览器定位”。'
          : cause.code === 3 ? '定位请求超时，请检查网络后重试。' : '无法获取当前位置，请搜索地点或在地图上点选。')
      },
      { enableHighAccuracy: false, timeout: 12_000, maximumAge: 10 * 60_000 },
    )
  }

  /** A new place has no forecast yet; wait for the first one. */
  const refreshAfterSave = async (revision: number) => {
    setRefreshing(true)
    let refreshed = false
    for (let attempt = 0; attempt < 8; attempt += 1) {
      await delay(attempt === 0 ? 500 : 1_500)
      try {
        const value = await api.weather()
        onStatus(value)
        if (value.subscription.revision === revision && value.latest && value.last_success_at) {
          refreshed = true
          setMessage('已保存，并读到了新地点的天气。')
          break
        }
      } catch { /* It is saved; the next try or the page's own refresh will read it. */ }
    }
    if (!refreshed) setMessage('已保存；新地点的天气还没取到，过一会儿会自动出现。')
    setRefreshing(false)
  }

  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (!canWrite) return
    setBusy(true)
    setMessage('')
    setError('')
    try {
      const payload = {
        label: draft.label, latitude: draft.latitude, longitude: draft.longitude,
        timezone: draft.timezone, daily_time: draft.daily_time,
        daily_enabled: draft.daily_enabled, alerts_enabled: draft.alerts_enabled,
        revision: draft.revision,
      }
      const response = await api.saveWeather(payload)
      const locationChanged = (
        status.subscription.latitude !== response.subscription.latitude
        || status.subscription.longitude !== response.subscription.longitude
        || status.subscription.timezone !== response.subscription.timezone
      )
      setDraft(response.subscription)
      setPlaces([])
      if (locationChanged) {
        setMessage('已保存，正在读取新地点的天气…')
        void refreshAfterSave(response.subscription.revision)
      } else {
        onStatus({ ...status, subscription: response.subscription })
        setMessage('已保存。')
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存失败')
    } finally {
      setBusy(false)
    }
  }

  const choose = (place: WeatherPlace) => {
    locationRequest.current += 1
    setResolvingTimezone(false)
    setTimezoneWarning('')
    setLocationNameNotice('')
    setGeoState('idle')
    setDraft((current) => ({ ...current, ...place }))
    setPlaces([])
    setQuery('')
  }

  const editCoordinate = (field: 'latitude' | 'longitude', value: number) => {
    locationRequest.current += 1
    setGeoState('idle')
    setResolvingTimezone(false)
    setLocationNameNotice('')
    setTimezoneWarning('坐标已手动修改，请识别地名并核对时区。')
    setDraft((current) => ({ ...current, label: '地图选点', [field]: value }))
  }

  const selectingLocation = resolvingTimezone || geoState === 'requesting'
  return <form className="weather-settings" onSubmit={(event) => { void save(event) }}>
      <div className="weather-section-heading"><MapPin size={19} /><h3>地点与早报</h3></div>
      <div className="weather-location-tools"><div className="weather-search"><input aria-label="搜索城市或地区" value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); void search() } }} placeholder="搜索城市或地区" />
        <button className="icon-button" type="button" aria-label="搜索地点" title="搜索地点" disabled={searching || query.trim().length < 2} onClick={() => { void search() }}>{searching ? <RefreshCw className="spin" size={18} /> : <Search size={18} />}</button></div>
        <button className="button subtle" type="button" aria-label="浏览器定位" onClick={() => { void requestLocation() }} disabled={busy || geoState === 'requesting' || !canWrite}><LocateFixed size={17} />{geoState === 'requesting' ? '正在请求定位…' : geoState === 'denied' ? '重新请求定位' : '浏览器定位'}</button></div>
      {geoState === 'denied' && <div className="geo-help" role="status">定位权限被浏览器拒绝。请点击地址栏左侧的权限图标，允许此站点访问位置后重试。</div>}
      {resolvingTimezone && <div className="geo-help" role="status">正在识别地点名称与时区…</div>}
      {timezoneWarning && <div className="geo-help" role="alert">{timezoneWarning}</div>}
      {locationNameNotice && <div className="geo-help" role="status">{locationNameNotice}</div>}
      {!!places.length && <div className="weather-place-results" role="listbox" aria-label="地点搜索结果">{places.map((place) => <button disabled={!canWrite} type="button" role="option" aria-selected="false" key={`${place.latitude}-${place.longitude}`} onClick={() => choose(place)}>{place.label}<small>{place.latitude.toFixed(3)}, {place.longitude.toFixed(3)}</small></button>)}</div>}
      <WeatherMap latitude={draft.latitude} longitude={draft.longitude} disabled={busy || !canWrite} onPick={(latitude, longitude) => { void pickCoordinates(latitude, longitude, '地图选点') }} />
      <div className="form-grid two"><div className="weather-name-field"><label htmlFor="weather-location-name">地点名称</label><div className="weather-name-input"><input id="weather-location-name" value={draft.label} maxLength={100} required disabled={!canWrite} onChange={(event) => setDraft({ ...draft, label: event.target.value })} />
        <button className="icon-button" type="button" aria-label="识别地名" title="根据坐标识别地名" disabled={busy || resolvingTimezone || !canWrite} onClick={() => { void pickCoordinates(draft.latitude, draft.longitude, draft.label) }}><MapPin size={17} /></button></div></div>
        <label><span>时区</span><input value={draft.timezone} required disabled={!canWrite} onChange={(event) => { timezoneEdit.current += 1; setTimezoneWarning(''); setDraft({ ...draft, timezone: event.target.value }) }} /></label></div>
      <div className="form-grid two"><label><span>纬度</span><input type="number" step="any" min="-90" max="90" value={draft.latitude} required disabled={!canWrite} onChange={(event) => editCoordinate('latitude', Number(event.target.value))} /></label>
        <label><span>经度</span><input type="number" step="any" min="-180" max="180" value={draft.longitude} required disabled={!canWrite} onChange={(event) => editCoordinate('longitude', Number(event.target.value))} /></label></div>
      <div className="form-grid two"><label><span>每天早报时间</span><input type="time" value={draft.daily_time} disabled={!canWrite} required onChange={(event) => setDraft({ ...draft, daily_time: event.target.value })} /></label>
        <div className="weather-toggles"><label className="switch-field"><input type="checkbox" checked={draft.daily_enabled} disabled={!canWrite} onChange={(event) => setDraft({ ...draft, daily_enabled: event.target.checked })} /><span><strong>每日早报</strong></span></label>
          <label className="switch-field"><input type="checkbox" checked={draft.alerts_enabled} disabled={!canWrite} onChange={(event) => setDraft({ ...draft, alerts_enabled: event.target.checked })} /><span><strong>天气提醒</strong><small>关闭后只发早报</small></span></label></div></div>
      <div className="weather-footer"><span>地图只用于选点；地名识别来自和风天气。换地点后会立即重新取数。</span><button className="button primary" type="submit" disabled={busy || selectingLocation || !canWrite}>{busy || selectingLocation ? <RefreshCw className="spin" size={17} /> : <CloudSun size={17} />}{refreshing ? '正在刷新天气…' : '保存地点和早报'}</button></div>
      {error && <div className="form-error" role="alert">{error}</div>}
      {message && <div className="weather-feedback" role="status">{message}</div>}
  </form>
}
