<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { MapPinned, Settings2, Moon, Sun, Route } from 'lucide-vue-next'
import { useThemeStore } from '@/stores/theme'
import { useTripStore } from '@/stores/trip'
import { currentPlanId } from '@/platform/tripSession'

defineEmits<{ settings: [] }>()
const { t } = useI18n()
const theme = useThemeStore()
const trip = useTripStore()
const planId = computed(() => trip.planId || currentPlanId())
const links = [{ path: '/', title: 'app.planner' }, { path: '/knowledge', title: 'app.knowledge' }]
</script>

<template>
  <header class="sticky top-0 z-20 border-b border-slate-200 bg-white/90 backdrop-blur dark:border-slate-800 dark:bg-slate-900/90">
    <div class="flex h-14 items-center gap-2 sm:gap-6 md:gap-10" :class="$route.name === 'Result' ? 'px-4 lg:px-6' : 'frame'">
      <RouterLink to="/" class="flex items-center gap-2.5 text-[17px] font-bold" :aria-label="t('app.title')">
        <span class="grid size-8 place-items-center rounded-[10px] bg-teal-600 text-white"><MapPinned :size="20" /></span>
        <span class="hidden items-baseline gap-1.5 whitespace-nowrap sm:flex">
          寻迹
          <span class="text-xs font-medium tracking-wide text-teal-700 dark:text-teal-300">XunJi</span>
        </span>
      </RouterLink>
      <nav class="flex h-full items-stretch gap-3 text-[13px] font-medium sm:gap-6 sm:text-sm">
        <RouterLink v-for="link in links" :key="link.path" :to="link.path"
          class="relative flex items-center whitespace-nowrap muted hover:text-(--accent)"
          exact-active-class="!text-(--accent) after:absolute after:inset-x-0 after:bottom-0 after:h-0.5 after:bg-teal-600">
          {{ t(link.title) }}
        </RouterLink>
        <RouterLink v-if="planId" :to="{ name: 'Result', query: { plan_id: planId } }"
          class="flex items-center gap-1.5 muted hover:text-(--accent)" :aria-label="t('app.activeTrip')">
          <Route :size="17" /><span class="hidden md:inline">{{ t('app.activeTrip') }}</span>
        </RouterLink>
      </nav>
      <div class="ml-auto flex gap-0.5">
        <button class="icon-btn" :title="theme.theme === 'light' ? '切换至深色' : '切换至浅色'" @click="theme.toggleTheme">
          <Moon v-if="theme.theme === 'light'" :size="18" /><Sun v-else :size="18" />
        </button>
        <button class="icon-btn sm:w-auto sm:px-2" title="设置" @click="$emit('settings')">
          <Settings2 :size="19" /><span class="hidden sm:inline">设置</span>
        </button>
      </div>
    </div>
  </header>
</template>
