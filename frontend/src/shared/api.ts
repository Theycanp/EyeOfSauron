import type {
  AdminAuthAuditResponse, AdminJob, AdminUserResponse, AiJob, AiSettings, AiSnapshot, AlertDetailResponse, AttentionSettings, AttentionSnapshot,
  AuthResponse, ConfigResponse, DigestDates, DigestDetailResponse, DigestKind, DigestPage, DigestRun, EventDetail, JobResponse, ManualEventDraft, MessagePage, MutationResponse,
  NewsCatalogResponse, NewsEventResponse, NewsEventSort, NotificationPolicy, NotificationSettings, OutboxResponse, OutboxStatus, ReminderOccurrence,
  ReminderPreview, ReminderResponse, RevisionResponse, SocialSnapshot, SourceHealth, SourceReport, SourceTestResult, StatusResponse, TodayResponse, Verdict,
  WeatherAlertSettings, WeatherPlace, WeatherPlaceResolution, WeatherProvider, WeatherProviderChannel, WeatherProviderPoliciesResponse, WeatherStatus,
  WeatherSubscription, Review, ReviewSettings,
} from './types'

type ApiErrorPayload = {
  error?: string | { code?: string; message?: string }
  code?: string
}

type SourceTestStart = Partial<SourceTestResult> & { job?: AdminJob }

export class ApiError extends Error {
  readonly status: number
  readonly code: string | null

  constructor(message: string, status: number, code: string | null = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

const plainFailures: Record<number, string> = {
  400: '内容不符合要求', 404: '没有找到，可能已经被删除', 409: '内容刚刚在别处改过', 429: '操作太频繁，请过一会儿再试',
  502: '服务器暂时没有响应', 503: '服务器正忙，请稍后再试', 504: '服务器暂时没有响应',
}

/** What went wrong in words the owner reads; answers in English get a Chinese lead. */
function serverFailure(answer: unknown, status: number): ApiError {
  const body = (typeof answer === 'object' && answer !== null ? answer : {}) as ApiErrorPayload
  const nested = typeof body.error === 'object' && body.error ? body.error : null
  const code = body.code || nested?.code || null
  // Pages go on with the sentence, so the server's full stop is left out.
  const detail = ((typeof body.error === 'string' ? body.error : nested?.message) || '').replace(/。$/, '')
  if (status === 401) return code === 'login_failed' ? new ApiError('用户名或密码不对', status, code) : new ApiError('登录已失效，请重新登录', status, code || 'unauthorized')
  if (status === 403) return new ApiError(code === 'csrf_failed' ? '安全校验已失效，请刷新页面后重试' : '当前账户没有执行此操作的权限', status, code || 'forbidden')
  if (status === 409 && code === 'revision_conflict') return new ApiError('配置已在别处修改。请先刷新数据，核对后再改一次。', status, code)
  if (/\p{Script=Han}/u.test(detail)) return new ApiError(detail, status, code)
  const lead = plainFailures[status] || (status >= 500 ? '服务器出错了' : '请求没有成功')
  return new ApiError(detail && [400, 409, 422].includes(status) ? `${lead}（${detail}）` : lead, status, code)
}

export function errorText(failure: unknown): string {
  return failure instanceof Error ? failure.message : '操作没有成功，请重试'
}

function aborted(): never {
  throw new ApiError('操作已取消', 499, 'request_cancelled')
}

function wait(ms: number, signal?: AbortSignal | null): Promise<void> {
  if (signal?.aborted) aborted()
  return new Promise((resolve, reject) => {
    const finish = () => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }
    const timer = window.setTimeout(finish, ms)
    const onAbort = () => {
      window.clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
      reject(new DOMException('Operation aborted', 'AbortError'))
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

function sourceTestResult(job: AdminJob): SourceTestResult | null {
  if (!['succeeded', 'completed'].includes(job.status)) return null
  const result = job.result
  if (!result || !Number.isFinite(Number(result.observations)) || !Number.isFinite(Number(result.elapsed_ms))) {
    throw new ApiError('连接测试已完成，但服务器没有返回可用结果', 502, 'invalid_job_result')
  }
  return {
    ...result,
    observations: Number(result.observations),
    elapsed_ms: Number(result.elapsed_ms),
    warnings: Array.isArray(result.warnings) ? result.warnings.map(String) : [],
  }
}

export class AdminApi {
  private readonly onSignedOut: () => void

  /** `onSignedOut` hears about every answer that says the session has ended. */
  constructor(onSignedOut: () => void = () => undefined) {
    this.onSignedOut = onSignedOut
  }

  async request<T>(path: string, options: RequestInit = {}, timeoutMs = 15_000): Promise<T> {
    const controller = new AbortController()
    const externalSignal = options.signal
    let callerAborted = Boolean(externalSignal?.aborted)
    const abortFromCaller = () => {
      callerAborted = true
      controller.abort()
    }
    if (callerAborted) controller.abort()
    else externalSignal?.addEventListener('abort', abortFromCaller, { once: true })
    const timer = window.setTimeout(() => controller.abort(), timeoutMs)
    const headers = new Headers(options.headers)
    const method = (options.method || 'GET').toUpperCase()
    if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
      const name = '__Host-eos_csrf='
      const csrf = document.cookie.split('; ').find((part) => part.startsWith(name))?.slice(name.length)
      if (csrf) headers.set('X-CSRF-Token', decodeURIComponent(csrf))
    }
    if (options.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
    try {
      const response = await fetch(path, { ...options, headers, credentials: 'same-origin', signal: controller.signal })
      const text = await response.text()
      let body: unknown
      try { body = JSON.parse(text) } catch { body = undefined }
      if (!response.ok) {
        const failure = serverFailure(body, response.status)
        if (failure.status === 401 && failure.code !== 'login_failed') this.onSignedOut()
        throw failure
      }
      // Half an answer is no answer: rendering it would take the page down.
      if (typeof body !== 'object' || body === null) throw new ApiError('收到的数据不完整，请重试', 502, 'invalid_response')
      return body as T
    } catch (error) {
      if (error instanceof ApiError) throw error
      if (error instanceof DOMException && error.name === 'AbortError') {
        if (callerAborted) throw new ApiError('操作已取消', 499, 'request_cancelled')
        throw new ApiError('服务器太久没有回应', 408, 'request_timeout')
      }
      // fetch reports every lost connection as a TypeError.
      if (error instanceof TypeError) throw new ApiError('网络不通', 0, 'network')
      throw error
    } finally {
      window.clearTimeout(timer)
      externalSignal?.removeEventListener('abort', abortFromCaller)
    }
  }

  status(): Promise<StatusResponse> { return this.request('/api/status') }
  today(): Promise<TodayResponse> { return this.request('/api/today') }
  messages(options: { category?: string; query?: string; before?: number | null }): Promise<MessagePage> {
    const query = new URLSearchParams({ limit: '50' })
    if (options.before) query.set('before_id', String(options.before))
    if (options.category) query.set('category', options.category)
    if (options.query) query.set('q', options.query)
    return this.request(`/api/messages?${query}`)
  }
  sourceReport(days = 30): Promise<SourceReport> { return this.request(`/api/source-report?days=${days}`) }
  config(): Promise<ConfigResponse> { return this.request('/api/config') }
  notifications(): Promise<NotificationSettings> { return this.request('/api/notifications') }
  saveNotifications(policy: NotificationPolicy, revision: number): Promise<MutationResponse> {
    return this.configMutate('/api/notifications', 'POST', revision, policy)
  }
  testNotificationTopic(topic: string): Promise<{ alert_id: number; queued: boolean }> {
    return this.request('/api/notifications/test', { method: 'POST', body: JSON.stringify({ topic }) })
  }
  session(): Promise<AuthResponse> { return this.request('/api/auth/session') }
  login(username: string, password: string): Promise<AuthResponse> {
    return this.request('/api/auth/login', { method: 'POST', body: JSON.stringify({ username, password }) })
  }
  logout(): Promise<{ logged_out: boolean }> { return this.request('/api/auth/logout', { method: 'POST', body: '{}' }) }
  users(): Promise<AdminUserResponse> { return this.request('/api/users') }
  authAudit(): Promise<AdminAuthAuditResponse> { return this.request('/api/users/audit') }
  createUser(body: { username: string; display_name: string; password: string; role: string }): Promise<MutationResponse> {
    return this.request('/api/users', { method: 'POST', body: JSON.stringify(body) })
  }
  updateUser(id: number, body: { display_name: string; role: string; enabled: boolean }): Promise<MutationResponse> {
    return this.request(`/api/users/${id}`, { method: 'POST', body: JSON.stringify(body) })
  }
  resetUserPassword(id: number, password: string): Promise<MutationResponse> {
    return this.request(`/api/users/${id}/password`, { method: 'POST', body: JSON.stringify({ password }) })
  }
  revokeUserSessions(id: number): Promise<MutationResponse> {
    return this.request(`/api/users/${id}/revoke-sessions`, { method: 'POST', body: '{}' })
  }
  reminders(): Promise<ReminderResponse> { return this.request('/api/reminders') }
  previewReminder(text: string, timezone: string): Promise<{ preview: ReminderPreview }> {
    return this.request('/api/reminders/preview', { method: 'POST', body: JSON.stringify({ text, timezone }) })
  }
  reminderOccurrence(id: number): Promise<{ occurrence: ReminderOccurrence }> {
    return this.request(`/api/reminders/occurrences/${id}`)
  }
  weather(): Promise<WeatherStatus> { return this.request('/api/weather') }
  weatherProviderPolicies(subscriptionId = 'home'): Promise<WeatherProviderPoliciesResponse> {
    return this.request(`/api/weather/providers?${new URLSearchParams({ subscription_id: subscriptionId })}`)
  }
  updateWeatherProviderPolicy(
    provider: WeatherProvider,
    kind: WeatherProviderChannel,
    body: { enabled: boolean; interval_seconds: number; daily_budget: number; subscription_id?: string },
  ): Promise<{ policy: WeatherProviderPoliciesResponse['policies'][number]; restart_required?: boolean }> {
    return this.request(`/api/weather/providers/${encodeURIComponent(provider)}/${encodeURIComponent(kind)}`, {
      method: 'POST', body: JSON.stringify(body),
    })
  }
  weatherPlaces(query: string): Promise<{ places: WeatherPlace[] }> {
    return this.request(`/api/weather/places?q=${encodeURIComponent(query)}`, {}, 20_000)
  }
  weatherPlaceResolution(latitude: number, longitude: number): Promise<WeatherPlaceResolution> {
    const query = new URLSearchParams({ lat: String(latitude), lon: String(longitude) })
    return this.request(`/api/weather/place-resolution?${query}`, {}, 20_000)
  }
  saveWeather(subscription: Omit<WeatherSubscription, 'id'>): Promise<{ subscription: WeatherSubscription }> {
    return this.request('/api/weather', { method: 'POST', body: JSON.stringify(subscription) })
  }
  saveWeatherSettings(settings: WeatherAlertSettings): Promise<{ settings: WeatherAlertSettings }> {
    return this.request('/api/weather/settings', { method: 'POST', body: JSON.stringify(settings) })
  }
  revisions(): Promise<RevisionResponse> { return this.request('/api/revisions') }
  alert(id: number): Promise<AlertDetailResponse> { return this.request(`/api/alerts/${id}`) }
  createEvent(body: ManualEventDraft): Promise<AlertDetailResponse> {
    return this.request('/api/events', { method: 'POST', body: JSON.stringify(body) })
  }
  newsCatalog(): Promise<NewsCatalogResponse> { return this.request('/api/news-catalog') }
  newsEvents(options: { hours: number; sort: NewsEventSort; limit?: number; cursor?: string | null }): Promise<NewsEventResponse> {
    const query = new URLSearchParams({
      hours: String(options.hours),
      sort: options.sort,
      limit: String(options.limit ?? 50),
    })
    if (options.cursor) query.set('cursor', options.cursor)
    return this.request(`/api/news-events?${query}`)
  }
  attention(hours = 48): Promise<AttentionSnapshot> { return this.request(`/api/attention?hours=${hours}`) }
  saveAttention(settings: AttentionSettings, revision: number): Promise<{ revision: number }> {
    return this.request('/api/attention', { method: 'POST', body: JSON.stringify(settings), headers: { 'If-Match': `"${revision}"` } })
  }
  social(hours = 48): Promise<SocialSnapshot> { return this.request(`/api/social?hours=${hours}`) }
  ai(): Promise<AiSnapshot> { return this.request('/api/ai') }
  saveAi(settings: AiSettings, revision: number): Promise<{ revision: number }> {
    return this.request('/api/ai', { method: 'POST', body: JSON.stringify(settings), headers: { 'If-Match': `"${revision}"` } })
  }
  refreshAiModels(): Promise<{ job: AiJob }> { return this.request('/api/ai/refresh', { method: 'POST', body: '{}' }) }
  tryAiModel(model: string): Promise<{ job: AiJob }> { return this.request('/api/ai/trial', { method: 'POST', body: JSON.stringify({ model }) }) }
  resumeAi(): Promise<{ resumed: boolean }> { return this.request('/api/ai/resume', { method: 'POST', body: '{}' }) }
  aiJob(id: string): Promise<{ job: AiJob }> { return this.request(`/api/jobs/${encodeURIComponent(id)}`) }
  newsEvent(key: string): Promise<EventDetail> { return this.request(`/api/news-events/${encodeURIComponent(key)}`) }
  eventFeedback(key: string, verdict: Verdict | null): Promise<{ saved: boolean }> {
    return this.request(`/api/news-events/${encodeURIComponent(key)}/feedback`, { method: 'POST', body: JSON.stringify({ verdict }) })
  }
  sourceHealth(sourceId: string): Promise<{ health: SourceHealth }> {
    return this.request(`/api/source-health/${encodeURIComponent(sourceId)}`)
  }
  digests(before?: string | null, kind: DigestKind = 'daily'): Promise<DigestPage> {
    return this.request(`/api/digests?${new URLSearchParams({ limit: '30', ...(kind === 'daily' ? {} : { kind }), ...(before ? { before } : {}) })}`)
  }
  digestDates(): Promise<{ dates: DigestDates }> { return this.request('/api/digest-dates') }
  digest(key: string): Promise<DigestDetailResponse> { return this.request(`/api/digests/${encodeURIComponent(key)}`) }
  review(key: string): Promise<{ review: Review }> { return this.request(`/api/reviews/${encodeURIComponent(key)}`) }
  reviewSettings(): Promise<{ settings: ReviewSettings }> { return this.request('/api/reviews') }
  saveReviewSettings(settings: Partial<ReviewSettings>): Promise<{ settings: ReviewSettings }> {
    return this.request('/api/reviews', { method: 'POST', body: JSON.stringify(settings) })
  }
  digestRuns(): Promise<{ runs: DigestRun[] }> {
    return this.request('/api/digest-runs?limit=30')
  }
  digestRun(key: string): Promise<{ run: DigestRun }> {
    return this.request(`/api/digest-runs/${encodeURIComponent(key)}`)
  }
  retryDigestNow(key: string, requestId: string): Promise<JobResponse> {
    return this.request(`/api/digest-runs/${encodeURIComponent(key)}/retry`, {
      method: 'POST', body: JSON.stringify({ request_id: requestId }),
    })
  }

  outbox(status: Extract<OutboxStatus, 'dead' | 'pending'>, beforeId?: number): Promise<OutboxResponse> {
    const query = new URLSearchParams({ status, limit: '50' })
    if (beforeId) query.set('before_id', String(beforeId))
    return this.request(`/api/outbox?${query}`)
  }

  mutate(path: string, method: 'POST' | 'DELETE', body?: unknown): Promise<MutationResponse> {
    return this.request(path, { method, body: body === undefined ? undefined : JSON.stringify(body) })
  }

  configMutate(path: string, method: 'POST' | 'DELETE', expectedRevision: number, body?: unknown): Promise<MutationResponse> {
    if (!Number.isInteger(expectedRevision) || expectedRevision < 0) {
      throw new ApiError('还没有读到当前配置，请先刷新数据', 409, 'revision_unknown')
    }
    return this.request(path, {
      method,
      headers: {
        'If-Match': `"${expectedRevision}"`,
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  }

  async testSource(source: unknown, options: { signal?: AbortSignal; timeoutMs?: number; pollIntervalMs?: number } = {}): Promise<SourceTestResult> {
    const timeoutMs = options.timeoutMs ?? 90_000
    const pollIntervalMs = Math.max(100, options.pollIntervalMs ?? 1_000)
    const deadline = Date.now() + timeoutMs
    let jobId: string | null = null
    try {
      const started = await this.request<SourceTestStart>(
        '/api/test-source',
        { method: 'POST', body: JSON.stringify({ source }), signal: options.signal },
        Math.min(15_000, timeoutMs),
      )
      if (Number.isFinite(Number(started.observations)) && Number.isFinite(Number(started.elapsed_ms))) {
        return { ...started, observations: Number(started.observations), elapsed_ms: Number(started.elapsed_ms) }
      }
      if (!started.job?.id) throw new ApiError('服务器没有返回连接测试任务', 502, 'missing_job')
      jobId = started.job.id
      let job = started.job
      while (Date.now() < deadline) {
        const result = sourceTestResult(job)
        if (result) return result
        if (job.status === 'failed' || job.status === 'expired') {
          const message = job.error || (job.status === 'expired' ? '连接测试任务已过期' : '连接测试失败')
          throw new ApiError(message, 422, job.status === 'expired' ? 'job_expired' : 'job_failed')
        }
        if (job.status === 'cancelled') throw new ApiError('连接测试已取消', 499, 'job_cancelled')
        await wait(Math.min(pollIntervalMs, Math.max(1, deadline - Date.now())), options.signal)
        const remaining = deadline - Date.now()
        if (remaining <= 0) break
        const response = await this.request<JobResponse>(
          `/api/jobs/${encodeURIComponent(jobId)}`,
          { signal: options.signal },
          Math.min(15_000, remaining),
        )
        job = response.job
      }
      void this.cancelJob(jobId)
      throw new ApiError(`连接测试超过 ${Math.ceil(timeoutMs / 1_000)} 秒仍未完成，任务已请求取消`, 408, 'job_timeout')
    } catch (error) {
      if (jobId && options.signal?.aborted) void this.cancelJob(jobId)
      if (typeof error === 'object' && error !== null && 'name' in error && error.name === 'AbortError') aborted()
      throw error
    }
  }

  async cancelJob(jobId: string): Promise<boolean> {
    try {
      const response = await this.request<{ changed?: boolean }>(
        `/api/jobs/${encodeURIComponent(jobId)}/cancel`,
        { method: 'POST', body: '{}' },
      )
      return Boolean(response.changed)
    } catch {
      return false
    }
  }
}
