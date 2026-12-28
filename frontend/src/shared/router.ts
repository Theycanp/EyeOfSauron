import { useEffect, useMemo, useSyncExternalStore } from 'react'
import { parseRoute, type Route } from './routes'

const MOVED = 'eos:moved'
type Place = { eos?: number } | null

/** Asked before a page with unsaved input is left through a link. */
let mayLeave: () => boolean = () => true
export function guardLeaving(ask: () => boolean): () => void {
  mayLeave = ask
  return () => { mayLeave = () => true }
}

function depth(): number { return (window.history.state as Place)?.eos ?? 0 }

const scrolled = new Map<number, number>()
let arrival: 'top' | 'back' | 'stay' = 'stay'

export function navigate(href: string, { replace = false, scroll = replace ? 'stay' : 'top' }: { replace?: boolean; scroll?: 'top' | 'stay' } = {}): void {
  const target = new URL(href, window.location.href)
  if (target.origin !== window.location.origin) return
  if (!replace && !mayLeave()) return
  const next = replace ? depth() : depth() + 1
  if (!replace) scrolled.set(depth(), window.scrollY)
  window.history[replace ? 'replaceState' : 'pushState']({ eos: next }, '', target)
  arrival = scroll
  window.dispatchEvent(new Event(MOVED))
}

/** Back to where the reader came from, or to `otherwise` when a notification opened this page. */
export function goBack(otherwise: string): void {
  if (depth() > 0) window.history.back()
  else navigate(otherwise, { replace: true, scroll: 'top' })
}

function subscribe(listener: () => void): () => void {
  const back = () => { arrival = 'back'; listener() }
  window.addEventListener('popstate', back)
  window.addEventListener('hashchange', listener)
  window.addEventListener(MOVED, listener)
  return () => {
    window.removeEventListener('popstate', back)
    window.removeEventListener('hashchange', listener)
    window.removeEventListener(MOVED, listener)
  }
}

export function useAddress(): string {
  return useSyncExternalStore(subscribe, () => window.location.href)
}

export function useRoute(): Route {
  const address = useAddress()
  return useMemo(() => parseRoute(address), [address])
}

/** New pages start at the top, going back returns to the same line, `#item-3` brings that item into view. */
export function useScrollPosition(): void {
  const address = useAddress()
  useEffect(() => {
    window.history.scrollRestoration = 'manual'
    const remember = () => scrolled.set(depth(), window.scrollY)
    window.addEventListener('scrollend', remember)
    return () => window.removeEventListener('scrollend', remember)
  }, [])
  useEffect(() => {
    const kind = arrival
    arrival = 'stay'
    if (kind === 'stay') return
    const anchor = new URL(address).hash
    if (kind === 'top' && anchor && !anchor.startsWith('#/')) {
      document.getElementById(anchor.slice(1))?.scrollIntoView()
      return
    }
    const line = kind === 'back' ? scrolled.get(depth()) ?? 0 : 0
    window.scrollTo(0, line)
    if (window.scrollY >= line) return
    // The page is still being filled; follow it until the line exists or the reader takes over.
    const observer = new ResizeObserver(() => { window.scrollTo(0, line); if (window.scrollY >= line) stop() })
    const stop = () => { observer.disconnect(); window.clearTimeout(timer) }
    const timer = window.setTimeout(stop, 3000)
    observer.observe(document.body)
    window.addEventListener('pointerdown', stop, { once: true })
    window.addEventListener('wheel', stop, { once: true })
    return stop
  }, [address])
}
