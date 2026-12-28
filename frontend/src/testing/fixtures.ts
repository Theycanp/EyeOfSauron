import { weatherStatus } from '../features/weather/weatherFixture'
import type {
  AlertDetailResponse, ConfigResponse, DigestDates, DigestDetail, DigestNote, DigestPage, EventDetail, ManagedSource, Message, MessagePage, NewsCatalogEntry, NewsEvent, NewsSection, OpenOccurrence, Review, Reminder, ReminderPreview, SocialSnapshot,
  MarketMove, MarketTile, SourceReport, StatusResponse, TodayResponse,
} from '../shared/types'

/** Answers of every endpoint the reading pages use, in the agreed form. All of it is invented. */
const HOUR = 3600
const DAY = 86400

export function status(now: number, change: Partial<StatusResponse> = {}): StatusResponse {
  return { version: 'test', now, engine: { state: 'running', heartbeat_age_seconds: 4 }, revision: 27, problems: [], counts: { sources: 44, failing: 0, pending: 0 }, quiet_hours: null, ...change }
}

export function message(now: number, change: Partial<Message> = {}): Message {
  return { id: 1201, title: '中美同意将贸易休战延长六个月', message: '为关税谈判争取时间，直接影响两国贸易和供应链安排。', category: 'news', priority: 4, status: 'delivered',
    created_at: now - 2 * HOUR, delivered_at: now - 2 * HOUR + 3, event_key: 'truce', href: '/events/1201', ...change }
}

export function eventDetail(now: number, change: Partial<EventDetail> = {}): EventDetail {
  return {
    event_key: 'truce', title: 'US, China Agree to Six-Month Extension of Trade Truce', section: 'news', verdict: null,
    brief: {
      headline: '中美同意将贸易休战延长六个月', reason: '为关税谈判争取时间，直接影响两国贸易和供应链安排。原定的加税在半年内不会生效。', certainty: 'confirmed', importance: 88, judged_at: now - 2 * HOUR,
      developments: [
        { at: now - 2 * HOUR, headline: '双方正式宣布延长六个月', text: '两国商务部门同时发表声明，关税维持现状。', change: 3 },
        { at: now - 9 * HOUR, headline: '谈判代表称“接近达成一致”', text: '第三轮会谈比原计划多谈了一天。', change: 1 },
      ],
      earlier: { event_key: 'truce-first', headline: '中美达成为期九十天的贸易休战', at: now - 88 * DAY },
    },
    reports: [
      { publisher: '商务部', title: '中美经贸磋商联合声明', url: 'https://example.com/statement', published_at: now - 2 * HOUR, official: true },
      { publisher: 'Bloomberg', title: 'US, China Agree to Six-Month Extension of Trade Truce', url: 'https://example.com/bloomberg', published_at: now - 2 * HOUR - 60, official: false },
      { publisher: 'Financial Times', title: 'Washington and Beijing prolong tariff ceasefire as negotiators seek a broader settlement on technology and agriculture', url: 'https://example.com/ft', published_at: now - HOUR, official: false },
    ],
    pushed: [{ id: 1201, title: '中美同意将贸易休战延长六个月', at: now - 2 * HOUR }],
    talk: { topic_id: 9, reason: '关税会不会影响手机和汽车价格，是讨论最多的问题。', heat: 64, boards: [{ name: '百度热搜', rank: 2 }, { name: '头条热榜', rank: 7 }] }, ...change,
  }
}

/** “名称 价格 涨跌”, with an exclamation mark behind an unusual move. */
function quotes(...rows: string[]): MarketTile[] {
  return rows.map((row, index) => {
    const [name = '', price = '', written = '', mark] = row.split(' ')
    const change = written.replace('_', ' ')
    const direction = change.startsWith('+') ? 1 : change.startsWith('-') ? -1 : 0
    const move = (days: number): MarketMove => ({
      change, direction, heat: mark ? 1 : Math.min(1, 0.2 + Math.abs(parseFloat(change)) / 5), base: 50,
      points: Array.from({ length: days }, (_, step): [number, number] => [Math.round(step * 100 / (days - 1)), Math.round(50 + direction * step * 34 / days + 12 * Math.sin(step * 0.9 + index))]),
    })
    return { code: name, name, title: name, price, at: Math.floor(Date.now() / 1000) - 240, live: index % 3 === 0, unusual: mark === '!', day: move(40), month: move(22), mood: name === '恐慌指数' ? { position: 12, word: '平静' } : null }
  })
}

export function today(now: number, change: Partial<TodayResponse> = {}): TodayResponse {
  return {
    generated_at: now,
    weather: { place: '海淀区', title: '今天多云，明早有小雪', lines: ['-6~3℃，下午北风 4 级', '雪从明早 5 点前后开始，约 2 毫米，上班路上会滑'], as_of: now - 600, warnings: [{ title: '大风蓝色预警', level: 1, ends_at: now + 9 * HOUR }] },
    pushes: [message(now), message(now, { id: 1198, title: '明早有小雪 · 海淀区', message: '雪从 5 点前后开始，到中午停，积雪约 2 厘米。', category: 'weather', event_key: null, created_at: now - 4 * HOUR, delivered_at: now - 4 * HOUR, href: '/events/1198' })],
    events: [
      { event_key: 'truce', headline: '中美同意将贸易休战延长六个月', original: 'US, China Agree', reason: '为关税谈判争取时间。', importance: 88, section: 'news', publishers: 5, last_at: now - HOUR, pushed: true, talked: false },
      { event_key: 'boj', headline: '日本央行把利率提高到 1.25%，为三十多年来最高', original: 'BOJ Raises Rates', reason: '日元走强，日本以外的债券市场也会受影响。', importance: 74, section: 'news', publishers: 4, last_at: now - 5 * HOUR, pushed: false, talked: false },
      { event_key: 'riyadh', headline: '利雅得遭导弹袭击，两人死亡', original: 'Missile Hits Riyadh', reason: '冲突扩大到沙特首都，油价和航线可能受影响。', importance: 71, section: 'news', publishers: 3, last_at: now - 6 * HOUR, pushed: false, talked: true },
      { event_key: 'hbm', headline: 'SK 海力士提前量产下一代高带宽内存', original: 'SK Hynix Starts HBM4E', reason: 'AI 芯片最紧缺的零件供应会宽松一些。', importance: 60, section: 'technology', publishers: 1, last_at: now - 8 * HOUR, pushed: false, talked: false },
    ],
    social: [
      { key: 1, title: '某超市用猪肉冒充卤牛腱出售', reason: '以次充好触及食品诚信，也让人质疑日常检查有没有用。', heat: 71 },
      { key: 2, title: '学校食堂饭卡余额每学期清零', reason: '涉及学生的钱该不该退。', heat: 58 },
      { key: 3, title: '一名外籍厨师下班途中遇害', reason: '个案背后是移民劳动者的安全处境。', heat: 48 },
    ],
    digest: { digest_key: 'daily:2026-12-27', date: '2026-12-27', title: '每日情报摘要', headlines: ['利雅得遭导弹袭击', '规模以上工业企业利润增长 14.8%', 'SK 海力士提前量产 HBM4E', '欧盟通过新的移民规则', '黎巴嫩旅行建议更新'] },
    markets: [
      { id: 'indices', name: '股指', items: quotes('上证 3,553 -0.1%', '沪深300 3,903 0.0%', '恒指 22,461 -1.0%', '恒生科技 3,523 -2.7%', '日经 59,847 -0.7%', '韩国KOSPI 5,141 -2.0%', '标普500 7,431 +0.7%', '纳斯达克 25,187 +0.6%') },
      { id: 'giants', name: '巨头', items: quotes('苹果 345.7 +0.9%', '微软 466.6 +1.4%', '谷歌 292.9 +1.2%', '亚马逊 274.2 +0.4%', 'Meta 736.9 +0.9%', '英伟达 124.6 -12.1% !', '特斯拉 393.5 -0.1%', '台积电 348.1 -0.5%', '腾讯 352.6 -1.8%', '阿里巴巴 81.95 -2.1%') },
      { id: 'yields', name: '国债收益率', items: quotes('2年期美债 4.84% -2_基点', '10年期美债 5.01% -2_基点', '30年期美债 5.42% -1_基点', '10年期日债 2.81% +10_基点 !', '30年期日债 4.01% +1_基点', '10年期德债 3.26% +1_基点', '10年期英债 5.03% 0_基点', '10年期中债 1.55% +1_基点') },
      { id: 'rates', name: '汇率与商品', items: quotes('美元兑人民币 6.68 +0.1%', '美元兑日元 162.2 +0.2%', '美元指数 106.3 +0.2%', '布伦特原油 88.27 +0.1%', '黄金 3,609 -0.8%', '比特币 48,293 -1.9%') },
      { id: 'mood', name: '情绪', items: quotes('恐慌指数 14.8 0.0%') },
    ],
    agenda: [
      { when: '21:30', text: '美国 CPI：同比预期 3.4%，前值 3.6%；核心同比预期 3.1%；核心环比预期 0.3%' },
      { when: '凌晨 03:00', text: '美联储利率决议：预期 4.75%，前值 5.00%' },
      { when: '凌晨美股收盘后', text: '微软、Meta、特斯拉公布财报' },
    ],
    reminders: [{ id: 'rem_1', title: '交供暖费', next_at: now + 20 * HOUR }],
    review: { digest_key: 'weekly:2026-12-27', kind: 'weekly', name: '12月21日–12月27日', lead: '贸易休战延长半年，芯片限制却继续推进。' },
    problems: [], ...change,
  }
}

export function messagePage(now: number, before: number | null = null): MessagePage {
  const titles: Array<[string, string, string]> = [
    ['中美同意将贸易休战延长六个月', '为关税谈判争取时间，直接影响两国贸易和供应链安排。', 'news'],
    ['明早有小雪 · 海淀区', '雪从 5 点前后开始，到中午停，积雪约 2 厘米。', 'weather'],
    ['12 月 27 日的日报', '利雅得遭导弹袭击；规模以上工业企业利润增长 14.8%；SK 海力士提前量产 HBM4E。', 'news'],
    ['《经济学人》财经取不到了', '已经连续 3 次失败，会自动重试。', 'system'],
    ['交供暖费', '最后一天，网上可以交。', 'reminders'],
  ]
  const first = before ?? 1202
  const items = Array.from({ length: 20 }, (_, index): Message => {
    const [title, text, category] = titles[(first - index) % titles.length]!
    const id = first - 1 - index
    const at = now - (1202 - id) * 3 * HOUR
    return message(now, { id, title, message: text, category, status: id === 1196 ? 'dead' : 'delivered', created_at: at, delivered_at: id === 1196 ? null : at, event_key: category === 'news' ? 'truce' : null, href: `/events/${id}` })
  })
  const next = items.at(-1)!.id
  return { items, next_before: next > 1150 ? next : null, total: 982 }
}

export function newsAlert(now: number): AlertDetailResponse {
  const { id, title, message: text, status: state, priority, created_at, delivered_at } = message(now)
  return { alert: { id, title, message: text, status: state, priority, created_at, delivered_at, rule_id: 'attention.event', notification_category: 'news', source_url: 'https://example.com/bloomberg' },
    observation: null, incident: null, documents: [], event_key: 'truce', event: eventDetail(now) }
}

export function weatherAlert(now: number): AlertDetailResponse {
  return { alert: { id: 1198, title: '明早有小雪 · 海淀区', message: '雪从 5 点前后开始，到中午停，积雪约 2 厘米。\n上班路上会滑，骑车请改坐地铁。', status: 'delivered', priority: 3, created_at: now - 4 * HOUR, delivered_at: now - 4 * HOUR,
    rule_id: 'weather.evening', notification_category: 'weather', source_url: '/#/weather' }, observation: null, incident: null, documents: [], event_key: null, event: null }
}

export function sourceAlert(now: number): AlertDetailResponse {
  return { alert: { id: 1199, title: '《经济学人》财经取不到了', message: '已经连续 3 次失败，会自动重试。', status: 'delivered', priority: 3, created_at: now - 5 * HOUR, delivered_at: now - 5 * HOUR,
    rule_id: 'system.source_failure', notification_category: 'system', source_url: '' }, observation: null, incident: { source_ids: ['economist_finance'] }, documents: [], event_key: null, event: null }
}

export function newsEvents(now: number): NewsEvent[] {
  const names: Array<[string, string, string, string, number, number | null]> = [
    ['truce', 'US, China Agree to Six-Month Extension of Trade Truce', '中美同意将贸易休战延长六个月', '为关税谈判争取时间，直接影响两国贸易和供应链安排。', 5, now - 2 * HOUR],
    ['boj', 'BOJ Raises Rates to 1.25%', '日本央行把利率提高到 1.25%，为三十多年来最高', '日元走强，日本以外的债券市场也会受影响。', 4, null],
    ['riyadh', 'Missile Hits Riyadh, Two Dead', '利雅得遭导弹袭击，两人死亡', '冲突扩大到沙特首都，油价和航线可能受影响。', 3, null],
    ['hbm', 'SK Hynix Starts HBM4E Output Early', 'SK 海力士提前量产下一代高带宽内存', 'AI 芯片最紧缺的零件供应会宽松一些。', 1, null],
    ['profit', '1—11月份全国规模以上工业企业利润增长14.8%', '规模以上工业企业利润前 11 个月增长 14.8%', '盈利在改善，但回款变慢，汽车业利润下降近三成。', 2, null],
    ['long', 'Lawmakers Approve a Sweeping Overhaul of Pension Rules After a Marathon Overnight Session That Ended at Dawn', '', '', 1, null],
  ]
  return names.map(([event_key, title, headline_zh, reason_zh, publishers, pushed_at], index) => ({
    event_key, title, summary: 'Lawmakers approved the plan by a narrow margin after eleven hours of debate.', score: 4.6 - index * 0.3, importance: 5 - Math.floor(index / 2), urgency: 3, relevance: 4, confidence: 0.9,
    first_seen_at: now - (index + 3) * HOUR, last_seen_at: now - (index + 1) * HOUR, regions: ['GLOBAL'], topics: ['policy'], status: 'active', independent_source_count: publishers, reports: [], report_count: publishers, reports_truncated: false,
    talked: index === 0, insight: headline_zh ? { outcome: pushed_at ? 'push' : 'hold', score: 80 - index * 5, reasons: [], pushed_at, ai_importance: 80 - index * 5, headline_zh, reason_zh } : null,
  }))
}

export function digestPage(before: string | null = null): DigestPage {
  const newest = before ? Date.parse(`${before}T00:00Z`) - 1000 * DAY : Date.parse('2026-12-27T00:00Z')
  const items = Array.from({ length: 30 }, (_, index) => {
    const date = new Date(newest - index * 1000 * DAY).toISOString().slice(0, 10)
    return { digest_key: `daily:${date}`, date, title: '每日情报摘要', headlines: ['利雅得遭导弹袭击，两人死亡', '规模以上工业企业利润增长 14.8%', 'SK 海力士提前量产 HBM4E', '欧盟通过新的移民规则'], generated_at: newest / 1000 }
  })
  return { items, next_before: before ? null : items.at(-1)!.date, total: 60 }
}

/** Sixty evenings without two of them, and the longer reports that ended in that time. */
export function digestDates(): DigestDates {
  const daily = Array.from({ length: 60 }, (_, index) => new Date(Date.parse('2026-12-27T00:00Z') - index * 1000 * DAY).toISOString().slice(0, 10)).filter((date) => !['2026-12-24', '2026-11-30'].includes(date))
  return { daily, weekly: ['2026-12-27', '2026-12-20', '2026-12-06'], monthly: ['2026-11-30', '2026-10-31'] }
}

export function review(now: number, change: Partial<Review> = {}): Review {
  const day = (days: number) => now - days * DAY
  return {
    digest_key: 'weekly:2026-12-27', kind: 'weekly', name: '12月21日–12月27日', period_start: day(8), period_end: day(1), published_at: day(1) + 8 * HOUR, written: true, event_count: 147,
    lead: '贸易休战延长半年，芯片限制却继续推进，经贸缓和没有覆盖科技。',
    points: [
      { kind: '牵连', title: '休战延期，芯片另走一轨', text: '中美把贸易休战延长六个月，芯片出口限制却已推进到等待总统签署。休战保住的是经贸安排，科技企业面对的政策风险仍在增加。', refs: [3, 7] },
      { kind: '兑现', title: '停火窗口没有延长', text: '节日停火一度大体维持，但结束后基辅很快再遭导弹袭击，短暂平静没有延伸为持续降温。', refs: [9] },
    ],
    market: '恒指涨 3.1%，与沪深300 跌 2.2% 形成反差；标普500 涨 1.8%。',
    watch: [{ when: '12-31 03:00', text: '美联储公布会议纪要：看是否支持 1 月继续加息。' }],
    evidence: {
      3: { event_key: 'truce', title: '中美同意将贸易休战延长六个月', reports: [[day(5), 'Bloomberg', 'US, China Agree to Six-Month Extension'], [day(4), '商务部', '中美经贸磋商联合声明']] },
      7: { event_key: 'chips', title: '美国国会通过芯片出口管制法案', reports: [[day(7), 'Financial Times', 'Congress passes sweeping chip curbs']] },
      9: { event_key: 'kyiv', title: '停火结束后基辅再遭袭击', reports: [[day(2), 'The New York Times', 'Russia Hammers Kyiv Minutes After Cease-Fire Ends']] },
    },
    events: [{ event_key: 'truce', title: '中美同意将贸易休战延长六个月', at: day(5), publishers: 7 }, { event_key: 'kyiv', title: '停火结束后基辅再遭袭击', at: day(2), publishers: 4 }],
    prices: [{ id: 'indices', name: '股指', items: quotes('恒指 22,697 +3.1%', '沪深300 3,903 -2.2%', '标普500 7,431 +1.8%') }, { id: 'yields', name: '国债收益率', items: quotes('10年期美债 5.03% +5_基点', '30年期日债 4.00% +10_基点') }],
    ...change,
  }
}

export function digest(now: number): DigestDetail {
  const note = (change: Partial<DigestNote>): DigestNote => ({ original: '', reason: '', news: '', told: '', certainty: 'confirmed', section: 'news', ...change })
  const item = (event_key: string, title: string, summary: string, section: NewsSection, publisher: string, more: object = {}) => ({
    cluster_key: event_key, event_key, title, summary, section, score: 4.2, importance: 4, urgency: 3, relevance: 4, confidence: 0.9,
    reports: [{ source_id: publisher, publisher, source_tier: 'secondary' as const, relation: 'primary', url: `https://example.com/${event_key}`, title }], ...more,
  })
  return {
    digest_key: 'daily:2026-12-27', version: 1, period_start: now - DAY, period_end: now, title: '每日情报摘要', generation_kind: 'api', item_count: 5, source_count: 44, social_count: 1,
    summary: '中东冲突蔓延到沙特首都；国内工业利润回升但不均衡。\n【安全与出行】导弹袭击沙特首都利雅得，造成两人死亡、二十多人受伤，双方仍在互相攻击。黎巴嫩部分地区继续被列为不宜前往。 [1][4]\n【中国工业】前 11 个月规模以上工业企业利润增长 14.8%，但回款变慢，汽车业利润下降近三成。 [2]\n【AI 产业】SK 海力士提前量产下一代高带宽内存。 [3]',
    items: [
      item('riyadh', '利雅得遭导弹袭击，两人死亡', '冲突扩大到沙特首都，油价和航线可能受影响。', 'news', 'Reuters', { handling: 'immediate', note: note({ original: 'Missile Hits Riyadh, Two Dead', reason: '冲突扩大到沙特首都，油价和航线可能受影响。', news: '沙特宣布关闭北部领空，双方仍在互相攻击。', told: '胡塞武装向沙特发射导弹' }) }),
      item('profit', '规模以上工业企业利润前 11 个月增长 14.8%', '盈利在改善，但回款变慢，汽车业利润下降近三成。', 'news', '国家统计局', { reports: [{ source_id: 'stats', publisher: '国家统计局', source_tier: 'primary', url: 'https://example.com/stats' }, { source_id: 'ft', publisher: 'Financial Times', source_tier: 'secondary', relation: 'corroborates', url: 'https://example.com/ft' }] }),
      item('hbm', 'SK 海力士提前量产下一代高带宽内存', 'AI 芯片最紧缺的零件供应会宽松一些。', 'technology', 'Bloomberg'),
      item('lebanon', '英国更新黎巴嫩旅行建议', '示威可能影响贝鲁特机场的进出道路。', 'news', '英国外交发展部', { note: note({ certainty: 'claimed' }) }),
      item('eu', '欧盟通过新的移民规则', '明年起各国按人口分担申请人。', 'news', 'The Guardian'),
    ],
    social: [{ topic_id: 1, title: '某超市用猪肉冒充卤牛腱出售', reason: '以次充好触及食品诚信。', category: '食品药品', value: 4, region: 'CN', heat: 71, boards: [{ name: '知乎热榜', rank: 3 }], url: 'https://example.com/topic', first_seen_at: now - 5 * HOUR }],
    coverage: [{ source_id: 'a', status: 'covered', observation_count: 3 }, { source_id: 'b', status: 'degraded', observation_count: 0 }],
  }
}

export function social(now: number, hours = 24): SocialSnapshot {
  const topic = (topic_id: number, title: string, reason: string, category: string, value: number, region: 'CN' | 'INTL', heat: number, boards: Array<[string, number]>) => ({
    topic_id, title, reason, category, value, region, heat, url: 'https://example.com/topic', first_seen_at: now - 5 * HOUR, last_seen_at: now - 300, listed_at: now - 5 * HOUR, original: title, detail: `${title}，当地已介入调查。`, reviewed: true,
    news: topic_id === 1 ? null : { event_key: 'truce', publishers: topic_id + 1 },
    boards: boards.map(([name, rank]) => ({ name, rank })),
  })
  return { window_hours: hours, server_time: now, totals: { new: 120, accepted: 3, rejected: 260, merged: 5 }, topics: [
    topic(1, '某超市用猪肉冒充卤牛腱出售', '以次充好触及食品诚信，也让人质疑日常检查有没有用。', '食品药品', 4, 'CN', 71, [['知乎热榜', 3], ['澎湃热榜', 6], ['百度热搜', 11]]),
    topic(2, '出租车司机辱骂乘客并抢手机，警方立案', '出行服务中的冲突，折射乘客权益与行业管理问题。', '交通出行', 4, 'CN', 52, [['头条热榜', 9]]),
    topic(3, '一名外籍厨师下班途中遇害', '个案背后是移民劳动者的安全处境。', '公共安全', 5, 'INTL', 48, [['Bluesky 趋势', 4], ['纽约时报最多阅读', 7]]),
  ] }
}

const source = (id: string, publisher: string, section: string, more: object = {}): ManagedSource => ({ id, kind: 'rss', publisher, section, enabled: true, poll_interval_seconds: 300, url: `https://example.com/${id}.xml`, allowed_hosts: ['example.com'], settings: {}, ...more })

export function config(now: number): ConfigResponse {
  return {
    managed: {
      sources: [source('ft_world', 'Financial Times', 'World'), source('china_mof', '财政部', 'Policy', { kind: 'official_list' }), source('economist_finance', 'The Economist', 'Finance and economics'), source('old_feed', 'Old Weekly', 'News', { enabled: false })],
      rules: [{ id: 'official_critical', kind: 'weighted_text', source_ids: ['china_mof', 'ft_world'], patterns: [] }],
      analysis: { enabled: true, api_enabled: true, api_base_url: 'https://api.example.com/v1', api_key_env: 'EXAMPLE_API_KEY', timeout_seconds: 45, shadow_mode: true, region_weights: { EAST_ASIA: 5, NORTH_AMERICA: 4, EUROPE: 4, MIDDLE_EAST: 3, GLOBAL: 3, OTHER: 3 } },
      digest: { enabled: true, notify: true, api_summary: true, timezone: 'Asia/Shanghai', daily_time: '20:00', item_limit: 50, observation_limit: 5000, public_base_url: 'https://eos.example.com', prompt_id: 'digest', prompt_version: 4 },
    },
    revision: { revision: 27 },
    status: { sources: [
      { source_id: 'bloomberg_markets', runtime_status: 'active', last_success_at: now - 60, consecutive_failures: 0 }, { source_id: 'ft_world', runtime_status: 'active', last_success_at: now - 90, consecutive_failures: 0 },
      { source_id: 'china_mof', runtime_status: 'active', last_success_at: now - 120, consecutive_failures: 0 }, { source_id: 'economist_finance', runtime_status: 'degraded', last_success_at: now - 7 * HOUR, consecutive_failures: 41, last_error: 'HTTP 403' },
      { source_id: 'old_feed', runtime_status: 'disabled' }] },
  }
}

export function sourceReport(now: number): SourceReport {
  const row = (source_id: string, name: string, collected: number, notable: number, digested: number, pushed: number, more: object = {}) => ({ source_id, name, enabled: true, collected, notable, digest: digested, pushed, last_item_at: now - HOUR, failing_since: null, ...more })
  return { days: 30, items: [
    row('bloomberg_markets', 'Bloomberg · Markets', 2210, 180, 96, 21), row('ft_world', 'Financial Times · World', 940, 88, 41, 7), row('china_mof', '财政部 · Policy', 61, 9, 6, 0),
    row('economist_finance', 'The Economist · Finance and economics', 38, 2, 1, 0, { failing_since: now - 7 * HOUR }), row('old_feed', 'Old Weekly · News', 0, 0, 0, 0, { enabled: false, last_item_at: null }),
  ] }
}

export function catalog(): NewsCatalogEntry[] {
  const entry = (id: string, publisher: string, notes: string, more: object = {}): NewsCatalogEntry => ({
    id, publisher, notes, homepage_url: `https://${id}.example.com`, access_model: 'public', integration_mode: 'verified_rss', evidence_url: 'https://example.com', verified_on: '2026-09-05', default_enabled: false, requires_user_confirmation: true,
    content_policy: 'feed_metadata_and_original_link_only', feeds: [{ id: 'news', label: '要闻', section: 'News', url: `https://${id}.example.com/feed.xml`, allowed_hosts: [`${id}.example.com`] }], ...more,
  })
  return [entry('wsj', 'The Wall Street Journal', '标题、摘要和原文链接。', { access_model: 'mixed', feeds: [{ id: 'markets', label: '市场', section: 'Markets', url: 'https://feeds.a.dj.com/rss/RSSMarketsMain.xml', allowed_hosts: ['feeds.a.dj.com'] }] }),
    entry('bank_of_japan', 'Bank of Japan', '日本央行的公告和统计。'), entry('reuters', 'Reuters', '没有公开的 RSS。', { access_model: 'licensed', integration_mode: 'licensed_provider', feeds: [] })]
}

export function reminders(now: number): Reminder[] {
  return [
    { id: 'rem_1', title: '交供暖费', message: '最后一天，网上可以交。', schedule_kind: 'once', run_at: now + 20 * HOUR, rule: { kind: 'once', at: now + 20 * HOUR }, schedule: '12月29日 周二 07:00', next_times: [now + 20 * HOUR], timezone: 'Asia/Shanghai', enabled: true, priority: 4, ack_enabled: true, repeat_interval_seconds: 300, repeat_max_attempts: 3 },
    { id: 'rem_2', title: '定时提醒', message: '吃维生素', schedule_kind: 'daily', daily_time: '08:30', rule: { kind: 'daily', time: '08:30', every: 1, start: '' }, schedule: '每天 08:30', next_times: [now + 10 * HOUR, now + 34 * HOUR, now + 58 * HOUR], timezone: 'Asia/Shanghai', enabled: true, priority: 3 },
    { id: 'rem_4', title: '妈妈生日', message: '每年农历八月十五，提前 3 天 09:00', schedule_kind: 'lunar', rule: { kind: 'lunar', time: '09:00', month: 8, day: 15, before: 3 }, schedule: '每年农历八月十五，提前 3 天 09:00', next_times: [now + 260 * DAY, now + 644 * DAY, now + 999 * DAY], timezone: 'Asia/Shanghai', enabled: true, priority: 3 },
    { id: 'rem_3', title: '体检报告', message: '去取报告', schedule_kind: 'once', run_at: now - 9 * DAY, rule: { kind: 'once', at: now - 9 * DAY }, schedule: '12月19日 周六 10:00', next_times: [], completed_at: now - 9 * DAY, timezone: 'Asia/Shanghai', enabled: false, priority: 3 },
  ]
}

export function openOccurrence(now: number): OpenOccurrence {
  return { id: 9, reminder_id: 'rem_9', title: '关火', message: '厨房', scheduled_for: now - 600, repeat_count: 1, next_repeat_at: now + 240, snoozed_until: null }
}

export function reminderPreview(now: number): ReminderPreview {
  return { title: '交周报', rule: { kind: 'weekly', time: '09:00', days: [1] }, schedule: '每周一 09:00', next_times: [now + 7 * DAY, now + 14 * DAY, now + 21 * DAY], note: '' }
}

export { weatherStatus }
