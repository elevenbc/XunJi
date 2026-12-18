/** Browser integrations kept behind a small boundary for non-web hosts. */
export function readLocal(key: string) {
  try { return globalThis.localStorage?.getItem(key) ?? '' }
  catch { return '' }
}

export function writeLocal(key: string, value: string) {
  try { globalThis.localStorage?.setItem(key, value) }
  catch { /* Storage can be disabled in embedded browsers. */ }
}

export const runtimeOrigin = () => globalThis.location?.origin

export function notifySettingsChange(name: string) {
  globalThis.window?.dispatchEvent(new CustomEvent(name))
}

export function applyDarkMode(dark: boolean) {
  globalThis.document?.documentElement.classList.toggle('dark', dark)
}
