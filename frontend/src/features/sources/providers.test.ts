import { describe, expect, it } from 'vitest'
import type { ManagedRule, ManagedSource, NewsCatalogEntry, NewsCatalogFeed } from '../../shared/types'
import { catalogSourceDraft, createSourceDraft, editSourceDraft, serializeSimpleRule, serializeSource } from './providers'

describe('source provider registry', () => {
  it('keeps official catalog region, importance, timezone and article directories when edited', () => {
    const entry = { id: 'cabinet', publisher: '日本首相官邸', source_kind: 'official_list', region: 'JP', source_tier: 'primary', default_importance: 4, topic: 'diplomacy', content_policy: 'public_document_full_text' } as NewsCatalogEntry
    const feed: NewsCatalogFeed = { id: 'announcements', label: '公告', section: 'Policy', url: 'https://japan.kantei.go.jp/', allowed_hosts: ['japan.kantei.go.jp'], article_url_prefixes: ['https://japan.kantei.go.jp/105/'] }
    const source = serializeSource(catalogSourceDraft(entry, feed, []))
    expect(source).toMatchObject({ kind: 'official_list', region: 'JP', source_tier: 'primary', default_importance: 4, settings: { topic: 'diplomacy', timezone: 'Asia/Tokyo', article_url_prefixes: feed.article_url_prefixes } })
    const draft = editSourceDraft(source, null)
    draft.publisher = '官邸公告'
    const saved = serializeSource(draft)
    expect(saved.region).toBe('JP')
    expect(saved.default_importance).toBe(4)
    expect(saved.settings?.article_url_prefixes).toEqual(feed.article_url_prefixes)
    expect(saved.settings?.timezone).toBe('Asia/Tokyo')
  })
  it('lets importance decide about news, and only makes a rule for words that were asked for', () => {
    const entry = { id: 'cna', publisher: 'CNA', content_policy: 'feed_metadata_and_original_link_only' } as NewsCatalogEntry
    const feed: NewsCatalogFeed = { id: 'world', label: 'World', section: 'News', url: 'https://example.com/feed.xml', allowed_hosts: ['example.com'] }
    const draft = catalogSourceDraft(entry, feed, [])
    expect(serializeSimpleRule(draft, serializeSource(draft))).toBeNull()
    // A word to leave out is no wish to be told about everything else.
    draft.excludes = 'podcast'
    expect(serializeSimpleRule(draft, serializeSource(draft))).toBeNull()
    draft.keywords = 'ceasefire'
    const rule = serializeSimpleRule(draft, serializeSource(draft))
    expect(rule?.source_ids).toEqual(['cna_world'])
    expect(rule?.patterns?.map((pattern) => pattern.regex)).toEqual(['(?i)(?:ceasefire)', '(?i)(?:podcast)'])
    for (const kind of ['official_list', 'hot_board'] as const) expect(serializeSimpleRule(createSourceDraft(kind), { id: 'x', kind })).toBeNull()
  })

  it('still notifies about every video of a channel, which nothing else judges', () => {
    const draft = { ...createSourceDraft('youtube'), publisher: 'Channel', target: 'UC1234567890123456789012' }
    expect(serializeSimpleRule(draft, serializeSource(draft))?.patterns?.[0]?.regex).toBe('.')
  })

  it('starts a draft with the defaults of its kind', () => {
    const draft = createSourceDraft('rss')
    expect(draft.kind).toBe('rss')
    expect(draft.section).toBe('News')
    expect(draft.enabled).toBe(true)
    expect(createSourceDraft('x').enabled).toBe(false)
  })

  it('preserves unknown source and provider settings during visual edits', () => {
    const source: ManagedSource = {
      id: 'market_us',
      kind: 'market',
      publisher: 'US market',
      section: 'Markets',
      enabled: true,
      poll_interval_seconds: 47,
      request_timeout_seconds: 9,
      custom_top_level: { keep: true },
      settings: {
        symbols: ['AAPL'],
        api_base_url: 'https://data.alpaca.markets',
        api_key_env: 'ALPACA_API_KEY',
        api_secret_env: 'ALPACA_API_SECRET',
        path_template: '/custom/{symbol}',
        provider_extension: 'keep-me',
      },
    }
    const draft = editSourceDraft(source, null)
    draft.publisher = 'Renamed market'
    const saved = serializeSource(draft)
    expect(saved.poll_interval_seconds).toBe(47)
    expect(saved.request_timeout_seconds).toBe(9)
    expect(saved.custom_top_level).toEqual({ keep: true })
    expect(saved.settings?.path_template).toBe('/custom/{symbol}')
    expect(saved.settings?.provider_extension).toBe('keep-me')
    expect(saved.publisher).toBe('Renamed market')
  })

  it('preserves an existing advanced rule unless replacement is explicit', () => {
    const source: ManagedSource = { id: 'news', kind: 'rss', publisher: 'News', section: 'News', url: 'https://example.com/feed.xml', allowed_hosts: ['example.com'], settings: {} }
    const rule: ManagedRule = { id: 'advanced', kind: 'weighted_text', source_ids: ['news'], patterns: [{ label: 'advanced', regex: '(?i)urgent', title_weight: 8 }] }
    const draft = editSourceDraft(source, rule)
    expect(draft.notificationMode).toBe('preserve')
    expect(serializeSimpleRule(draft, serializeSource(draft))).toBeNull()
  })

  it('refuses to overwrite a shared rule from a single-source editor', () => {
    const source: ManagedSource = { id: 'news', kind: 'rss', publisher: 'News', section: 'News', url: 'https://example.com/feed.xml' }
    const draft = editSourceDraft(source, { id: 'shared', kind: 'weighted_text', source_ids: ['news', 'other_news'] })
    draft.notificationMode = 'simple'
    draft.keywords = 'urgent'
    expect(() => serializeSimpleRule(draft, serializeSource(draft))).toThrow('多个来源共享')
  })

  it('preserves catalog freshness defaults through creation and visual editing', () => {
    const feed: NewsCatalogFeed = { id: 'markets', label: 'Markets', section: 'News', url: 'https://example.com/feed.xml', allowed_hosts: ['example.com'], max_content_age_seconds: 172800 }
    const entry = { id: 'news', publisher: 'News', content_policy: 'feed_metadata_and_original_link_only' } as NewsCatalogEntry
    const source = serializeSource(catalogSourceDraft(entry, feed, []))
    expect(source.settings?.max_content_age_seconds).toBe(172800)
    const edited = editSourceDraft(source, null)
    edited.publisher = 'Renamed'
    expect(serializeSource(edited).settings?.max_content_age_seconds).toBe(172800)
    edited.maxContentAgeSeconds = 0
    expect(serializeSource(edited).settings?.max_content_age_seconds).toBe(0)
    expect(serializeSource(catalogSourceDraft(entry, { ...feed, max_content_age_seconds: undefined }, [])).settings?.max_content_age_seconds).toBe(0)
  })

  it('keeps JMA catalog drafts at low frequency and out of direct notifications', () => {
    const entry = { id: 'japan_meteorological_agency', publisher: 'JMA', default_importance: 1 } as NewsCatalogEntry
    const feed: NewsCatalogFeed = { id: 'high_frequency', label: 'Bulletins', section: 'Disaster', url: 'https://www.data.jma.go.jp/developer/xml/feed/extra.xml', allowed_hosts: ['www.data.jma.go.jp'] }
    const source = serializeSource(catalogSourceDraft(entry, feed, []))
    expect(source).toMatchObject({
      poll_interval_seconds: 43_200,
      default_importance: 1,
      settings: { entry_filter_profile: 'jma_global_significance', notification_eligible: false },
    })
  })

  it('serializes and preserves the explicit RSS content policy', () => {
    const draft = createSourceDraft('rss')
    draft.publisher = 'Official agency'
    draft.target = 'https://official.example/feed.xml'
    draft.contentPolicy = 'public_document_full_text'
    const source = serializeSource(draft)
    expect(source.settings?.content_policy).toBe('public_document_full_text')
    expect(editSourceDraft(source, null).contentPolicy).toBe('public_document_full_text')

    const feed: NewsCatalogFeed = { id: 'releases', label: 'Releases', section: 'Policy', url: 'https://official.example/feed.xml', allowed_hosts: ['official.example'] }
    const entry = { id: 'agency', publisher: 'Agency', content_policy: 'public_document_full_text' } as NewsCatalogEntry
    expect(catalogSourceDraft(entry, feed, []).contentPolicy).toBe('public_document_full_text')
  })
})
