import { expect, test } from '@playwright/test'
import { expectReadable, mockApi, now } from './mockApi'
import * as sample from '../src/testing/fixtures'

// Every page at the sizes it is used in, in both themes.
const pages: Array<[string, string, string]> = [
  ['today', '/', '推送给你的'], ['digests', '/digests', '共 60 期'], ['digest', '/digests/daily%3A2026-12-27', '要闻'], ['weekly', '/digests?kind=weekly', '12月21日 – 12月27日'], ['review', '/digests/weekly%3A2026-12-27', '休战延期，芯片另走一轨'], ['review-plain', '/digests/weekly%3A2026-12-20', '最重要的事'], ['news', '/news', '日本央行把利率提高到 1.25%'], ['event', '/news/truce', '新进展'],
  ['message', '/events/1201', '新进展'], ['message-weather', '/events/1198', '未来几天'], ['message-source', '/events/1199', '看这个来源的情况'], ['messages', '/events', '共 982 条'],
  ['social', '/#/social', '某超市用猪肉冒充卤牛腱出售'], ['weather', '/#/weather', '未来几天'], ['reminders', '/#/reminders', '交供暖费'], ['more', '/#/maintenance', '一切正常'],
  ['sources', '/#/sources', 'Bloomberg · Markets'], ['source', '/#/sources?source=economist_finance', '连续失败'], ['source-add', '/#/sources?add=1', 'The Wall Street Journal'], ['settings', '/#/settings', '更关心哪里'],
  ['notifications', '/#/notifications', '哪类消息发到哪里'], ['attention', '/#/attention', '差一点就推送'], ['ai', '/#/ai', '每项工作用哪个模型'], ['digest-runs', '/#/digest-runs', '每期最多试 5 次'], ['add-event', '/#/add-event', '创建并发送'], ['users', '/#/users', '新增用户'],
]
const at = now()
const chain = { default: ['gpt-6-luna', 'gpt-6.1-terra'], resolved: ['gpt-6-luna', 'gpt-6.1-terra'] }
const model = (model_id: string, extra: object = {}) => ({ model_id, display_name: model_id, kind: 'text', available: true, first_seen_at: at - 90 * 86400, last_seen_at: at, failures: 0, blocked_until: 0, error_kind: null, error: null, last_ok_at: at - 90, last_failed_at: null, trial: null, ...extra })
const answers = {
  '/api/notifications': { policy: { destinations: [{ id: 'news', topic: 'eos-news', label: '新闻与日报', description: '' }, { id: 'weather', topic: 'eos-weather', label: '天气', description: '' }], routes: { news: 'news', weather: 'weather', reminders: 'news', system: null }, fallback: 'news' }, revision: 27, allowed_topics: ['eos-news', 'eos-weather', 'eos-system'], base_url: 'https://ntfy.example.com', topics: [{ topic: 'eos-news', counts: { delivered: 9, dead: 1 }, latest: { id: 1201, status: 'delivered', created_at: at, delivered_at: at, last_error: null } }] },
  '/api/outbox': { alerts: [{ id: 700, rule_id: 'digest.daily', topic: 'eos-news', title: '11 月 3 日的日报', message: '当晚通知服务不通，这一期没有送到。', status: 'dead', attempts: 12, priority: 3, created_at: at - 55 * 86400, last_error: 'HTTP 503' }, { id: 699, rule_id: 'weather.daily', topic: 'eos-weather', title: '今日天气', message: '晴，3~12℃', status: 'dead', attempts: 12, priority: 3, created_at: at - 55 * 86400 }], pagination: { next_cursor: null } },
  '/api/attention': { settings: { enabled: true, push_score: 66, corroborated_score: 60, corroborated_publishers: 3, urgent_score: 84, max_age_minutes: 480, daily_limit: 8, story_cooldown_hours: 20, gated_rules: [] }, revision: 2, window_hours: 48, totals: { push: 1, hold: 31, suppress: 6 }, unassessed: 0, learned: null, decisions: [
    { event_key: 'truce', outcome: 'suppress', score: 94, push_score: 92, priority: 5, publishers: 4, reasons: ['停火进展', '4 家独立媒体报道'], headline: 'US and China agree 6-month extension to trade truce', headline_zh: '中美同意将贸易休战延长六个月', reason_zh: '为关税谈判争取时间，直接影响两国贸易与供应链预期。', last_push_at: at - 7200, decided_at: at - 60, verdict: 'push' },
    { event_key: 'bank', outcome: 'hold', score: 58, push_score: null, priority: null, publishers: 2, reasons: ['并购', '未达到推送线 66'], headline: 'Dubai lender takes control', headline_zh: '迪拜国民银行换股控股迪拜伊斯兰银行', reason_zh: '海湾银行业整合，影响范围有限。', last_push_at: null, decided_at: at - 900 }] },
  '/api/ai': { settings: { triage_headlines: true, review_pushes: true, review_digest: true, link_events: true, sort_hot_topics: true, daily_calls: 1500, models: {} }, revision: 5, server_time: at, catalogue_at: at - 600, waiting_review: 0, links: { checked: 812, same: 96 },
    models: [model('gpt-6.1-terra', { trial: { tested_at: at - 7200, duration_ms: 6400, review_right: 12, review_total: 12, link_right: 15, link_total: 15, cost_usd: 0.0061, digest_sample: '今天有两件大事。\n【央行】日本央行加息。 [1]\n【贸易】中美休战延长六个月。 [2]' } }), model('gpt-6-luna')], families: [{ value: 'latest:luna', family: 'luna', current: 'gpt-6-luna' }], tasks: { triage: chain, review: chain, link: chain, social: chain, digest: chain },
    gateway: { failures: 0, blocked_until: 0, kind: null, error: null, last_ok_at: at - 90, last_failed_at: null }, usage: [{ budget_day: new Date(at * 1000).toISOString().slice(0, 10), purpose: 'link', model: 'gpt-6-luna', calls: 214, items: 690, failed: 3, input_tokens: 142000, output_tokens: 21000, average_ms: 4300 }] },
  '/api/digest-runs': { runs: [{ digest_key: 'daily:2026-12-27', state: 'ai_published', published_version: 1, generation_kind: 'api', published_at: at - 3600, reserved_attempts: 1, retry: null, attempts: [], attempt_history_available: true, can_retry_now: false }] },
  '/api/users': { users: [{ id: 1, username: 'owner', display_name: 'Owner', role: 'admin', enabled: true, created_at: at, updated_at: at, last_login_at: at - 600, active_sessions: 2 }] },
  '/api/users/audit': { audit: [{ id: 1, user_id: 1, username: 'owner', action: 'login', actor: 'self', details: {}, created_at: at - 600 }] },
  '/api/source-health/economist_finance': { health: { source_id: 'economist_finance', as_of: at, current: { source_id: 'economist_finance', last_success_at: at - 7 * 3600, consecutive_failures: 41, last_error: 'HTTP 403' }, polling: { attempts: 9100, successes: 9010, failures: 90, success_rate: 0.99 }, evidence: { since: at - 604800, until: at, observations_24h: 0, observations_7d: 9, with_full_text: 0, full_text_coverage: 0, content_jobs: { dead: 2 }, content_failure_kinds: { http_403: 2 } } } },
  '/api/status': sample.status(at, { version: '', problems: [] }),
}

for (const [name, address, text] of pages) {
  test(`${name} is readable at every size and in both themes`, async ({ page }, testInfo) => {
    const { strangers } = await mockApi(page, { answers })
    const errors: string[] = []
    page.on('console', (entry) => { if (entry.type() === 'error') errors.push(entry.text()) })
    page.on('pageerror', (error) => errors.push(error.message))
    const desktop = testInfo.project.name === 'chromium'
    if (!desktop) await page.setViewportSize({ width: 390, height: 844 })
    await page.goto(address)
    await expect(page.getByText(text).first()).toBeVisible()
    for (const colorScheme of ['light', 'dark'] as const) {
      await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' })
      if (desktop) await page.setViewportSize({ width: 1280, height: 800 })
      await page.screenshot({ path: testInfo.outputPath(`${name}-${colorScheme}.png`) })
      await page.screenshot({ path: testInfo.outputPath(`${name}-${colorScheme}-full.png`), fullPage: true })
    }
    await page.evaluate(() => document.querySelectorAll('main details').forEach((node) => { (node as HTMLDetailsElement).open = true }))
    await expectReadable(page)
    if (!desktop) { await page.setViewportSize({ width: 360, height: 740 }); await expectReadable(page) }
    expect(strangers).toEqual([])
    expect(errors).toEqual([])
  })
}
