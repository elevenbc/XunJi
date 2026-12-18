<script setup lang="ts">
import { nextTick, onUnmounted, ref, watch } from 'vue'
import { Check, GitCompareArrows, MessagesSquare, Send } from 'lucide-vue-next'
import { useTripStore } from '@/stores/trip'
import { askTripCopilot } from '@/services/api'
import { errorMessage } from '@/services/errors'
import type { ChatEntry } from '@/types'
import WorkbenchDrawer from './WorkbenchDrawer.vue'

const props = defineProps<{ open: boolean }>()
defineEmits<{ close: [] }>()
const trip = useTripStore()
const starters = [
  '哪天最累？', '有哪些景点必须提前预约？',
  '帮我给第 1 天路线做防折返优化', '帮我把第 1 天最后一个景点锁起来',
]
const labels: Record<string, string> = {
  lock_attraction: '锁定状态', remove_attraction: '删除景点', reorder_day: '调整顺序',
  update_attraction: '修改景点', update_day_start_time: '出发时间',
  optimize_route: '防折返优化', replace_attraction_from_kb: '知识库替换',
}
type Entry = ChatEntry & { draftVersion?: number }
const history = ref<Entry[]>([])
// Store edits, undo and reload each replace the entire draft.
const draftVersion = ref(0)
watch(() => trip.draftPlan, () => { draftVersion.value++ }, { flush: 'sync' })
const input = ref('')
const pending = ref('')
const error = ref('')
const messages = ref<HTMLElement>()
const controller = new AbortController()
onUnmounted(() => controller.abort())

async function scroll() {
  await nextTick()
  if (messages.value) messages.value.scrollTop = messages.value.scrollHeight
}
watch(() => props.open, scroll)
function clear() {
  history.value = []
  error.value = ''
}

function signed(delta: number, digits: number) {
  return (delta > 0 ? '+' : '') + Number(delta.toFixed(digits))
}

function apply(item: Entry) {
  if (!item.proposedPlan || item.applied || item.draftVersion !== draftVersion.value || trip.busy) return
  trip.mutateDraft(item.proposedPlan, item.proposedGraph ?? null)
  item.applied = true
}

async function send(text: string) {
  const message = text.trim()
  if (!message || pending.value || !trip.draftPlan) return
  input.value = error.value = ''
  pending.value = message
  scroll()
  try {
    const version = draftVersion.value
    const data = await askTripCopilot({
      message, trip_plan: trip.draftPlan, plan_id: trip.planId || undefined,
      history: history.value.map(({ role, content }) => ({ role, content })),
    }, controller.signal)
    if (!data.success || !data.reply) throw new Error('暂未收到回答，请重试。')
    history.value.push({ role: 'user', content: message }, {
      role: 'assistant', content: data.reply, diff: data.diff, draftVersion: version,
      proposedPlan: data.proposed_plan, proposedGraph: data.proposed_graph,
      rejectedActions: data.rejected_actions,
    })
  } catch (e) {
    input.value = message
    error.value = errorMessage(e, '暂时无法连接 AI 伴游，请稍后重试。')
  } finally { pending.value = ''; scroll() }
}
</script>

<template>
  <WorkbenchDrawer v-if="open" title="寻迹 AI 伴游" @close="$emit('close')">
    <div class="muted flex items-center justify-between gap-3 px-5 pt-4 text-xs leading-5">
      可提问行程细节，也可直接让 AI 帮你调整路线（预览确认后生效）
      <button class="chip" :disabled="!!pending" @click="clear">清空历史</button>
    </div>
    <div ref="messages" class="min-h-0 flex-1 space-y-4 overflow-y-auto p-5" role="log">
      <div v-if="!history.length && !pending" class="mt-10 flex flex-col items-start gap-3">
        <MessagesSquare :size="32" class="accent" />
        <p class="text-lg font-semibold">想了解或调整哪段行程？</p>
        <button v-for="question in starters" :key="question" class="chip max-w-full text-left" @click="send(question)">{{ question }}</button>
      </div>
      <div v-for="(item, index) in history" :key="index" class="space-y-2 break-words">
        <p class="w-fit max-w-[90%] rounded-2xl p-3 whitespace-pre-wrap"
          :class="item.role === 'user' ? 'ml-auto bg-teal-700 text-white' : 'bg-(--canvas)'">{{ item.content }}</p>
        <section v-if="item.diff && item.proposedPlan" aria-label="改动预览"
          class="space-y-3 rounded-2xl border p-4 text-sm shadow-sm">
          <header class="space-y-2">
            <h3 class="accent flex items-center gap-2 font-semibold"><GitCompareArrows :size="16" />改动预览</h3>
            <p class="font-medium">{{ item.diff.summary }}</p>
            <div class="flex flex-wrap gap-2 text-xs tabular-nums empty:hidden">
              <span v-if="item.diff.budget_delta !== 0" class="badge">
                预算变化 {{ signed(item.diff.budget_delta, 2) }} 元
              </span>
              <span v-if="item.diff.distance_before_km !== item.diff.distance_after_km" class="badge">
                路程变化 {{ signed(item.diff.distance_after_km - item.diff.distance_before_km, 3) }} 公里
              </span>
            </div>
          </header>
          <ol class="divide-y border-y">
            <li v-for="(change, i) in item.diff.changes" :key="i" class="space-y-1.5 py-3">
              <span class="badge">第 {{ change.day_index + 1 }} 天 · {{ labels[change.action] ?? change.action }}</span>
              <p>{{ change.description }}</p>
              <p v-if="change.before || change.after" class="muted text-[13px] leading-5">
                {{ change.before }}<span v-if="change.before && change.after"> → </span>
                <span class="accent font-medium">{{ change.after }}</span>
              </p>
            </li>
          </ol>
          <p v-if="item.applied" class="accent flex items-center gap-1 text-[13px]" role="status">
            <Check :size="16" />已应用到草稿（可随时撤销或点击顶部保存）
          </p>
          <p v-else-if="item.draftVersion !== draftVersion" class="muted text-xs">草稿已变更，请重新生成预览。</p>
          <button v-else class="primary w-full" :disabled="trip.busy" @click="apply(item)">应用到草稿</button>
        </section>
        <div v-if="item.rejectedActions?.length" class="warning">
          <p class="font-medium">以下操作未执行</p>
          <ul class="list-disc pl-4">
            <li v-for="(reason, i) in item.rejectedActions" :key="i">{{ reason }}</li>
          </ul>
        </div>
      </div>
      <template v-if="pending">
        <p class="ml-auto w-fit max-w-[90%] rounded-2xl bg-teal-700 p-3 break-words text-white">{{ pending }}</p>
        <p class="muted animate-pulse">正在查看你的行程…</p>
      </template>
      <p v-if="error" class="warning" role="alert">{{ error }}</p>
    </div>
    <form class="flex gap-2 border-t p-4" @submit.prevent="send(input)">
      <input v-model="input" class="field" :disabled="!!pending" aria-label="向 AI 伴游提问" placeholder="输入问题或想做的调整…" />
      <button class="primary" :disabled="!!pending || !input.trim()" title="发送"><Send :size="17" />发送</button>
    </form>
  </WorkbenchDrawer>
</template>
