import type { WeatherStatus } from '../../shared/types'

/** 2026-12-28 09:00 in Beijing. */
export const NOW = 1798419600

export function weatherStatus(mode: 'dry' | 'rain' | 'snow' = 'dry', now = NOW): WeatherStatus {
  const start = Math.floor((now + 2 * 3600) / 86400) * 86400 - 2 * 3600  // 06:00 in Beijing
  const wet = mode !== 'dry'
  const date = (offset: number) => new Date((now + 8 * 3600 + offset * 86400) * 1000).toISOString().slice(0, 10)
  const base = mode === 'rain' ? 12 : -4
  return {
    subscription: {
      id: 'home', label: '北京市 · 东城', latitude: 39.9042, longitude: 116.4074, timezone: 'Asia/Shanghai',
      daily_time: '07:00', daily_enabled: true, alerts_enabled: true, revision: 1,
    },
    settings: { evening_enabled: true, evening_time: '20:30', nowcast_enabled: true, quiet_enabled: false, quiet_start: '23:00', quiet_end: '07:00', cold_drop: 6, revision: 1 },
    latest: {
      issued_at: now - 600, generated_at: now, date: date(0), weather_date: date(0), sources: ['ecmwf_ifs', 'icon_seamless', 'qweather'],
      current: { observed_at: now - 480, temperature: base, text: wet ? '阴' : '晴', precipitation: 0, humidity: 44, wind_speed: 13, wind_scale: 3, wind_direction_name: '东北', feels_like: base - 4, visibility: 30 },
      hours: Array.from({ length: 160 }, (_, index) => ({
        at: start + index * 3600, temperature: base + Math.round(Math.sin(index / 24 * 2 * Math.PI) * 40) / 10,
        precipitation: wet && index >= 9 && index < 15 ? 1.2 : 0, rain_probability: wet && index >= 8 && index < 16 ? 90 : 0,
        wind_gust: 24, weather_code: wet && index >= 9 && index < 15 ? mode === 'snow' ? 73 : 61 : 0,
        phase: mode === 'snow' ? 'snow' : 'rain', condition: wet && index >= 9 && index < 15 ? mode === 'snow' ? '中雪' : '小雨' : '晴',
      })),
      days: Array.from({ length: 7 }, (_, index) => ({
        date: date(index), starts_at: start + index * 86400, weekday: ['周一', '周二', '周三', '周四', '周五', '周六', '周日'][index]!, condition: index === 0 && wet ? mode === 'snow' ? '有中雪' : '有雨' : '晴',
        low: base - 2 - index, high: base + 7 - index, precipitation: index === 0 && wet ? 7.2 : 0, snow_amount: index === 0 && mode === 'snow' ? 7.2 : 0,
        wet_chance: index === 0 && wet ? 80 : 0, wind_gust: index === 3 ? 67 : 25, gust_scale: index === 3 ? 8 : 4, weather_code: 0,
        uv_index: 2, wet_from: null, wet_until: null,
      })),
      hazards: [
        ...(wet ? [{ kind: mode === 'snow' ? 'snow' as const : 'rain' as const, date: date(0), level: 2, phrase: mode === 'snow' ? '有中雪' : '有雨', detail: '15–21 点，约 7 毫米，概率约 80%' }] : []),
        { kind: 'wind', date: date(3), level: 2, phrase: '阵风 8–9 级', detail: '阵风可达 8–9 级' },
      ],
      air_quality: { observed_at: now, aqi: 32, category: '优', pollutant: '', pm2_5: 14, pm10: 32, scale: 'cn' },
      sun: { sunrise: now - 5040, sunset: now + 28560, noon_at: now + 11760, noon_elevation: 26.6, elevation: 12.1, azimuth: 134 },
      moon: { phase: '亏凸月', moonrise: '22:06', moonset: '10:37' },
      calendar: { lunar: '农历2026年11月20日', festivals: '' },
      nowcast: { issued_at: now, total: 0, slots: [[now, 0]] },
    },
    last_success_at: now, last_daily_date: date(0),
    channels: [{ provider: 'qweather', kind: 'alerts', last_success_at: now, last_error: null, consecutive_failures: 0 }],
    accuracy: { since: date(-30), measured_days: 30, providers: [
      { provider: 'single_model', lead_days: 1, days: 30, low: 2.3, high: 1.1, rain_hit: 2, rain_missed: 2, rain_false: 1 },
      { provider: 'eos', lead_days: 1, days: 30, low: 1.2, high: 0.9, rain_hit: 4, rain_missed: 0, rain_false: 1 },
      { provider: 'eos', lead_days: 3, days: 28, low: 1.9, high: 1.5, rain_hit: 3, rain_missed: 1, rain_false: 2 },
    ] },
    notices: [
      { id: 2, kind: 'evening', level: 1, title: '明天有雨 · 东城', created_at: now - 86400, outcome: 'true' },
      { id: 1, kind: 'nowcast', level: 1, title: '约 20 分钟后下雨 · 东城', created_at: now - 90000, outcome: 'false' },
    ],
    warnings: [],
  }
}
