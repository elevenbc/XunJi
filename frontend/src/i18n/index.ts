import { createI18n } from 'vue-i18n'
import { DEFAULT_LOCALE, messages, type AppLocale } from './messages'

export type { AppLocale } from './messages'

const LOCALE_STORAGE_KEY = 'tripstar-locale'

export const i18n = createI18n({
  legacy: false,
  locale: DEFAULT_LOCALE,
  fallbackLocale: DEFAULT_LOCALE,
  globalInjection: true,
  messages,
})

export const setAppLocale = (locale: AppLocale) => {
  i18n.global.locale.value = locale

  if (typeof window !== 'undefined') {
    localStorage.setItem(LOCALE_STORAGE_KEY, locale)
    document.documentElement.lang = locale
  }
}

export const getCurrentLocale = (): AppLocale => i18n.global.locale.value as AppLocale

if (typeof window !== 'undefined') {
  document.documentElement.lang = getCurrentLocale()
}
