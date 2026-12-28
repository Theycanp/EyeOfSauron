import type { WeatherStatus } from '../../shared/types'
import { useConsole } from '../../shared/console'
import { useResource, type Resource } from '../../shared/resource'

export function useWeather(): Resource<WeatherStatus> {
  const { api } = useConsole()
  return useResource('weather', () => api.weather(), { every: 300, fresh: 60 })
}
