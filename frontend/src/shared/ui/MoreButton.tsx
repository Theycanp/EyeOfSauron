import { useEffect, useRef } from 'react'
import { ChevronDown, RefreshCw } from 'lucide-react'
import type { ListingResource } from '../resource'

/** The end of a long list: reads on by itself when it comes near the screen, and can be pressed. */
export function MoreButton<T, C>({ listing }: { listing: ListingResource<T, C> }) {
  const { data, more, loadingMore, moreError } = listing
  const end = useRef<HTMLDivElement>(null)
  const ready = data?.next != null && !loadingMore && !moreError
  useEffect(() => {
    if (!ready || !end.current || !('IntersectionObserver' in window)) return
    const observer = new IntersectionObserver((entries) => { if (entries.some((entry) => entry.isIntersecting)) void more() }, { rootMargin: '700px' })
    observer.observe(end.current)
    return () => observer.disconnect()
  }, [more, ready])
  if (data?.next == null) return null
  return <div className="load-more" ref={end}>
    {moreError && <p className="form-error" role="alert">{moreError}</p>}
    <button className="button subtle" disabled={loadingMore} onClick={() => { void more() }}>{loadingMore ? <RefreshCw className="spin" size={16} /> : <ChevronDown size={16} />}{loadingMore ? '正在读取…' : '更早的'}</button>
  </div>
}
