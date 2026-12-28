import type { AnalysisConfig, DigestConfig } from '../../shared/types'

export const digestDefaults = { enabled: false, timezone: 'Asia/Shanghai', daily_time: '20:00', item_limit: 50, notify: true, public_base_url: '', api_summary: true } satisfies DigestConfig

const labels: Record<string, string> = {
  EAST_ASIA: '东亚', SOUTHEAST_ASIA: '东南亚', SOUTH_ASIA: '南亚', CENTRAL_ASIA: '中亚', MIDDLE_EAST: '中东', EUROPE: '欧洲', NORTH_AMERICA: '北美', SOUTH_AMERICA: '南美',
  AFRICA: '非洲', AUSTRALIA_OCEANIA: '大洋洲', GLOBAL: '全球', OTHER: '其他', CN: '中国', JP: '日本', US: '美国', KR: '韩国', UK: '英国', EU: '欧盟', RU: '俄罗斯', IN: '印度',
}

export function regionLabel(region: string): string { return labels[region] || region }

const macroDefaults = { EAST_ASIA: 5, NORTH_AMERICA: 4, EUROPE: 4, AUSTRALIA_OCEANIA: 4, MIDDLE_EAST: 3, SOUTHEAST_ASIA: 3, SOUTH_AMERICA: 2, AFRICA: 2, GLOBAL: 3, OTHER: 3 }

/** What is stored is all there is. A single country outweighs its region, so adding defaults to it would change the ranking. */
export function regionWeights(analysis: AnalysisConfig): Record<string, number> {
  const stored = analysis.region_weights
  return stored && Object.keys(stored).length ? { ...stored } : { ...macroDefaults }
}
