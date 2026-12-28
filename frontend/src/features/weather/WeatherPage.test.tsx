import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { AdminApi } from '../../shared/api'
import { WeatherPage } from './WeatherPage'
import { NOW, weatherStatus } from './weatherFixture'

const status = weatherStatus()

describe('WeatherPage', () => {
  const show = (value = status, extra: object = {}) => {
    const api = { weather: vi.fn().mockResolvedValue(value), ...extra } as unknown as AdminApi
    render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
  }

  it('separates the reading from the forecast for today', async () => {
    show()
    const panel = await screen.findByRole('region', { name: '当前天气' })
    expect(panel).toHaveTextContent('08:52 实况')
    expect(panel).toHaveTextContent('-4°')
    expect(panel).toHaveTextContent('今天 -6~3℃ · 晴 · 体感 -8℃ · 东北风 3 级')
    expect(panel).toHaveTextContent('未来两小时无降水')
  })

  it('lists the coming days with what stands out', async () => {
    show(weatherStatus('snow'))
    const days = within(await screen.findByRole('region', { name: '未来几天' })).getAllByRole('listitem')
    expect(days).toHaveLength(7)
    expect(days[0]).toHaveTextContent('今天')
    expect(days[0]).toHaveTextContent('80% · 7.2 mm')
    expect(days[3]).toHaveTextContent('阵风 8–9 级')
    expect(screen.getByRole('list', { name: '今天需要注意' })).toHaveTextContent('有中雪')
  })

  it('shows the hours of the day that was picked', async () => {
    show(weatherStatus('snow'))
    const user = userEvent.setup()
    const days = within(await screen.findByRole('region', { name: '未来几天' })).getAllByRole('button')
    expect(screen.getByText('今天 06:00—次日 06:00')).toBeVisible()
    await user.click(days[1]!)
    expect(days[1]).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByText('明天 06:00—次日 06:00')).toBeVisible()
    expect(screen.getByText('无明显降水')).toBeVisible()
  })

  it('puts official warnings first and says until when they last', async () => {
    show({ ...weatherStatus('rain'), warnings: [{ title: '暴雨橙色预警', level: 3, expires_at: NOW + 7200 }] })
    const items = within(await screen.findByRole('list', { name: '今天需要注意' })).getAllByRole('listitem')
    expect(items[0]).toHaveTextContent('暴雨橙色预警')
    expect(items[0]).toHaveTextContent('官方发布，有效至')
  })

  it('shows how forecasts and reminders turned out', async () => {
    show()
    const record = await screen.findByRole('region', { name: '准确度与提醒记录' })
    const rows = within(record).getAllByRole('row')
    expect(rows).toHaveLength(3)
    expect(rows[1]).toHaveTextContent('EOS 合成预报30 天1.2℃0.9℃4 个雨雪天报中 4 个，空报 1 次')
    expect(record).toHaveTextContent('说中了')
    expect(record).toHaveTextContent('没有发生')
  })

  it('explains the empty state, stale data and failing channels', async () => {
    show({ ...status, latest: null, notices: [], accuracy: { since: '', measured_days: 0, providers: [] },
      channels: [{ provider: 'qweather', kind: 'alerts', last_success_at: null, last_error: 'timeout', consecutive_failures: 4 }] })
    expect(await screen.findByText('还没有数据')).toBeVisible()
    expect(screen.getByText(/官方预警连续 4 次没取到/)).toBeVisible()
    expect(screen.getByText('还没有发过提醒。')).toBeVisible()
  })

  it('says when the forecast is old', async () => {
    show({ ...status, latest: { ...status.latest!, issued_at: NOW - 5 * 3600 } })
    expect(await screen.findByText(/之后没有取到新数据/)).toBeVisible()
  })

  it('saves reminder settings with their revision', async () => {
    const saveWeatherSettings = vi.fn().mockResolvedValue({ settings: { ...status.settings, evening_time: '21:00', revision: 2 } })
    const weather = vi.fn().mockResolvedValue(status)
    show(status, { saveWeatherSettings, weather })
    const user = userEvent.setup()
    await user.clear(await screen.findByLabelText('晚间提醒时间'))
    await user.type(screen.getByLabelText('晚间提醒时间'), '21:00')
    await user.click(screen.getByRole('checkbox', { name: /雨雪马上开始时提醒/ }))
    await user.click(screen.getByRole('button', { name: '保存提醒设置' }))
    await waitFor(() => expect(saveWeatherSettings).toHaveBeenCalledWith({ ...status.settings, evening_time: '21:00', nowcast_enabled: false }))
    await waitFor(() => expect(weather).toHaveBeenCalledTimes(2))
  })

  it('selects a searched place and saves a revisioned subscription', async () => {
    const saveWeather = vi.fn().mockResolvedValue({ subscription: { ...status.subscription, revision: 2 } })
    const api = {
      weather: vi.fn().mockResolvedValue(status),
      weatherPlaces: vi.fn().mockResolvedValue({ places: [{ label: '北京 · 北京 · 中国', latitude: 39.9, longitude: 116.4, timezone: 'Asia/Shanghai' }] }),
      saveWeather,
    } as unknown as AdminApi
    const user = userEvent.setup()
    render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
    await screen.findByLabelText('地点名称')
    await user.type(screen.getByLabelText('搜索城市或地区'), '北京')
    await user.click(screen.getByRole('button', { name: '搜索地点' }))
    await user.click(await screen.findByRole('option', { name: /北京 · 北京 · 中国/ }))
    await user.clear(screen.getByLabelText('每天早报时间'))
    await user.type(screen.getByLabelText('每天早报时间'), '08:00')
    await user.click(screen.getByRole('button', { name: '保存天气订阅' }))
    await waitFor(() => expect(saveWeather).toHaveBeenCalledWith(expect.objectContaining({
      label: '北京 · 北京 · 中国', latitude: 39.9, longitude: 116.4,
      daily_time: '08:00', revision: 1,
    })))
    expect(saveWeather.mock.lastCall?.[0]).not.toHaveProperty('id')
  })

  it('keeps settings read-only for viewers', async () => {
    const api = { weather: vi.fn().mockResolvedValue(status) } as unknown as AdminApi
    render(<WeatherPage api={api} canWrite={false} onUnauthorized={vi.fn()} />)
    expect(await screen.findByLabelText('地点名称')).toBeDisabled()
    expect(screen.getByRole('button', { name: '保存天气订阅' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '浏览器定位' })).toBeDisabled()
  })

  it('explains a denied browser location request and offers a retry', async () => {
    const original = navigator.geolocation
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: { getCurrentPosition: (_success: PositionCallback, failure: PositionErrorCallback) => failure({ code: 1, message: 'denied' } as GeolocationPositionError) },
    })
    try {
      const api = { weather: vi.fn().mockResolvedValue(status) } as unknown as AdminApi
      const user = userEvent.setup()
      render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
      await screen.findByLabelText('地点名称')
      await user.click(screen.getByRole('button', { name: '浏览器定位' }))
      expect(await screen.findByText(/浏览器拒绝了定位/)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: '浏览器定位' })).toHaveTextContent('重新请求定位')
    } finally {
      Object.defineProperty(navigator, 'geolocation', { configurable: true, value: original })
    }
  })

  it('starts browser geolocation directly from the click gesture', async () => {
    const original = navigator.geolocation
    const getCurrentPosition = vi.fn()
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true, value: { getCurrentPosition },
    })
    try {
      const api = { weather: vi.fn().mockResolvedValue(status) } as unknown as AdminApi
      const user = userEvent.setup()
      render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
      await screen.findByLabelText('地点名称')
      await user.click(screen.getByRole('button', { name: '浏览器定位' }))
      expect(getCurrentPosition).toHaveBeenCalledOnce()
    } finally {
      Object.defineProperty(navigator, 'geolocation', { configurable: true, value: original })
    }
  })

  it('uses the latest coordinate timezone response and ignores an older response', async () => {
    const original = navigator.geolocation
    let call = 0
    const pending: Array<(value: { label: string; timezone: string }) => void> = []
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: { getCurrentPosition: (success: PositionCallback) => {
        call += 1
        success({ coords: { latitude: call === 1 ? 35.7 : 40.7, longitude: call === 1 ? 139.7 : -74.0 } } as GeolocationPosition)
      } },
    })
    try {
      const resolvePlace = vi.fn().mockImplementation(() => new Promise((resolve) => pending.push(resolve)))
      const api = {
        weather: vi.fn().mockResolvedValue(status),
        weatherPlaceResolution: resolvePlace,
      } as unknown as AdminApi
      const user = userEvent.setup()
      render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
      await screen.findByLabelText('地点名称')
      await user.click(screen.getByRole('button', { name: '浏览器定位' }))
      await waitFor(() => expect(resolvePlace).toHaveBeenCalledTimes(1))
      await user.click(screen.getByRole('button', { name: '浏览器定位' }))
      await waitFor(() => expect(resolvePlace).toHaveBeenCalledTimes(2))
      expect(resolvePlace.mock.calls).toEqual([[35.7, 139.7], [40.7, -74]])
      pending[1]?.({ label: '美国 · 纽约', timezone: 'America/New_York' })
      await waitFor(() => expect(screen.getByLabelText('时区')).toHaveValue('America/New_York'))
      pending[0]?.({ label: '日本 · 东京', timezone: 'Asia/Tokyo' })
      await waitFor(() => expect(screen.getByLabelText('时区')).toHaveValue('America/New_York'))
      expect(screen.getByLabelText('地点名称')).toHaveValue('美国 · 纽约')
    } finally {
      Object.defineProperty(navigator, 'geolocation', { configurable: true, value: original })
    }
  })

  it('retains the existing timezone and asks for review when coordinate lookup fails', async () => {
    const original = navigator.geolocation
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: { getCurrentPosition: (success: PositionCallback) => success({ coords: { latitude: 35.7, longitude: 139.7 } } as GeolocationPosition) },
    })
    try {
      const api = {
        weather: vi.fn().mockResolvedValue(status),
        weatherPlaceResolution: vi.fn().mockRejectedValue(new Error('lookup unavailable')),
      } as unknown as AdminApi
      const user = userEvent.setup()
      render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
      await screen.findByLabelText('地点名称')
      await user.click(screen.getByRole('button', { name: '浏览器定位' }))
      expect(await screen.findByText(/无法自动确认该坐标的时区/)).toBeInTheDocument()
      expect(screen.getByLabelText('时区')).toHaveValue('Asia/Shanghai')
    } finally {
      Object.defineProperty(navigator, 'geolocation', { configurable: true, value: original })
    }
  })

  it('fills a coordinate name without changing the selected coordinates', async () => {
    const api = {
      weather: vi.fn().mockResolvedValue(status),
      weatherPlaceResolution: vi.fn().mockResolvedValue({ label: '北京市 · 昌平', timezone: 'Asia/Shanghai' }),
    } as unknown as AdminApi
    const user = userEvent.setup()
    render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
    await screen.findByLabelText('地点名称')
    await user.click(screen.getByRole('button', { name: '识别地名' }))
    await waitFor(() => expect(screen.getByLabelText('地点名称')).toHaveValue('北京市 · 昌平'))
    expect(screen.getByLabelText('纬度')).toHaveValue(status.subscription.latitude)
    expect(screen.getByLabelText('经度')).toHaveValue(status.subscription.longitude)
  })

  it('preserves a name and timezone edited while lookup is pending', async () => {
    let resolve: (value: { label: string; timezone: string }) => void = () => undefined
    const resolvePlace = vi.fn().mockImplementation(() => new Promise((done) => { resolve = done }))
    const api = {
      weather: vi.fn().mockResolvedValue(status),
      weatherPlaceResolution: resolvePlace,
    } as unknown as AdminApi
    const user = userEvent.setup()
    render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
    await screen.findByLabelText('地点名称')
    await user.click(screen.getByRole('button', { name: '识别地名' }))
    await waitFor(() => expect(resolvePlace).toHaveBeenCalledTimes(1))
    await user.clear(screen.getByLabelText('地点名称'))
    await user.type(screen.getByLabelText('地点名称'), '沙河校区')
    await user.clear(screen.getByLabelText('时区'))
    await user.type(screen.getByLabelText('时区'), 'UTC')
    resolve({ label: '北京市 · 昌平', timezone: 'Asia/Shanghai' })
    await screen.findByText(/已识别附近行政区域/)
    expect(screen.getByLabelText('地点名称')).toHaveValue('沙河校区')
    expect(screen.getByLabelText('时区')).toHaveValue('UTC')
  })

  it('resolves timezone but asks for a name when no place provider is available', async () => {
    const api = {
      weather: vi.fn().mockResolvedValue(status),
      weatherPlaceResolution: vi.fn().mockResolvedValue({ label: null, timezone: 'Asia/Tokyo' }),
    } as unknown as AdminApi
    const user = userEvent.setup()
    render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
    await screen.findByLabelText('地点名称')
    await user.click(screen.getByRole('button', { name: '识别地名' }))
    await screen.findByText(/暂未识别到地名/)
    expect(screen.getByLabelText('地点名称')).toHaveValue(status.subscription.label)
    expect(screen.getByLabelText('时区')).toHaveValue('Asia/Tokyo')
  })

  it('keeps legacy coordinate labels out of the title and shows coordinates separately', async () => {
    const api = { weather: vi.fn().mockResolvedValue({ ...status, subscription: {
      ...status.subscription, label: '地图坐标 纬度 40.1563，经度 116.2836',
    } }) } as unknown as AdminApi
    render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
    expect(await screen.findByRole('heading', { name: '本地天气 · 已选地点' })).toBeVisible()
    expect(screen.getByText('纬度 40.1561')).toBeVisible()
    expect(screen.getByText('经度 116.2836')).toBeVisible()
  })

  it('ignores a delayed browser position after manual coordinate selection', async () => {
    const original = navigator.geolocation
    let complete: PositionCallback = () => undefined
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true, value: { getCurrentPosition: (success: PositionCallback) => { complete = success } },
    })
    try {
      const api = { weather: vi.fn().mockResolvedValue(status) } as unknown as AdminApi
      const user = userEvent.setup()
      render(<WeatherPage api={api} canWrite onUnauthorized={vi.fn()} />)
      await screen.findByLabelText('地点名称')
      await user.click(screen.getByRole('button', { name: '浏览器定位' }))
      expect(screen.getByRole('button', { name: '保存天气订阅' })).toBeDisabled()
      await user.clear(screen.getByLabelText('纬度'))
      await user.type(screen.getByLabelText('纬度'), '35.7')
      complete({ coords: { latitude: 40.7, longitude: -74 } } as GeolocationPosition)
      expect(screen.getByLabelText('纬度')).toHaveValue(35.7)
      expect(screen.getByRole('button', { name: '保存天气订阅' })).toBeEnabled()
    } finally {
      Object.defineProperty(navigator, 'geolocation', { configurable: true, value: original })
    }
  })
})
