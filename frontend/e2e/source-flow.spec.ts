import { expect, test, type Page } from '@playwright/test'
import * as sample from '../src/testing/fixtures'
import { expectReadable, mockApi, now, type Answers } from './mockApi'

const isPhone = (page: Page) => (page.viewportSize()?.width || 0) <= 900
/** The menu on a wide screen, the bar under the thumb on a phone. */
const menu = (page: Page) => page.getByRole('navigation', { name: isPhone(page) ? '底部导航' : '主导航' })

test('a notification survives the login and opens the whole event in one tap', async ({ page }) => {
  const { strangers } = await mockApi(page, { signedIn: false })
  await page.goto('/events/1201')
  await expect(page.getByRole('heading', { name: '欢迎回到 EyeOfSauron' })).toBeVisible()
  await page.getByLabel('用户名').fill('owner')
  await page.getByLabel('密码').fill('correct-horse-battery')
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByRole('heading', { name: '中美同意将贸易休战延长六个月' })).toBeInViewport()
  await expect(page.getByText('已经证实，不是传言')).toBeInViewport()
  await expect(page.getByRole('region', { name: '全部报道' }).getByRole('link').first()).toHaveAttribute('href', 'https://example.com/statement')
  await page.getByRole('link', { name: /这件事的前情/ }).click()
  await expect(page).toHaveURL(/\/news\/truce-first$/)
  await page.goBack()
  await expect(page.getByRole('heading', { name: '中美同意将贸易休战延长六个月' })).toBeVisible()
  // Nothing was open before the notification: "返回" leads to all messages instead of out of the console.
  await page.getByRole('button', { name: '返回' }).click()
  await expect(page.getByText('共 982 条')).toBeVisible()
  expect(strangers).toEqual([])
})

test('the first page shows today in one screen and asks for nothing else', async ({ page }) => {
  await mockApi(page)
  const asked = new Set<string>()
  page.on('request', (request) => { const path = new URL(request.url()).pathname; if (path.startsWith('/api/')) asked.add(path) })
  await page.goto('/')
  await expect(page.getByRole('link', { name: /今天多云，明早有小雪/ })).toBeInViewport()
  await expect(page.getByRole('link', { name: /中美同意将贸易休战延长六个月/ })).toBeInViewport()
  await expect(page.getByRole('link', { name: /日本央行把利率提高到/ })).toBeInViewport({ ratio: 0.3 })
  expect([...asked].sort()).toEqual(['/api/auth/session', '/api/status', '/api/today'])
})

test('every address of the former console still opens', async ({ page }) => {
  await mockApi(page)
  for (const [address, title] of [['/#/overview', '今天'], ['/#/events', '消息'], ['/daily-events?hours=72&sort=importance', '新闻'], ['/#/daily-events', '新闻'], ['/#/digests', '日报'], ['/#/source-quality', '监测来源'], ['/#/settings', '设置'], ['/#/weather', '天气']]) {
    await page.goto('about:blank')
    await page.goto(address!)
    await expect(page.getByRole('heading', { level: 1, name: title })).toBeVisible()
  }
})

test('going back returns to the same line of a long list', async ({ page }) => {
  await mockApi(page)
  await page.goto('/')
  if (isPhone(page)) await menu(page).getByRole('link', { name: '更多' }).click()
  await page.getByRole('link', { name: /^消息/ }).first().click()
  const old = page.locator('a[href="/events/1170"]')
  await expect(async () => { await page.mouse.wheel(0, 1500); await expect(old).toBeVisible({ timeout: 200 }) }).toPass()
  await old.scrollIntoViewIfNeeded()
  await page.waitForTimeout(300)
  const line = await page.evaluate(() => window.scrollY)
  await page.route('**/api/alerts/1170', (route) => route.fulfill({ json: sample.newsAlert(now()) }))
  await old.click()
  await expect(page.getByRole('article', { name: '消息详情' })).toBeVisible()
  expect(await page.evaluate(() => window.scrollY)).toBe(0)
  await page.goBack()
  await expect(old).toBeInViewport()
  expect(Math.abs(await page.evaluate(() => window.scrollY) - line)).toBeLessThan(5)
})

/** On a phone the digests are one step further away. */
async function openDigests(page: Page) {
  if (!isPhone(page)) return menu(page).getByRole('link', { name: '日报' }).click()
  await menu(page).getByRole('link', { name: '更多' }).click()
  await page.getByRole('link', { name: /^日报 每晚/ }).click()
}

test('the menu closes an open digest and a citation jumps to its item and back', async ({ page }) => {
  await mockApi(page)
  await page.goto('/')
  await openDigests(page)
  await page.getByRole('link', { name: /12月27日/ }).first().click()
  await expect(page).toHaveURL(/\/digests\/daily%3A2026-12-27$/)
  await page.getByRole('link', { name: '看第 4 条' }).click()
  await expect(page.locator('#item-4')).toBeInViewport()
  await page.goBack()
  await expect(page.getByRole('link', { name: '看第 4 条' })).toBeInViewport()
  await openDigests(page)
  await expect(page.getByText('共 60 期')).toBeVisible()
  await expect(page.getByRole('article', { name: '日报内容' })).toHaveCount(0)
})

test('half an answer or a lost network never blanks the console', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/sources')
  await expect(page.getByText('Bloomberg · Markets')).toBeVisible()
  await page.route('**/api/config', (route) => route.fulfill({ body: '{"managed": {"sources": [', contentType: 'application/json' }))
  await page.getByRole('button', { name: '刷新' }).click()
  await expect(page.getByText(/收到的数据不完整，请重试，显示的是 \d\d:\d\d 的内容/)).toBeVisible()
  await expect(page.getByText('Bloomberg · Markets')).toBeVisible()
  await page.route('**/api/**', (route) => route.abort())
  await page.getByRole('button', { name: '刷新' }).click()
  await expect(page.getByText(/网络不通，显示的是/)).toHaveCount(1)
  await expect(page.getByText('Failed to fetch')).toHaveCount(0)
  await expectReadable(page)
})

test('the theme follows the system until one is chosen', async ({ page }) => {
  await mockApi(page)
  const background = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor)
  await page.emulateMedia({ colorScheme: 'light' })
  await page.goto('/#/settings')
  const light = await background()
  await page.emulateMedia({ colorScheme: 'dark' })
  const dark = await background()
  expect(dark).not.toBe(light)
  await page.getByRole('group', { name: '外观' }).getByRole('button', { name: '浅色' }).click()
  expect(await background()).toBe(light)
  await page.reload()
  await expect(page.getByRole('button', { name: '浅色' })).toHaveAttribute('aria-pressed', 'true')
  expect(await background()).toBe(light)
})

test('the console can be installed and reuses its window', async ({ page, request }) => {
  await mockApi(page)
  await page.goto('/')
  const address = await page.locator('link[rel=manifest]').getAttribute('href')
  const manifest = await (await request.get(address!)).json() as { name: string; start_url: string; display: string; launch_handler: unknown; icons: Array<{ src: string; sizes: string; purpose?: string }> }
  expect(manifest).toMatchObject({ name: 'EOS', start_url: '/', display: 'standalone', launch_handler: { client_mode: 'navigate-existing' } })
  expect(manifest.icons.map((icon) => [icon.sizes, icon.purpose])).toEqual([['192x192', undefined], ['512x512', undefined], ['512x512', 'maskable']])
  for (const src of [...manifest.icons.map((icon) => icon.src), '/apple-touch-icon.png']) {
    const answer = await request.get(src)
    expect(answer.headers()['content-type']).toBe('image/png')
  }
})

test('weather: a new place, a new time and the hours of the day', async ({ page }) => {
  const at = now()
  let subscription = sample.weatherStatus('snow', at).subscription
  let settings = sample.weatherStatus('snow', at).settings
  let waiting = 0
  const { strangers } = await mockApi(page)
  await page.route('**/api/weather', (route) => {
    if (route.request().method() === 'POST') {
      subscription = { ...subscription, ...route.request().postDataJSON() as object, revision: subscription.revision + 1 }
      waiting = 1
      return route.fulfill({ json: { subscription } })
    }
    const value = sample.weatherStatus('snow', now())
    return route.fulfill({ json: { ...value, subscription, settings, latest: waiting-- > 0 ? null : value.latest } })
  })
  await page.route('**/api/weather/settings', (route) => { settings = { ...settings, ...route.request().postDataJSON() as object, revision: settings.revision + 1 }; return route.fulfill({ json: { settings } }) })
  await page.route('**/api/weather/places**', (route) => route.fulfill({ json: { places: [{ label: '北京市天安门', latitude: 39.905, longitude: 116.397, timezone: 'Asia/Shanghai' }] } }))
  await page.route('**/api/weather/place-resolution**', (route) => route.fulfill({ json: { label: '北京市 · 东城', timezone: 'Asia/Shanghai', provider: 'QWeather', precision: 'administrative' } }))
  await page.goto('/#/weather')
  await expect(page.getByRole('region', { name: '未来几天' }).getByRole('listitem')).toHaveCount(7)
  await expect(page.getByRole('list', { name: '今天需要注意' })).toContainText('有中雪')
  const slider = page.getByRole('slider', { name: '选择预报小时' })
  await slider.focus()
  await slider.press('Home')
  for (let step = 0; step < 10; step += 1) await slider.press('ArrowRight')
  await expect(page.getByLabel('选中小时天气')).toContainText('雪 1.2 mm/h')
  if (isPhone(page)) {
    const timeline = page.getByRole('region', { name: '天气时间轴', exact: true })
    expect(await timeline.evaluate((node) => node.scrollWidth > node.clientWidth)).toBe(true)
  }
  await page.getByText('地点、早报和提醒设置').click()
  await page.getByRole('checkbox', { name: /夜里只收不响/ }).check()
  await page.getByLabel('安静时间从').fill('22:30')
  await page.getByRole('button', { name: '保存提醒设置' }).click()
  await expect(page.getByText('提醒设置已保存。')).toBeVisible()
  expect([settings.quiet_enabled, settings.quiet_start]).toEqual([true, '22:30'])
  await page.locator('.weather-map').click({ position: { x: 140, y: 110 } })
  await expect(page.getByLabel('地点名称')).toHaveValue('北京市 · 东城')
  await page.getByLabel('搜索城市或地区').fill('天安门')
  await page.getByRole('button', { name: '搜索地点' }).click()
  await page.getByRole('option', { name: /北京市天安门/ }).click()
  await page.getByLabel('每天早报时间').fill('08:00')
  await page.getByRole('button', { name: '保存地点和早报' }).click()
  await expect(page.getByText('已保存，并读到了新地点的天气。')).toBeVisible({ timeout: 10_000 })
  await expect(page.getByRole('heading', { name: '北京市天安门' })).toBeVisible()
  await expectReadable(page)
  expect(strangers).toEqual([])
})

test('weather: a blocked map leaves search and coordinates usable', async ({ page }) => {
  await mockApi(page)
  await page.route('https://tile.openstreetmap.org/**', (route) => route.abort())
  await page.goto('/#/weather')
  await page.getByText('地点、早报和提醒设置').click()
  await expect(page.getByText('地图暂时不可用，请使用搜索或下方坐标输入。你仍可以保存坐标。')).toBeVisible()
  await expect(page.getByLabel('纬度')).toBeEnabled()
})

test('a news source is added without a rule, against the revision the form was opened with', async ({ page }) => {
  await mockApi(page)
  let saved: Record<string, unknown> | null = null
  await page.route('**/api/source-bundles', (route) => {
    expect(route.request().headers()['if-match']).toBe('"27"')
    saved = route.request().postDataJSON() as Record<string, unknown>
    return route.fulfill({ json: { revision: 28 } })
  })
  await page.route('**/api/test-source', (route) => route.fulfill({ status: 202, json: { job: { id: 'test-job', status: 'queued' } } }))
  await page.route('**/api/jobs/test-job', (route) => route.fulfill({ json: { job: { id: 'test-job', status: 'succeeded', result: { observations: 3, elapsed_ms: 40, warnings: [] } } } }))
  await page.goto('/#/sources')
  await page.getByRole('link', { name: '添加来源' }).click()
  await page.getByRole('searchbox', { name: '搜索新闻目录' }).fill('wall street')
  await page.getByRole('button', { name: '添加 The Wall Street Journal 市场' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText(/由重要性判断决定是否推送/)).toBeVisible()
  await expectReadable(page)
  await dialog.getByRole('button', { name: '测试连接' }).click()
  await expect(dialog.getByText('连接成功，读到 3 条，用了 0.0 秒')).toBeVisible()
  expect(saved).toBeNull()
  await page.route('**/api/config', (route) => route.fulfill({ json: { ...sample.config(now()), revision: { revision: 40 } } }))
  await page.evaluate(() => { document.dispatchEvent(new Event('visibilitychange')) })
  await dialog.getByRole('button', { name: '保存来源' }).click()
  await expect(dialog).toBeHidden()
  expect(saved).toMatchObject({ source: { id: 'wsj_markets', enabled: true, settings: { catalog_entry: 'wsj' } }, rule: null })
})

test('unsaved changes are not lost by a tap on the menu', async ({ page }) => {
  await mockApi(page)
  await page.goto('/#/settings')
  await page.getByLabel('生成时间').fill('21:15')
  page.once('dialog', (dialog) => dialog.dismiss())
  await menu(page).getByRole('link', { name: '今天' }).click()
  await expect(page.getByLabel('生成时间')).toHaveValue('21:15')
  page.once('dialog', (dialog) => dialog.accept())
  await menu(page).getByRole('link', { name: '今天' }).click()
  await expect(page.getByRole('heading', { level: 1, name: '今天' })).toBeVisible()
})

test('messages that did not arrive can be sent again or deleted', async ({ page }) => {
  await mockApi(page)
  let state = 'dead'
  const alert = { id: 42, rule_id: 'test', topic: 'eos-news', title: '没送到的日报', message: '内容', status: 'dead', attempts: 12, priority: 3, created_at: 1_798_000_000, last_error: 'Service unavailable' }
  await page.route('**/api/notifications', (route) => route.fulfill({ status: 503, json: { error: 'busy' } }))
  await page.route('**/api/outbox?*', (route) => route.fulfill({ json: { alerts: new URL(route.request().url()).searchParams.get('status') === state ? [{ ...alert, status: state }] : [], pagination: { next_cursor: null } } }))
  await page.route('**/api/outbox/42/retry', (route) => { state = 'pending'; return route.fulfill({ json: { changed: true } }) })
  await page.route('**/api/outbox/42/cancel', (route) => { state = 'cancelled'; return route.fulfill({ json: { changed: true } }) })
  await page.route('**/api/outbox/42', (route) => route.fulfill({ json: { removed: false } }))
  await page.goto('/#/notifications')
  await page.getByRole('button', { name: '删除消息 没送到的日报' }).click()
  await page.getByRole('dialog').getByRole('button', { name: '删除', exact: true }).click()
  await expect(page.getByText('这条消息的状态刚刚变了，没有删除。列表已更新。')).toBeVisible()
  await page.getByRole('button', { name: '重发' }).click()
  await expect(page.getByText('所有消息都送达了')).toBeVisible()
  await page.getByRole('button', { name: '等待发送' }).click()
  await page.getByRole('button', { name: '不发了' }).click()
  await expect(page.getByText('没有等待发送的消息')).toBeVisible()
})

test('a reminder is written from the first page and acknowledged from its notification', async ({ page }, testInfo) => {
  await mockApi(page)
  let created: Record<string, unknown> | null = null
  await page.route('**/api/reminders', (route) => {
    if (route.request().method() === 'GET') return route.fallback()
    created = route.request().postDataJSON() as Record<string, unknown>
    return route.fulfill({ json: { reminder: {} } })
  })
  await page.route('**/api/reminders/occurrences/7', (route) => route.fulfill({ json: { occurrence: { id: 7, reminder_id: 'rem_1', title: '交供暖费', message: '最后一天', scheduled_for: now() - 60, acknowledged_at: null, repeat_count: 1, next_repeat_at: now() + 240, ack_enabled: true } } }))
  await page.route('**/api/reminders/occurrences/7/acknowledge', (route) => route.fulfill({ json: { changed: true } }))
  await page.goto('/')
  await page.getByRole('link', { name: '新建提醒' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('什么时候，提醒什么').fill('每周一 9 点 交周报')
  await expect(dialog.getByRole('status', { name: '会这样提醒' })).toContainText('每周一 09:00')
  await page.screenshot({ path: testInfo.outputPath('reminder-form-light.png') })
  await dialog.getByText('更多选项').click()
  await dialog.getByRole('checkbox', { name: /需要确认收到/ }).check()
  await expect(dialog.getByLabel('隔几分钟再提醒')).toHaveValue('5')
  await expect(dialog.getByLabel(/最多几次/)).toHaveValue('3')
  await expectReadable(page)
  await dialog.getByRole('button', { name: '创建提醒' }).click()
  await expect(dialog).toBeHidden()
  expect(created).toMatchObject({ title: '交周报', rule: { kind: 'weekly', days: [1] }, ack_enabled: true, repeat_interval_seconds: 300 })
  await page.goto('/#/reminders?occurrence=7')
  await page.getByRole('region', { name: '这次提醒' }).getByRole('button', { name: '已收到' }).click()
  await expect(page.getByText('已确认，不会再重复提醒')).toBeVisible()
})

test('maintenance pages are one step away and save what was changed', async ({ page }) => {
  const at = now()
  const settings = { enabled: true, push_score: 66, corroborated_score: 60, corroborated_publishers: 3, urgent_score: 84, max_age_minutes: 480, daily_limit: 8, story_cooldown_hours: 20, gated_rules: ['bloomberg_breaking'] }
  const answers: Answers = { '/api/attention': { settings, revision: 2, window_hours: 48, totals: { hold: 31 }, unassessed: 0, learned: null, decisions: [{ event_key: 'bank', outcome: 'hold', score: 58, push_score: null, priority: null, publishers: 2, reasons: ['并购'], headline: 'Dubai lender takes control', headline_zh: '迪拜国民银行换股控股迪拜伊斯兰银行', reason_zh: '影响范围有限。', last_push_at: null, decided_at: at }] } }
  await mockApi(page, { answers })
  const verdicts: unknown[] = []
  let saved: unknown = null
  await page.route('**/api/news-events/bank/feedback', (route) => { verdicts.push(route.request().postDataJSON()); return route.fulfill({ json: { saved: true } }) })
  await page.route('**/api/attention', (route) => {
    expect(route.request().headers()['if-match']).toBe('"2"')
    saved = route.request().postDataJSON()
    return route.fulfill({ json: { revision: 3 } })
  })
  await page.goto('/')
  await menu(page).getByRole('link', { name: isPhone(page) ? '更多' : '维护' }).click()
  await page.getByRole('navigation', { name: '维护', exact: true }).getByRole('link', { name: /推送策略/ }).click()
  await page.getByRole('button', { name: '该推：迪拜国民银行换股控股迪拜伊斯兰银行', exact: true }).click()
  await expect(page.getByRole('button', { name: '该推：迪拜国民银行换股控股迪拜伊斯兰银行', exact: true })).toHaveAttribute('aria-pressed', 'true')
  expect(verdicts).toEqual([{ verdict: 'push' }])
  await page.getByLabel('每日上限（条）').fill('6')
  await page.getByRole('button', { name: '保存推送策略' }).click()
  await expect(page.getByText('推送策略已保存，几秒内生效')).toBeVisible()
  expect(saved).toEqual({ ...settings, daily_limit: 6 })
})

test('an event written by hand is sent and opened', async ({ page }) => {
  await mockApi(page)
  const alert = { id: 23, title: '东京政策更新', message: '这是一次测试。', priority: 4, status: 'pending', created_at: now(), rule_id: 'manual.admin', notification_category: 'news' }
  await page.route('**/api/events', (route) => route.fulfill({ status: 201, json: { alert } }))
  await page.route('**/api/alerts/23', (route) => route.fulfill({ json: { alert, observation: null, event: null } }))
  await page.goto('/#/add-event')
  await page.getByLabel('标题').fill('东京政策更新')
  await page.getByLabel('详细内容').fill('这是一次测试。')
  await page.getByLabel('地区').selectOption('JP')
  await page.getByRole('button', { name: '创建并发送' }).click()
  await expect(page).toHaveURL(/\/events\/23$/)
  await expect(page.getByRole('heading', { name: '东京政策更新' })).toBeVisible()
  await expect(page.getByText('等待发送')).toBeVisible()
})
