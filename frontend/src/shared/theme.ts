import { useSyncExternalStore } from 'react'

export type ThemeChoice = 'system' | 'light' | 'dark'
/** The colour of a rising price. */
export type RiseColour = 'red' | 'green'

const KEY = 'eosThemeChoice'
const RISE = 'eosRiseColour'
const CHANGED = 'eos:theme'
const bars = { light: '#ffffff', dark: '#191c1e' }

function systemDark(): MediaQueryList | undefined {
  return window.matchMedia?.('(prefers-color-scheme: dark)')
}

function read(): ThemeChoice {
  const saved = localStorage.getItem(KEY)
  return saved === 'light' || saved === 'dark' ? saved : 'system'
}

function readRise(): RiseColour { return localStorage.getItem(RISE) === 'green' ? 'green' : 'red' }

function apply(): void {
  if (readRise() === 'green') document.documentElement.dataset.rise = 'green'
  else delete document.documentElement.dataset.rise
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

export function chooseRise(colour: RiseColour): void {
  if (colour === 'red') localStorage.removeItem(RISE)
  else localStorage.setItem(RISE, colour)
  apply()
  window.dispatchEvent(new Event(CHANGED))
}

function subscribe(listener: () => void): () => void {
  window.addEventListener(CHANGED, listener)
  return () => window.removeEventListener(CHANGED, listener)
}

export function useTheme(): ThemeChoice { return useSyncExternalStore(subscribe, read) }
export function useRise(): RiseColour { return useSyncExternalStore(subscribe, readRise) }
