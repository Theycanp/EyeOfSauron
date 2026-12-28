import { createContext, useCallback, useContext, useEffect, useId, useState } from 'react'
import { errorText, type AdminApi } from './api'
import type { ResourceCache } from './resource'
import type { Confirmation } from './ui/ConfirmDialog'

export interface Console {
  api: AdminApi
  cache: ResourceCache
  userId: number | null
  can: (permission: string) => boolean
  notify: (text: string, tone?: 'success' | 'error') => void
  confirm: (question: Confirmation) => Promise<boolean>
  signOut: () => void
  /** Told by every form that holds something the owner has not saved yet. */
  setUnsaved: (form: string, unsaved: boolean) => void
}

export const ConsoleContext = createContext<Console | null>(null)

export function useConsole(): Console {
  const value = useContext(ConsoleContext)
  if (!value) throw new Error('Page rendered outside the console')
  return value
}

export interface Action {
  busy: string | null
  error: string
  message: string
  /** Runs `work` and shows the text it returns, or why it failed. */
  run: (work: () => Promise<string | void>, name?: string) => Promise<boolean>
}

export function useAction(): Action {
  const [state, setState] = useState<Omit<Action, 'run'>>({ busy: null, error: '', message: '' })
  const run = useCallback(async (work: () => Promise<string | void>, name = 'work') => {
    setState({ busy: name, error: '', message: '' })
    try {
      const message = await work()
      setState({ busy: null, error: '', message: message || '' })
      return true
    } catch (failure) {
      setState({ busy: null, error: errorText(failure), message: '' })
      return false
    }
  }, [])
  return { ...state, run }
}

export function useUnsaved(unsaved: boolean): void {
  const { setUnsaved } = useConsole()
  const form = useId()
  useEffect(() => {
    setUnsaved(form, unsaved)
    return () => setUnsaved(form, false)
  }, [form, setUnsaved, unsaved])
}

export interface Draft<T> {
  value: T | null
  dirty: boolean
  /** The revision the draft was made from: saving must be refused instead of undoing somebody else's change. */
  revision: number
  conflict: boolean
  edit: (value: T) => void
  reset: () => void
}

/** A form over saved settings: follows the server until something is edited. */
export function useDraft<T>(saved: T | null, revision: number): Draft<T> {
  const [edited, setEdited] = useState<{ value: T; base: T; revision: number } | null>(null)
  const open = edited && JSON.stringify(edited.value) !== JSON.stringify(edited.base) ? edited : null
  useUnsaved(open !== null)
  const edit = (value: T) => {
    const base = open?.base ?? saved
    if (base !== null) setEdited({ value, base, revision: open?.revision ?? revision })
  }
  return {
    value: open ? open.value : saved, dirty: open !== null, revision: open ? open.revision : revision,
    conflict: open !== null && open.revision !== revision, edit, reset: () => setEdited(null),
  }
}
