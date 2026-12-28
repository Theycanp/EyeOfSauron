import { useCallback, useEffect, useState, useSyncExternalStore } from 'react'
import { errorText } from './api'
import { useConsole } from './console'

export interface Snapshot<T> {
  data: T | null
  /** When `data` was read, in milliseconds. */
  at: number | null
  error: string | null
  loading: boolean
}

const EMPTY: Snapshot<never> = { data: null, at: null, error: null, loading: false }

/** One thing read from the server. Only the answer to the latest question counts, and a failure keeps what was read before. */
export class ResourceEntry<T> {
  private snapshot: Snapshot<T> = EMPTY
  private readonly listeners = new Set<() => void>()
  private fetcher: (() => Promise<T>) | null = null
  private run = 0
  private asked = 0
  private latest: Promise<boolean> = Promise.resolve(false)

  readonly subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  readonly read = (): Snapshot<T> => this.snapshot
  get watched(): boolean { return this.listeners.size > 0 }

  use(fetcher: () => Promise<T>): void { this.fetcher = fetcher }

  fresh(seconds: number): boolean {
    return this.snapshot.at !== null && !this.snapshot.error && Date.now() - this.snapshot.at < seconds * 1000
  }

  /** For the page itself: two parts of it may want the same at the same moment. A question that hangs is asked again. */
  readonly renew = (): Promise<boolean> => this.snapshot.loading && Date.now() - this.asked < 15_000 ? this.latest : this.reload()

  /** For the owner and after a change: whatever is on its way was asked too early. */
  readonly reload = (): Promise<boolean> => {
    const { fetcher } = this
    if (!fetcher) return Promise.resolve(false)
    const run = ++this.run
    this.asked = Date.now()
    this.publish({ loading: true })
    this.latest = (async () => {
      try {
        const data = await fetcher()
        if (run !== this.run) return this.latest
        this.publish({ data, at: Date.now(), error: null, loading: false })
        return true
      } catch (failure) {
        if (run !== this.run) return this.latest
        this.publish({ error: errorText(failure), loading: false })
        return false
      }
    })()
    return this.latest
  }

  /** A change made here; an answer still on its way was asked before it and is dropped. */
  readonly change = (update: (data: T) => T): void => {
    if (this.snapshot.data === null) return
    this.run += 1
    this.latest = Promise.resolve(true)
    this.publish({ data: update(this.snapshot.data), loading: false })
  }

  private publish(change: Partial<Snapshot<T>>): void {
    this.snapshot = { ...this.snapshot, ...change }
    this.listeners.forEach((listener) => listener())
  }
}

const KEPT = 60

/** What has been read in this session, so that going back shows a page at once and where it was. */
export class ResourceCache {
  private readonly entries = new Map<string, ResourceEntry<unknown>>()

  entry<T>(key: string): ResourceEntry<T> {
    let entry = this.entries.get(key)
    if (!entry) {
      for (const [old, unused] of this.entries) {
        if (this.entries.size < KEPT) break
        if (!unused.watched) this.entries.delete(old)
      }
      entry = new ResourceEntry<unknown>()
      this.entries.set(key, entry)
    }
    return entry as ResourceEntry<T>
  }

  /** Reads again whatever is on the screen; true when all of it arrived. */
  async refresh(): Promise<boolean> {
    const watched = [...this.entries.values()].filter((entry) => entry.watched)
    return (await Promise.all(watched.map((entry) => entry.reload()))).every(Boolean)
  }
}

export interface Resource<T> extends Snapshot<T> {
  reload: () => Promise<boolean>
  change: (update: (data: T) => T) => void
}

interface Options<T> {
  /** Read again this often while the page is visible. */
  every?: number
  /** An answer younger than this is not asked for again when the page opens or returns to view. */
  fresh?: number
  /** Data that must not be replaced behind the reader's back. */
  hold?: (data: T) => boolean
}

/** Whatever the fetcher depends on belongs into the key: another key is another answer. */
export function useResource<T>(key: string, fetcher: () => Promise<T>, { every, fresh = 15, hold }: Options<T> = {}): Resource<T> {
  const entry = useConsole().cache.entry<T>(key)
  const snapshot = useSyncExternalStore(entry.subscribe, entry.read)
  const held = snapshot.data !== null && Boolean(hold?.(snapshot.data))
  useEffect(() => { entry.use(fetcher) })
  useEffect(() => {
    if (!held && !entry.fresh(fresh)) void entry.renew()
  }, [entry, fresh, held])
  useEffect(() => {
    const visible = () => document.visibilityState === 'visible'
    const resume = () => { if (visible() && !held && !entry.fresh(fresh)) void entry.renew() }
    const timer = every ? window.setInterval(() => { if (visible() && !held && !entry.fresh(every - 1)) void entry.renew() }, every * 1000) : undefined
    document.addEventListener('visibilitychange', resume)
    window.addEventListener('online', resume)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', resume)
      window.removeEventListener('online', resume)
    }
  }, [entry, every, fresh, held])
  return { ...snapshot, reload: entry.reload, change: entry.change }
}

export interface Listing<T, C> { items: T[]; next: C | null; total: number | null; pages: number }

export interface ListingResource<T, C> extends Resource<Listing<T, C>> {
  more: () => Promise<void>
  loadingMore: boolean
  moreError: string
}

/** A long list, read page by page. Once it has grown it is only replaced when the reader asks. */
export function useListing<T, C extends string | number>(
  key: string,
  load: (cursor: C | null) => Promise<{ items: T[]; next: C | null; total?: number | null }>,
  identity: (item: T) => string | number,
): ListingResource<T, C> {
  const resource = useResource<Listing<T, C>>(key, async () => {
    const page = await load(null)
    return { items: page.items, next: page.next, total: page.total ?? null, pages: 1 }
  }, { fresh: 60, hold: (data) => data.pages > 1 })
  const [loadingMore, setLoadingMore] = useState(false)
  const [moreError, setMoreError] = useState('')
  const { data, change } = resource
  const cursor = data?.next ?? null
  const more = useCallback(async () => {
    if (cursor === null) return
    setLoadingMore(true)
    setMoreError('')
    try {
      const page = await load(cursor)
      change((current) => {
        if (current.next !== cursor) return current // the list was read anew meanwhile
        const known = new Set(current.items.map(identity))
        return { items: [...current.items, ...page.items.filter((item) => !known.has(identity(item)))], next: page.next, total: page.total ?? current.total, pages: current.pages + 1 }
      })
    } catch (failure) { setMoreError(errorText(failure)) } finally { setLoadingMore(false) }
  }, [change, cursor, identity, load])
  return { ...resource, more, loadingMore, moreError }
}
