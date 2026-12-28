export const BUILT_VERSION = __EOS_VERSION__

const KEY = 'eosReloadedFor'

/** Something is being typed or a form is open: a reload would lose it. */
function editing(): boolean {
  return Boolean(document.querySelector('dialog[open]')) || Boolean(document.activeElement?.matches('input,textarea,select'))
}

/** After a release an open page fetches its new script, once for each version and never while something is being edited. */
export function followVersion(server: string, unsaved: boolean, reload: () => void = () => window.location.reload()): boolean {
  if (!server || server === BUILT_VERSION || unsaved || editing() || sessionStorage.getItem(KEY) === server) return false
  sessionStorage.setItem(KEY, server)
  reload()
  return true
}
