import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { WeatherHour } from '../../shared/types'
import { ForecastChart } from './ForecastChart'

const start = 1790805600
const hours: WeatherHour[] = [
  { at: start, temperature: -2, precipitation: 0, rain_probability: 0, weather_code: 0, condition: '晴' },
  { at: start + 3600, temperature: 0, precipitation: 1.2, rain_probability: 80, phase: 'snow', weather_code: 73, condition: '中雪' },
  { at: start + 7200, temperature: 2, precipitation: 0, rain_probability: 10, weather_code: 0 },
]
const props = { timezone: 'Asia/Shanghai', now: start, start, title: '今天' }

describe('ForecastChart', () => {
  it('lets the reader inspect a snow hour without mixing temperature and rain scales', () => {
    render(<ForecastChart {...props} hours={hours} />)
    expect(screen.getByText('气温 · °C')).toBeVisible()
    expect(screen.getByText('雨雪 · mm/h')).toBeVisible()
    fireEvent.change(screen.getByRole('slider', { name: '选择预报小时' }), { target: { value: '1' } })
    const detail = screen.getByLabelText('选中小时天气')
    expect(detail).toHaveTextContent('今天 07:00')
    expect(detail).toHaveTextContent('0°C')
    expect(detail).toHaveTextContent('雪 1.2 mm/h')
    expect(detail).toHaveTextContent('80% 的模型认为有雨雪')
  })

  it('keeps missing precipitation distinct from zero and breaks the line at missing hours', () => {
    render(<ForecastChart {...props} hours={[hours[0]!, { at: start + 7200, temperature: 1, precipitation: null, rain_probability: null }]} />)
    fireEvent.change(screen.getByRole('slider'), { target: { value: '1' } })
    expect(screen.getByLabelText('选中小时天气')).toHaveTextContent('降水量待获取')
    expect(screen.getByLabelText('选中小时天气')).toHaveTextContent('概率待获取')
    expect(screen.getByRole('img').querySelectorAll('.temperature-line')).toHaveLength(2)
  })

  it('reselects a valid hour when a refreshed forecast replaces the selected data', () => {
    const view = render(<ForecastChart {...props} hours={hours} />)
    fireEvent.change(screen.getByRole('slider'), { target: { value: '2' } })
    view.rerender(<ForecastChart {...props} hours={[hours[0]!]} />)
    expect(screen.getByRole('slider')).toHaveValue('0')
    expect(screen.getByLabelText('选中小时天气')).toHaveTextContent('06:00')
  })

  it('draws the high and low as faint lines and names the rain', () => {
    render(<ForecastChart {...props} hours={hours} />)
    expect(screen.getByText('最高 2°')).toBeVisible()
    expect(screen.getByText('最低 -2°')).toBeVisible()
    expect(screen.getByText('大雪')).toBeVisible()
    expect(screen.getByText('今天 06:00—次日 06:00')).toBeVisible()
  })

  it('leaves out hours of other days and does not invent a forecast', () => {
    render(<ForecastChart {...props} hours={[{ ...hours[0]!, at: start - 3600 }]} />)
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
    expect(screen.getByText(/暂无逐小时预报/)).toBeVisible()
  })

  it('covers six to six, names the day after midnight and says when it stays dry', () => {
    render(<ForecastChart {...props} hours={Array.from({ length: 48 }, (_, index) => ({ ...hours[0]!, at: start + index * 3600 }))} />)
    expect(screen.getByText('无明显降水')).toBeVisible()
    fireEvent.change(screen.getByRole('slider'), { target: { value: '23' } })
    expect(screen.getByLabelText('选中小时天气')).toHaveTextContent(/周. 05:00/)
  })
})
