import { afterEach, describe, expect, it, vi } from 'vitest'
import { AdminApi, ApiError } from './api'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function requestUrl(input: string | URL | Request): string {
  if (typeof input === 'string') return input
  if (input instanceof URL) return input.href
  return input.url
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('AdminApi', () => {
  it('uses same-origin cookies and binds mutations to the CSRF cookie', async () => {
    vi.spyOn(document, 'cookie', 'get').mockReturnValue('__Host-eos_csrf=csrf-value')
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(() => Promise.resolve(jsonResponse({ user: {} })))
    const api = new AdminApi()

    await api.login('owner', 'password-value')
    await api.createUser({
      username: 'reader', display_name: 'Reader', password: 'reader-password-value', role: 'viewer',
    })

    const loginInit = fetchMock.mock.calls[0]?.[1]
    expect(loginInit?.credentials).toBe('same-origin')
    expect(new Headers(loginInit?.headers).has('Authorization')).toBe(false)
    const mutationInit = fetchMock.mock.calls[1]?.[1]
    expect(new Headers(mutationInit?.headers).get('X-CSRF-Token')).toBe('csrf-value')
  })

  it('sends the current revision with every configuration mutation', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonResponse({ revision: 8 }))
    const api = new AdminApi()

    await api.configMutate('/api/source-bundles', 'POST', 7, { source: { id: 'news' } })

    const firstCall = fetchMock.mock.calls[0]
    expect(firstCall).toBeDefined()
    const [url, init] = firstCall!
    expect(requestUrl(url)).toBe('/api/source-bundles')
    const headers = new Headers(init?.headers)
    expect(headers.get('If-Match')).toBe('"7"')
  })

  it('builds the queries of the long lists', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(() => Promise.resolve(jsonResponse({ items: [] })))
    const api = new AdminApi()
    await api.newsEvents({ hours: 28, sort: 'importance' })
    await api.newsEvents({ hours: 28, sort: 'newest', cursor: 'opaque cursor' })
    await api.messages({})
    await api.messages({ category: 'weather', query: '小雪', before: 1150 })
    await api.digests()
    await api.digests('2026-11-28')
    expect(fetchMock.mock.calls.map(([url]) => decodeURIComponent(requestUrl(url)))).toEqual([
      '/api/news-events?hours=28&sort=importance&limit=50', '/api/news-events?hours=28&sort=newest&limit=50&cursor=opaque+cursor',
      '/api/messages?limit=50', '/api/messages?limit=50&before_id=1150&category=weather&q=小雪', '/api/digests?limit=30', '/api/digests?limit=30&before=2026-11-28',
    ])
  })

  it('encodes event keys and can take a verdict back', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(() => Promise.resolve(jsonResponse({ saved: true })))
    const api = new AdminApi()
    await api.eventFeedback('event:key', 'no_push')
    await api.eventFeedback('event:key', null)
    expect(requestUrl(fetchMock.mock.calls[0]![0])).toBe('/api/news-events/event%3Akey/feedback')
    expect(fetchMock.mock.calls.map(([, init]) => JSON.parse(init?.body as string) as unknown)).toEqual([{ verdict: 'no_push' }, { verdict: null }])
  })

  it('refuses half an answer instead of handing it to a page', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(new Response('{"managed": {"sources": [', { status: 200 })).mockResolvedValueOnce(new Response('null', { status: 200 }))
    const api = new AdminApi()
    await expect(api.config()).rejects.toMatchObject({ code: 'invalid_response', message: '收到的数据不完整，请重试' })
    await expect(api.config()).rejects.toMatchObject({ code: 'invalid_response' })
  })

  it('reports a time-out that strikes while the body is still arriving', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation((_url, init) => Promise.resolve({ ok: true, status: 200, text: () => new Promise((_resolve, reject) => init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))) } as unknown as Response))
    await expect(new AdminApi().request('/api/config', {}, 20)).rejects.toMatchObject({ code: 'request_timeout', message: '服务器太久没有回应' })
  })

  it('says in Chinese what went wrong, without internal names', async () => {
    const answers: Array<[() => Promise<Response>, string]> = [
      [() => Promise.reject(new TypeError('Failed to fetch')), '网络不通'],
      [() => Promise.resolve(new Response('<html>502 Bad Gateway</html>', { status: 502 })), '服务器暂时没有响应'],
      [() => Promise.resolve(jsonResponse({ error: 'not found' }, 404)), '没有找到，可能已经被删除'],
      [() => Promise.resolve(jsonResponse({ error: 'Traceback in admin.py' }, 500)), '服务器出错了'],
      [() => Promise.resolve(jsonResponse({ error: '名称不能为空。' }, 400)), '名称不能为空'],
      [() => Promise.resolve(jsonResponse({ error: 'too many attempts' }, 429)), '操作太频繁，请过一会儿再试'],
    ]
    for (const [answer, text] of answers) {
      vi.spyOn(globalThis, 'fetch').mockImplementationOnce(answer)
      await expect(new AdminApi().config()).rejects.toThrow(new RegExp(`^${text}$`))
    }
  })

  it('announces an ended session once for every caller, but not a wrong password', async () => {
    const signedOut = vi.fn()
    const api = new AdminApi(signedOut)
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(jsonResponse({ error: 'invalid username or password', code: 'login_failed' }, 401)).mockResolvedValueOnce(jsonResponse({ error: 'unauthorized' }, 401))
    await expect(api.login('owner', 'wrong')).rejects.toThrow('用户名或密码不对')
    expect(signedOut).not.toHaveBeenCalled()
    await expect(api.today()).rejects.toMatchObject({ status: 401 })
    expect(signedOut).toHaveBeenCalledOnce()
  })

  it('turns a revision conflict into a clear refresh instruction', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonResponse({ error: 'stale', code: 'revision_conflict' }, 409))
    const api = new AdminApi()

    const error: unknown = await api.configMutate('/api/sources', 'POST', 3, {}).catch((cause: unknown) => cause)
    expect(error).toBeInstanceOf(ApiError)
    if (!(error instanceof ApiError)) throw new Error('expected ApiError')
    expect(error.status).toBe(409)
    expect(error.code).toBe('revision_conflict')
    expect(error.message).toContain('请先刷新数据')
  })

  it('polls an asynchronous source test until Argus returns a result', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(jsonResponse({ job: { id: 'job-1', status: 'queued' } }, 202))
      .mockResolvedValueOnce(jsonResponse({ job: { id: 'job-1', status: 'running' } }))
      .mockResolvedValueOnce(jsonResponse({ job: { id: 'job-1', status: 'succeeded', result: { observations: 4, elapsed_ms: 27, warnings: [] } } }))
    const api = new AdminApi()

    await expect(api.testSource({ id: 'feed' }, { timeoutMs: 2_000, pollIntervalMs: 100 })).resolves.toMatchObject({ observations: 4, elapsed_ms: 27 })
    expect(fetchMock.mock.calls.map(([url]) => requestUrl(url))).toEqual([
      '/api/test-source',
      '/api/jobs/job-1',
      '/api/jobs/job-1',
    ])
  })

  it('requests job cancellation when the user aborts a source test', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = requestUrl(input)
      if (url === '/api/test-source') return Promise.resolve(jsonResponse({ job: { id: 'job-cancel', status: 'queued' } }, 202))
      if (url.endsWith('/cancel')) return Promise.resolve(jsonResponse({ changed: true }))
      return Promise.resolve(jsonResponse({ job: { id: 'job-cancel', status: 'queued' } }))
    })
    const controller = new AbortController()
    const api = new AdminApi()
    const pending = api.testSource({ id: 'feed' }, { signal: controller.signal, timeoutMs: 2_000, pollIntervalMs: 100 })

    window.setTimeout(() => controller.abort(), 10)
    await expect(pending).rejects.toMatchObject({ code: 'request_cancelled' })
    await vi.waitFor(() => expect(fetchMock.mock.calls.some(([url]) => requestUrl(url) === '/api/jobs/job-cancel/cancel')).toBe(true))
  })

  it('enforces a total source-test deadline and requests cancellation', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = requestUrl(input)
      if (url === '/api/test-source') return Promise.resolve(jsonResponse({ job: { id: 'job-timeout', status: 'queued' } }, 202))
      if (url.endsWith('/cancel')) return Promise.resolve(jsonResponse({ changed: true }))
      return Promise.resolve(jsonResponse({ job: { id: 'job-timeout', status: 'queued' } }))
    })
    const api = new AdminApi()

    await expect(api.testSource({ id: 'feed' }, { timeoutMs: 125, pollIntervalMs: 100 })).rejects.toMatchObject({ code: 'job_timeout' })
    await vi.waitFor(() => expect(fetchMock.mock.calls.some(([url]) => requestUrl(url) === '/api/jobs/job-timeout/cancel')).toBe(true))
  })
})
