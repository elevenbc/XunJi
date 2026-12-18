<script setup lang="ts">
import { ref, watch } from 'vue'
import { Download, History, LoaderCircle, MessagesSquare, Redo2, Route, Save, Undo2, X } from 'lucide-vue-next'
import { useTripStore } from '@/stores/trip'
import { cityRoute } from '@/utils/tripDetails'
import { downloadMarkdown, formatTripAsMarkdown } from '@/utils/exportMarkdown'
import { errorMessage } from '@/services/errors'
import RevisionHistoryDrawer from './RevisionHistoryDrawer.vue'
import TripChatDrawer from './TripChatDrawer.vue'

const trip = useTripStore()
const historyOpen = ref(false)
const chatOpen = ref(false)
const feedback = ref('')
const failure = ref(false)
const conflict = ref(false)

function notify(message = '', failed = false) {
  feedback.value = message
  failure.value = failed
  conflict.value = false
}
watch(() => trip.draftPlan, () => notify(), { flush: 'sync' })

async function perform(action: 'optimize' | 'save' | 'reload') {
  notify()
  try {
    if (action === 'optimize') {
      const result = await trip.optimizeDraftRoute()
      notify(result.message || '已优化路线，保存后生效')
    } else if (action === 'save') {
      await trip.saveDraft()
      notify('已保存为 v' + trip.revision)
    } else {
      await trip.loadPlanById(trip.planId)
      notify('已重新加载最新行程')
    }
  } catch (e) {
    const error = e as { status?: number; response?: { status?: number } }
    notify(errorMessage(e), true)
    conflict.value = (error?.status ?? error?.response?.status) === 409 || action === 'reload'
    if (action === 'reload') feedback.value = '重新加载失败，草稿已保留。' + errorMessage(e)
    else if (conflict.value) feedback.value = '行程版本冲突。重新加载会替换本地草稿，可先导出 Markdown。'
  }
}

function download() {
  const plan = trip.draftPlan
  if (plan) downloadMarkdown(plan.city + '-' + plan.start_date + '.md', formatTripAsMarkdown(plan))
}

function preview(revision: number) {
  historyOpen.value = false
  notify('正在预览 v' + revision + '，保存修改后生效。')
}
</script>

<template>
  <section v-if="trip.draftPlan" class="sticky top-0 z-10 shrink-0 border-b bg-(--surface) px-4 py-3 lg:px-6" aria-label="行程操作">
    <div class="flex flex-wrap items-center gap-x-4 gap-y-2">
      <div class="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <h1 class="truncate text-xl font-bold tracking-tight">{{ cityRoute(trip.draftPlan) }}</h1>
        <span class="badge">v{{ trip.revision }}</span>
        <span v-if="trip.isDirty" class="flex items-center gap-1.5 text-xs text-amber-700 dark:text-amber-300">
          <span class="size-2 rounded-full bg-amber-500"></span>有未保存修改
        </span>
        <span class="muted text-[13px]">{{ trip.draftPlan.start_date }} 至 {{ trip.draftPlan.end_date }} · 共 {{ trip.draftPlan.days.length }} 天</span>
      </div>
      <div class="ml-auto flex max-w-full items-center gap-2 overflow-x-auto py-1 text-[13px]">
        <button class="icon-btn" title="撤销" :disabled="trip.busy || !trip.canUndo" @click="trip.undo()"><Undo2 :size="17" /></button>
        <button class="icon-btn" title="重做" :disabled="trip.busy || !trip.canRedo" @click="trip.redo()"><Redo2 :size="17" /></button>
        <button v-if="trip.isDirty" class="chip min-h-10" :disabled="trip.busy" @click="trip.resetDraft()">放弃修改</button>
        <button class="secondary" :disabled="trip.busy || !trip.planId" @click="perform('optimize')">
          <LoaderCircle v-if="trip.optimizing" class="animate-spin" :size="16" /><Route v-else :size="16" />
          {{ trip.optimizing ? '优化中…' : '防折返优化' }}
        </button>
        <button class="primary" :disabled="trip.busy || !trip.isDirty || !trip.planId" @click="perform('save')">
          <Save :size="16" />{{ trip.saving ? '保存中…' : '保存修改' }}
        </button>
        <button class="secondary" :disabled="!trip.planId" @click="historyOpen = true"><History :size="16" />历史版本</button>
        <button class="secondary" @click="download"><Download :size="16" />导出 Markdown</button>
        <button class="chip min-h-10" :aria-pressed="chatOpen" @click="chatOpen = !chatOpen"><MessagesSquare :size="16" />AI 伴游</button>
      </div>
    </div>
    <div v-if="feedback" role="status" class="mt-2 flex flex-wrap items-center gap-2 rounded-lg px-3 text-[13px]"
      :class="failure ? 'warning' : 'bg-(--tint) accent'">
      {{ feedback }}
      <button v-if="conflict" class="chip" :disabled="trip.busy" @click="perform('reload')">重新加载最新行程</button>
      <button class="icon-btn ml-auto" title="关闭提示" @click="notify()"><X :size="16" /></button>
    </div>
    <RevisionHistoryDrawer v-if="historyOpen" @close="historyOpen = false" @preview="preview" />
    <TripChatDrawer :open="chatOpen" @close="chatOpen = false" />
  </section>
</template>
