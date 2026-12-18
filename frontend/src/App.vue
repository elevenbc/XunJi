<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useThemeStore } from '@/stores/theme'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useTripStore } from '@/stores/trip'
import AppHeader from '@/components/layout/AppHeader.vue'
import SettingsModal from '@/components/settings/SettingsModal.vue'

const route = useRoute()
const settingsOpen = ref(false)
const knowledge = useKnowledgeStore()
const trip = useTripStore()

function refreshData() {
  if (route.name === 'Home') {
    trip.loadHistory()
    knowledge.fetchCities()
  } else if (route.name === 'Knowledge') {
    knowledge.refreshCity()
  }
}

useThemeStore().applyTheme()
watch(() => route.name, () => { settingsOpen.value = false })
</script>

<template>
  <div class="workbench min-h-dvh">
    <AppHeader @settings="settingsOpen = true" />
    <main :class="route.name === 'Result' ? 'w-full' : 'frame pb-12'">
      <RouterView v-if="route.name === 'Result'" @open-settings="settingsOpen = true" />
      <RouterView v-else />
    </main>
    <SettingsModal v-if="settingsOpen" @close="settingsOpen = false" @saved="refreshData" />
  </div>
</template>
