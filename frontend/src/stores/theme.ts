import { defineStore } from 'pinia'
import { ref } from 'vue'
import { applyDarkMode, readLocal, writeLocal } from '@/platform/runtime'

const key = 'travel_workbench_theme'

export const useThemeStore = defineStore('theme', () => {
  const theme = ref<'light' | 'dark'>(readLocal(key) === 'dark' ? 'dark' : 'light')

  function applyTheme() {
    applyDarkMode(theme.value === 'dark')
    writeLocal(key, theme.value)
  }

  function toggleTheme() {
    theme.value = theme.value === 'light' ? 'dark' : 'light'
    applyTheme()
  }

  return { theme, applyTheme, toggleTheme }
})
