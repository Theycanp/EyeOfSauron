import { useSyncExternalStore } from 'react'

export type ThemeChoice = 'system' | 'light' | 'dark'

const KEY = 'eosThemeChoice'
const CHANGED = 'eos:theme'
const bars = { light: '#ffffff', dark: '#191c1e' }

function systemDark(): MediaQueryList | undefined {
  return window.matchMedia?.('(prefers-color-scheme: dark)')
}

function read(): ThemeChoice {
  const saved = localStorage.getItem(KEY)
  return saved === 'light' || saved === 'dark' ? saved : 'system'
}

function apply(): void {
  const choice = read()
  // Without the attribute the style sheet follows the system by itself.
  if (choice === 'system') delete document.documentElement.dataset.theme
  else document.documentElement.dataset.theme = choice
  const dark = choice === 'system' ? systemDark()?.matches : choice === 'dark'
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', bars[dark ? 'dark' : 'light'])
}

/** Called before the first paint. The old key was written on every first visit, so it says nothing about a choice. */
export function startTheme(): void {
  localStorage.removeItem('eosTheme')
  apply()
  systemDark()?.addEventListener?.('change', apply)
}

export function chooseTheme(choice: ThemeChoice): void {
  if (choice === 'system') localStorage.removeItem(KEY)
  else localStorage.setItem(KEY, choice)
  apply()
  window.dispatchEvent(new Event(CHANGED))
}

export function useTheme(): ThemeChoice {
  return useSyncExternalStore((listener) => {
    window.addEventListener(CHANGED, listener)
    return () => window.removeEventListener(CHANGED, listener)
  }, read)
}
