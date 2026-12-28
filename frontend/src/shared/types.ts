export type JsonRecord = Record<string, unknown>

export type SourceKind = 'rss' | 'official_list' | 'youtube' | 'x' | 'market' | 'imap' | 'host' | 'hot_board'
export type Tone = 'positive' | 'warning' | 'negative' | 'info' | 'neutral'
export type AdminJobStatus = 'queued' | 'running' | 'succeeded' | 'completed' | 'failed' | 'cancelled' | 'expired'
export type OutboxStatus = 'pending' | 'sending' | 'delivered' | 'dead' | 'cancelled'
export type Verdict = 'push' | 'no_push'
export type Certainty = 'confirmed' | 'claimed' | 'disputed'
export type AdminRole = 'admin' | 'operator' | 'viewer'

export interface WeatherSubscription {
  id: string
  label: string
  latitude: number
  longitude: number
  timezone: string
  daily_time: string
  daily_enabled: boolean
  alerts_enabled: boolean
  revision: number
}

export interface WeatherAlertSettings {
  evening_enabled: boolean
  evening_time: string
  nowcast_enabled: boolean
  quiet_enabled: boolean
  quiet_start: string
  quiet_end: string
  cold_drop: number
  revision: number
}

export interface WeatherDay {
  date: string
  starts_at: number
  weekday: string
  condition: string
  low: number
  high: number
  precipitation: number
  snow_amount: number
  wet_chance: number
  wind_gust: number | null
  gust_scale: number | null
  weather_code: number | null
  uv_index: number | null
  wet_from: number | null
  wet_until: number | null
}

export interface WeatherHazard {
  kind: 'rain' | 'snow' | 'cold' | 'wind' | 'heat' | 'air'
  date: string
  level: number
  phrase: string
  detail: string
}

export interface WeatherSnapshot {
  issued_at: number
  generated_at: number
  date: string
  weather_date: string
  sources: string[]
  current: {
    observed_at: number; temperature: number; text: string; precipitation: number | null; humidity: number | null
    wind_speed: number | null; wind_scale: number | null; wind_direction_name: string; feels_like: number | null
    visibility: number | null
  } | null
  hours: WeatherHour[]
  days: WeatherDay[]
  hazards: WeatherHazard[]
  air_quality: { observed_at: number; aqi: number; category: string; pollutant: string; pm2_5: number | null; pm10: number | null; scale: 'cn' | 'us' } | null
  sun: { sunrise: number | null; sunset: number | null; noon_at: number; noon_elevation: number; elevation: number; azimuth: number }
  moon: { phase: string | null; moonrise: string | null; moonset: string | null } | null
  calendar: { lunar: string; festivals: string }
  nowcast: { issued_at: number; total: number; slots: Array<[number, number]> } | null
}

export interface WeatherNoticeRecord {
  id: number
  kind: string
  level: number
  title: string
  created_at: number
  outcome: 'true' | 'partly' | 'false' | null
}

export interface WeatherAccuracyRow {
  provider: string
  lead_days: number
  days: number
  low: number
  high: number
  rain_hit: number
  rain_missed: number
  rain_false: number
}

export interface WeatherChannelState {
  provider: WeatherProvider
  kind: WeatherProviderChannel
  last_success_at: number | null
  last_error: string | null
  consecutive_failures: number
}

export interface WeatherStatus {
  subscription: WeatherSubscription
  settings: WeatherAlertSettings
  latest: WeatherSnapshot | null
  last_success_at: number | null
  last_daily_date: string | null
  channels: WeatherChannelState[]
  accuracy: { since: string; measured_days: number; providers: WeatherAccuracyRow[] }
  notices: WeatherNoticeRecord[]
  warnings: Array<{ title: string; level: number; expires_at: number }>
}

export type WeatherProvider = 'open_meteo' | 'qweather'
export type WeatherProviderChannel = 'forecast' | 'air_quality' | 'current' | 'minutely' | 'alerts' | 'hourly' | 'daily' | 'history'

export interface WeatherProviderPolicy extends JsonRecord {
  subscription_id?: string
  provider: WeatherProvider
  kind: WeatherProviderChannel
  status?: 'disabled' | 'not_configured' | 'budget_exhausted' | 'error' | 'awaiting_engine' | 'enabled'
  configured?: number | null
  configuration_checked_at?: number | null
  budget_day?: string
  enabled: boolean | number
  interval_seconds: number
  daily_budget: number
  updated_at: number
  updated_by: string
  requests?: number
  last_request_at?: number | null
  last_error?: string | null
}

export interface WeatherProviderPoliciesResponse {
  subscription_id: string
  policies: WeatherProviderPolicy[]
}

export interface WeatherHour {
  at: number
  temperature: number | null
  precipitation: number | null
  rain_probability: number | null
  wind_gust?: number | null
  weather_code?: number | null
  phase?: 'rain' | 'snow' | 'sleet'
  condition?: string
}

export interface WeatherPlace {
  label: string
  latitude: number
  longitude: number
  timezone: string
}

export interface WeatherPlaceResolution {
  label: string | null
  timezone: string
  provider: string | null
  precision: 'administrative' | null
}

export interface AdminIdentity extends JsonRecord {
  id: number | null
  username: string
  display_name: string
  role: AdminRole
  permissions: string[]
  emergency?: boolean
}

export interface AdminUser extends JsonRecord {
  id: number
  username: string
  display_name: string
  role: AdminRole
  enabled: boolean | number
  created_at: number
  updated_at: number
  last_login_at?: number | null
  active_sessions?: number
}

export interface AdminAuthAudit extends JsonRecord {
  id: number
  user_id?: number | null
  username?: string | null
  action: string
  actor: string
  details: JsonRecord
  created_at: number
}

export interface AuthResponse { user: AdminIdentity }
export interface AdminUserResponse { users?: AdminUser[] }
export interface AdminAuthAuditResponse { audit?: AdminAuthAudit[] }

export interface ManagedSource extends JsonRecord {
  id: string
  kind: string
  publisher?: string
  section?: string
  enabled?: boolean
  poll_interval_seconds?: number
  settings?: JsonRecord
  url?: string
  allowed_hosts?: string[]
}

export interface RulePattern extends JsonRecord {
  label?: string
  regex?: string
  title_weight?: number
  summary_weight?: number
}

export interface ManagedRule extends JsonRecord {
  id: string
  kind: string
  source_ids: string[]
  patterns?: RulePattern[]
}

export interface SourceState extends JsonRecord {
  source_id: string
  initialized?: boolean
  last_attempt_at?: number | null
  last_success_at?: number | null
  consecutive_failures?: number
  outage_alerted?: boolean
  last_error?: string | null
  last_duration_ms?: number | null
  last_error_kind?: string | null
  last_http_status?: number | null
  poll_count?: number
  success_count?: number
  failure_count?: number
  last_observation_count?: number | null
  last_alert_count?: number | null
  last_warning?: string | null
  kind?: string | null
  configured_enabled?: boolean | number | null
  runtime_status?: 'disabled' | 'configured' | 'starting' | 'active' | 'degraded' | 'invalid' | 'stale' | null
  expected_interval_seconds?: number | null
  config_revision?: number | null
  registered_at?: number | null
  heartbeat_at?: number | null
  runtime_updated_at?: number | null
  runtime_error?: string | null
}

export interface SourceHealth {
  source_id: string
  as_of: number
  current: SourceState
  polling: {
    basis: 'cumulative_persisted_counters'
    attempts: number
    successes: number
    failures: number
    success_rate: number | null
    window_success_rate: null
  }
  evidence: {
    basis: 'retained_observations_by_ingestion_time'
    since: number
    until: number
    observations_24h: number
    observations_7d: number
    with_full_text: number
    full_text_coverage: number | null
    content_jobs: Record<string, number>
    content_failure_kinds: Record<string, number>
  }
}

export interface Reminder extends JsonRecord {
  id: string
  title: string
  message: string
  schedule_kind: string
  run_at?: number | null
  /** The rule as data, in words, and the next three times it is due. */
  rule: ReminderRule
  schedule: string
  next_times: number[]
  timezone?: string | null
  next_run_at?: number | null
  enabled: boolean
  priority: number
  completed_at?: number | null
  last_delivery_status?: string | null
  last_delivery_error?: string | null
  ack_enabled?: boolean
  repeat_interval_seconds?: number | null
  repeat_max_attempts?: number
}

export type ReminderRule = { kind: string } & Record<string, string | number | number[]>

/** What one line such as “每周一 9 点 交周报” would become. */
export interface ReminderPreview {
  title: string
  rule: ReminderRule
  next_times: number[]
  schedule: string
  note: string
}

/** A reminder that rang and still waits for an answer. */
export interface OpenOccurrence {
  id: number
  reminder_id: string
  title: string
  message: string
  scheduled_for: number
  repeat_count: number
  next_repeat_at: number | null
  snoozed_until: number | null
}

export interface ReminderOccurrence {
  id: number
  reminder_id: string
  title: string
  message: string
  scheduled_for: number
  acknowledged_at: number | null
  repeat_count: number
  next_repeat_at: number | null
  ack_enabled: boolean
}

export interface AlertDetailRecord extends JsonRecord {
  id: number
  rule_id?: string
  title: string
  message: string
  priority: number
  source_url?: string | null
  notification_category?: string
  reminder_occurrence_id?: number | null
  status: OutboxStatus
  created_at: number
  delivered_at?: number | null
}

export interface ObservationDetail extends JsonRecord {
  id: number
  source_id: string
  publisher: string
  published_at: number
  fetched_at: number
  title: string
  summary: string
  url: string
  attributes?: JsonRecord
  importance: number
  urgency: number
  relevance: number
  confidence: number
  region: string
  topic: string
  source_tier: string
  information_type: string
  handling: string
}

export type ContentLevel = 'metadata' | 'excerpt' | 'full_text' | 'document' | 'analysis'

export interface ContentDocument extends JsonRecord {
  id: number
  observation_id: number
  level: ContentLevel
  source_method: string
  body: string
  media_type: string
  canonical_url: string
  content_hash: string
  rights_policy: string
  language?: string
  metadata?: JsonRecord
  fetched_at: number
  created_at: number
}

export interface ContentFetchState extends JsonRecord {
  status: 'pending' | 'leased' | 'retry' | 'completed' | 'dead'
  attempts: number
  next_attempt_at?: number | null
  last_error?: string | null
  failure_kind?: string | null
  updated_at: number
  completed_at?: number | null
  dead_at?: number | null
}

/** `event` is what the event page shows; null for weather, reminders and messages about the system. */
export interface AlertDetailResponse {
  alert: AlertDetailRecord
  observation?: ObservationDetail | null
  incident?: { source_ids?: string[] } | null
  documents?: ContentDocument[]
  content_fetch?: ContentFetchState | null
  event_key?: string | null
  event?: EventDetail | null
}

export interface ManualEventDraft {
  title: string
  summary: string
  importance: number
  region: string
  topic: string
  source_url: string
}

export interface ConfigRevision extends JsonRecord {
  id?: number
  revision: number
  actor?: string
  reason?: string
  created_at?: number
  active?: boolean
}

export interface SourceTestResult extends JsonRecord {
  observations: number
  elapsed_ms: number
  not_modified?: boolean
  warnings?: string[]
}

export interface AdminJob extends JsonRecord {
  id: string
  kind?: string
  status: AdminJobStatus
  actor?: string
  created_at?: number
  started_at?: number | null
  completed_at?: number | null
  expires_at?: number | null
  result?: SourceTestResult | null
  error?: string | null
}

export interface NewsCatalogFeed extends JsonRecord {
  settings?: Record<string, unknown>
  id: string
  label: string
  section: string
  url: string
  allowed_hosts: string[]
  max_content_age_seconds?: number
  article_url_prefixes?: string[]
}

export interface NewsCatalogEntry extends JsonRecord {
  id: string
  publisher: string
  homepage_url: string
  access_model: 'public' | 'mixed' | 'subscription' | 'licensed'
  integration_mode: 'verified_rss' | 'verified_official_list' | 'verified_hot_board' | 'user_confirmed_official_url' | 'licensed_provider'
  source_kind?: SourceKind
  region?: string
  source_tier?: string
  default_importance?: number
  topic?: string
  feeds: NewsCatalogFeed[]
  evidence_url: string
  notes: string
  verified_on: string
  default_enabled: false
  requires_user_confirmation: true
  content_policy: string
}

export interface OutboxAlert extends JsonRecord {
  id: number
  observation_id?: number | null
  incident_id?: number | null
  reminder_id?: string | null
  rule_id: string
  topic: string
  title: string
  message: string
  priority: number
  confidence?: number
  evidence?: string[]
  tags?: string[]
  click_url?: string
  status: OutboxStatus
  attempts: number
  next_attempt_at?: number | null
  lease_until?: number | null
  last_error?: string | null
  failure_kind?: string | null
  created_at: number
  delivered_at?: number | null
  dead_at?: number | null
}

export interface RuntimeStatus extends JsonRecord {
  heartbeat_at?: number | null
  last_heartbeat_at?: number | null
  applied_revision?: number | null
  started_at?: number | null
  instance_id?: string | null
  state?: 'offline' | 'starting' | 'running' | 'degraded' | 'stopping' | 'failed' | null
  heartbeat_age_seconds?: number | null
  applied_at?: number | null
  code_version?: string | null
  configured_sources?: number
  active_sources?: number
  last_error?: string | null
}

export interface AdminStatus extends JsonRecord {
  database_schema?: number
  observations?: number
  sources?: SourceState[]
  outbox?: Record<string, number | null | undefined>
  outbox_metrics?: {
    oldest_pending_age_seconds?: number | null
    retrying?: number | null
  }
  incidents?: Record<string, number | null | undefined>
  reminders?: Record<string, number | null | undefined>
  config_revision?: { revision?: number; created_at?: number; active?: boolean } | null
  desired_revision?: number | null
  runtime?: RuntimeStatus
  engine?: RuntimeStatus
  applied_revision?: number | null
  heartbeat_at?: number | null
}

export type NotificationCategory = 'news' | 'weather' | 'reminders' | 'system'

export interface NotificationDestination {
  id: string
  topic: string
  label: string
  description: string
}

export interface NotificationPolicy {
  destinations: NotificationDestination[]
  routes: Record<NotificationCategory, string | null>
  fallback: string
}

export interface NotificationSettings {
  policy: NotificationPolicy
  allowed_topics: string[]
  revision: number
  base_url: string
  topics: Array<{
    topic: string
    counts: Record<string, number>
    latest: { id: number; status: string; created_at: number; delivered_at: number | null; last_error: string | null } | null
  }>
}

export interface ConfigResponse {
  managed: { sources?: ManagedSource[]; rules?: ManagedRule[]; analysis?: AnalysisConfig; digest?: DigestConfig; notifications?: NotificationPolicy }
  revision?: { revision?: number; updated_at?: number | null; updated_by?: string | null; reason?: string | null }
  status?: AdminStatus
}

export interface DigestConfig extends JsonRecord {
  enabled?: boolean
  timezone?: string
  daily_time?: string
  item_limit?: number
  observation_limit?: number
  notify?: boolean
  public_base_url?: string
  api_summary?: boolean
  prompt_id?: string
  prompt_version?: number
}

/** Only what the settings page changes; everything else is sent back as it came. */
export interface AnalysisConfig extends JsonRecord {
  enabled?: boolean
  api_enabled?: boolean
  api_base_url?: string
  api_key_env?: string
  timeout_seconds?: number
  region_weights?: Record<string, number>
}

export interface SocialTopic {
  topic_id: number
  title: string
  reason: string
  category: string
  value: number
  region: 'CN' | 'INTL'
  heat: number
  boards: Array<{ name: string; rank: number; last_rank?: number; url?: string; last_seen_at?: number }>
  url: string
  first_seen_at: number
}

export interface SocialSnapshot {
  window_hours: number
  server_time: number
  totals: Partial<Record<'new' | 'accepted' | 'rejected' | 'merged', number>>
  topics: Array<SocialTopic & {
    original: string
    detail: string
    last_seen_at: number
    reviewed: boolean
    /** When the reader could first see it here. */
    listed_at: number
    /** The event the newsrooms write about, when it is the same matter. */
    news: { event_key: string; publishers: number } | null
  }>
}

export interface DigestProviderAttempt {
  provider?: string
  model?: string
  prompt_id?: string
  prompt_version?: string | number
  prompt_hash?: string
  status?: string
  error?: string
  elapsed_ms?: string | number
}

export interface DigestGenerationAttempt {
  id: number
  digest_key: string
  status: 'running' | 'succeeded' | 'failed' | 'interrupted'
  started_at: number
  finished_at?: number | null
  error?: string | null
  providers: DigestProviderAttempt[]
}

export interface DigestRun {
  digest_key: string
  state: 'ai_published' | 'generating' | 'retry_exhausted' | 'ai_retrying' | 'algorithm_published' | 'preparation_failed' | 'unpublished'
  published_version: number | null
  generation_kind: string | null
  published_at: number | null
  preparation?: {
    stage: string
    last_error: string
    first_failed_at: number
    last_failed_at: number
    failure_count: number
  } | null
  retry: {
    status: 'pending' | 'succeeded' | 'failed'
    attempts: number
    next_attempt_at: number | null
    retry_deadline_at: number
    last_error?: string | null
    started_at: number
    updated_at: number
  } | null
  attempts: DigestGenerationAttempt[]
  reserved_attempts: number
  attempt_history_available: boolean
  can_retry_now: boolean
}

/** What the review said about an entry when the digest was made. */
export type NewsSection = 'news' | 'markets' | 'technology'

export interface DigestNote {
  original: string
  reason: string
  /** What has happened since the owner last read about it, and the headline he read then. */
  news: string
  told: string
  certainty: Certainty
  section: NewsSection
}

export interface DigestItem extends JsonRecord {
  note?: DigestNote | null
  cluster_key: string
  section?: NewsSection
  /** Stable event identity when the event-centric digest projection is enabled. */
  event_key?: string
  event_id?: string
  title: string
  summary: string
  score: number
  importance: number
  urgency: number
  relevance: number
  confidence: number
  published_at?: number | null
  regions?: string[]
  topics?: string[]
  source_ids?: string[]
  observation_ids?: number[]
  links?: string[]
  source_tiers?: ('primary' | 'secondary' | 'social')[]
  reports?: DigestReport[]
  handling?: 'digest' | 'immediate'
}

export interface DigestReport extends JsonRecord {
  report_id?: string
  observation_id?: number
  source_id?: string
  publisher?: string
  source_tier?: 'primary' | 'secondary' | 'social'
  relation?: string
  match_score?: number
  score?: number
  is_representative?: boolean
  contradicts?: boolean
  published_at?: number | null
  title?: string
  summary?: string
  url?: string
}

export type NewsEventSort = 'newest' | 'importance'

export interface NewsEventReport extends JsonRecord {
  report_id?: number | null
  observation_id: number
  source_id: string
  publisher?: string
  source_tier: 'primary' | 'secondary' | 'social'
  relation: string
  match_score: number
  is_representative: boolean
  published_at: number
  title: string
  summary: string
  url: string
  created_at?: number
}

export interface NewsEvent extends JsonRecord {
  event_key: string
  fingerprint?: string
  title: string
  summary: string
  score: number
  importance: number
  urgency: number
  relevance: number
  confidence: number
  first_seen_at: number
  last_seen_at: number
  regions: string[]
  topics: string[]
  status: 'active' | 'quiet' | 'closed'
  independent_source_count: number
  reports: NewsEventReport[]
  report_count: number
  reports_truncated: boolean
  handling?: 'digest' | 'immediate'
  created_at?: number
  updated_at?: number
  insight?: EventInsight | null
  talked?: boolean
}

export interface EventInsight {
  outcome: 'push' | 'hold' | 'suppress' | null
  score: number | null
  reasons: string[]
  pushed_at: number | null
  ai_importance: number | null
  headline_zh: string | null
  reason_zh: string | null
  feedback?: string | null
}

export interface AttentionSettings {
  enabled: boolean
  push_score: number
  corroborated_score: number
  corroborated_publishers: number
  urgent_score: number
  max_age_minutes: number
  daily_limit: number
  story_cooldown_hours: number
  market_brief: boolean
  gated_rules: string[]
}

export type AiTask = 'triage' | 'review' | 'link' | 'social' | 'digest'
export type AiErrorKind = 'quota' | 'auth' | 'rate' | 'missing' | 'network' | 'server' | 'output'

export interface AiSettings {
  /** Absent before v0.33. */
  triage_headlines?: boolean
  review_pushes: boolean
  review_digest: boolean
  link_events: boolean
  sort_hot_topics: boolean
  daily_calls: number
  models: Partial<Record<AiTask, string[]>>
}

export interface AiTrial {
  tested_at: number
  duration_ms: number
  review_right?: number
  review_total?: number
  link_right?: number
  link_total?: number
  cost_usd?: number
  /** An overview of an invented day, in the form of a digest summary. */
  digest_sample?: string
  error_kind?: AiErrorKind
  error?: string
}

export interface AiModel {
  model_id: string
  display_name: string
  kind: 'text' | 'image' | 'audio' | 'other'
  available: boolean
  first_seen_at: number
  last_seen_at: number
  failures: number
  blocked_until: number
  error_kind: AiErrorKind | null
  error: string | null
  last_ok_at: number | null
  last_failed_at: number | null
  trial: AiTrial | null
}

export interface AiSnapshot {
  settings: AiSettings
  revision: number
  models: AiModel[]
  catalogue_at: number | null
  server_time: number
  families: Array<{ value: string; family: string; current: string | null }>
  tasks: Record<AiTask, { default: string[]; resolved: string[] }>
  gateway: { failures: number; blocked_until: number; kind: AiErrorKind | null; error: string | null; last_ok_at: number | null; last_failed_at: number | null }
  usage: Array<{ budget_day: string; purpose: 'triage' | 'push' | 'digest' | 'link' | 'social' | 'summary' | 'trial'; model: string; calls: number; items: number; failed: number; input_tokens: number; output_tokens: number; average_ms: number | null }>
  links: { checked: number; same: number }
  waiting_review: number
}

export interface AiJob { id: string; status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'; error?: string | null; result?: Record<string, unknown> | null }

export interface AttentionDecision {
  event_key: string
  outcome: 'push' | 'hold' | 'suppress'
  score: number
  push_score: number | null
  priority: number | null
  publishers: number
  reasons: string[]
  headline: string
  headline_zh: string | null
  reason_zh: string | null
  last_push_at: number | null
  decided_at: number
  verdict?: string | null
}

export interface AttentionSnapshot {
  settings: AttentionSettings
  revision: number
  window_hours: number
  decisions: AttentionDecision[]
  totals: Partial<Record<'push' | 'hold' | 'suppress', number>>
  learned: { trained_at: number; examples: number; vocabulary: number; rising: string[] } | null
  unassessed: number
}

export interface NewsEventResponse {
  events?: NewsEvent[]
  pagination?: PaginationMeta & { has_more?: boolean }
}

export interface DigestCoverage extends JsonRecord {
  source_id: string
  status: string
  observation_count: number
  last_attempt_at?: number | null
  last_success_at?: number | null
  consecutive_failures?: number
}

export interface DigestDetail extends JsonRecord {
  digest_key: string
  version: number
  period_start: number
  period_end: number
  title: string
  summary: string
  generation_kind: string
  item_count: number
  source_count: number
  social_count?: number
  items?: DigestItem[]
  social?: SocialTopic[]
  coverage?: DigestCoverage[]
}

export interface DigestDetailResponse {
  digest: DigestDetail
}

export interface ReminderResponse {
  reminders?: Reminder[]
  open?: OpenOccurrence[]
  server_time?: number
  pagination?: PaginationMeta
}

export interface RevisionResponse {
  revisions?: ConfigRevision[]
  pagination?: PaginationMeta
}

export interface NewsCatalogResponse {
  sources?: NewsCatalogEntry[]
}

export interface OutboxResponse {
  alerts?: OutboxAlert[]
  pagination?: PaginationMeta
}

export interface JobResponse {
  job: AdminJob
}

export interface PaginationMeta {
  total?: number
  next_cursor?: string | number | null
  truncated?: boolean
}

export interface MutationResponse extends JsonRecord {
  revision?: number
  restart_required?: boolean
}

/** Something the owner can or should act on, already written as a sentence. */
export interface ConsoleProblem {
  kind: string
  text: string
  href?: string | null
}

export interface StatusResponse {
  version: string
  now: number
  engine: { state: string | null; heartbeat_age_seconds: number | null }
  revision: number
  problems: ConsoleProblem[]
  counts: { sources: number; failing: number; pending: number }
  quiet_hours: [string, string] | null
}

/** One notification that was sent, or is about to be. */
export interface Message {
  id: number
  title: string
  message: string
  category: string
  priority: number
  status: OutboxStatus
  created_at: number
  delivered_at: number | null
  event_key: string | null
  href: string
}

export interface MessagePage {
  items: Message[]
  next_before: number | null
  total: number
}

export interface TodayEvent {
  event_key: string
  headline: string
  original: string
  reason: string
  importance: number
  section: string
  publishers: number
  last_at: number
  pushed: boolean
  /** People are talking about it on the hot lists. */
  talked: boolean
}

/** How far and along which line, both axes from 0 to 100; `base` is the height of the price it is compared with. */
export interface MarketMove {
  change: string
  direction: -1 | 0 | 1
  heat: number
  points: Array<[number, number]>
  base: number
}

export interface MarketTile {
  code: string
  name: string
  title: string
  price: string
  at: number
  live: boolean
  unusual: boolean
  day: MarketMove
  month: MarketMove | null
  mood: { position: number; word: string } | null
}

export interface MarketGroup { id: string; name: string; items: MarketTile[] }

export interface TodayResponse {
  generated_at: number
  weather: {
    place: string
    title: string
    lines: string[]
    as_of: number
    warnings: Array<{ title: string; level: number; ends_at: number }>
  } | null
  pushes: Message[]
  events: TodayEvent[]
  social: Array<{ key: string | number; title: string; reason: string; heat: number }>
  /** Prices as they are read; the server knows which of them are yields. */
  markets: MarketGroup[]
  agenda: Array<{ when: string; text: string }>
  digest: { digest_key: string; date: string; title: string; headlines: string[] } | null
  /** The latest weekly or monthly review, for two days. */
  review: Pick<Review, 'digest_key' | 'kind' | 'name' | 'lead'> | null
  reminders: Array<{ id: string; title: string; next_at: number }>
  problems: ConsoleProblem[]
}

export interface EventDevelopment {
  at: number
  headline: string
  text: string
  change: number
}

export interface EventBrief {
  headline: string
  reason: string
  certainty: Certainty
  importance: number
  judged_at: number
  developments: EventDevelopment[]
  earlier: { event_key: string; headline: string; at: number } | null
}

export interface EventDetail {
  event_key: string
  title: string
  brief: EventBrief | null
  reports: Array<{ publisher: string; title: string; url: string; published_at: number; official: boolean }>
  pushed: Array<{ id: number; title: string; at: number }>
  section: string
  /** What people make of it, when it is on the hot lists too. */
  talk: { topic_id: number; reason: string; heat: number; boards: Array<{ name: string; rank: number }> } | null
  verdict: Verdict | null
}

export type DigestKind = 'daily' | 'weekly' | 'monthly' | 'yearly'
/** The last day of every published report of a kind, newest first. */
export type DigestDates = Partial<Record<DigestKind, string[]>>

/** A look back at a week or a month. `points` is empty while no model could write it; then `events` stand for it. */
export interface Review {
  digest_key: string
  kind: 'weekly' | 'monthly'
  name: string
  period_start: number
  period_end: number
  published_at: number
  written: boolean
  lead: string
  points: Array<{ kind: string; title: string; text: string; refs: number[] }>
  market: string
  watch: Array<{ when: string; text: string }>
  /** What each point rests on, by its number: headlines with the day they were published. */
  evidence: Record<string, { event_key: string; title: string; reports: Array<[number, string, string]> }>
  events: Array<{ event_key: string; title: string; at: number; publishers: number }>
  event_count: number
  prices: MarketGroup[]
}

export type ReviewSettings = Record<Review['kind'], boolean>

export interface DigestSummary {
  digest_key: string
  date: string
  title: string
  headlines: string[]
  generated_at: number
}

export interface DigestPage {
  items: DigestSummary[]
  next_before: string | null
  total: number
}

/** What one source contributed in the last days. */
export interface SourceContribution {
  source_id: string
  name: string
  enabled: boolean
  collected: number
  notable: number
  digest: number
  pushed: number
  last_item_at: number | null
  failing_since: number | null
}

export interface SourceReport {
  days: number
  items: SourceContribution[]
}
