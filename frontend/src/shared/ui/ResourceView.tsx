import type { ReactNode } from 'react'
import { CircleAlert, RefreshCw } from 'lucide-react'
import type { Resource } from '../resource'
import { shortTime } from '../time'

/** Loading, failure and old data look the same on every page. */
export function ResourceView<T>({ resource, waiting = '正在读取…', children }: { resource: Resource<T>; waiting?: string; children: (data: T) => ReactNode }) {
  const { data, at, error, loading, reload } = resource
  const retry = <button className="text-button" disabled={loading} onClick={() => { void reload() }}>重试</button>
  if (data === null) {
    if (error) return <div className="inline-error" role="alert"><CircleAlert size={17} /><span>{error}</span>{retry}</div>
    return <div className="loading-state" role="status"><RefreshCw className="spin" size={24} />{waiting}</div>
  }
  return <>
    {error && <div className="inline-error stale" role="alert"><CircleAlert size={17} /><span>{error}，显示的是 {shortTime(at === null ? null : at / 1000)} 的内容</span>{retry}</div>}
    {children(data)}
  </>
}
